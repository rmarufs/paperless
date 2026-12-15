from pathlib import Path
from typing import Annotated, Any, Literal
from urllib.parse import urlparse
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import AuthenticatedUser, get_active_settings, optional_current_user
from app.core.i18n import TRANSLATIONS, make_translator, resolve_lang, resolve_theme
from app.db.session import get_db_session
from app.services.chat import MAX_CHATS_PER_USER, ChatService, ChatServiceError
from app.services.files import MAX_FILES_PER_USER
from app.services.home import HomeService
from app.services.viewer import (
    ViewerFileNotReadyError,
    ViewerNotFoundError,
    ViewerService,
)

router = APIRouter()

_TEMPLATES_DIR = Path(__file__).resolve().parents[1] / "templates"
_FAVICON_ICO_PATH = Path(__file__).resolve().parents[1] / "static" / "icons" / "favicon.ico"
templates = Jinja2Templates(directory=str(_TEMPLATES_DIR))


@router.get("/favicon.ico", include_in_schema=False)
async def favicon_ico() -> FileResponse:
    return FileResponse(_FAVICON_ICO_PATH, media_type="image/x-icon")


SectionType = Literal["home", "files", "chat", "ui", "auth"]


def _chat_page_translations(lang: str) -> dict[str, str]:
    resolved = resolve_lang(lang)
    catalog = TRANSLATIONS[resolved]
    return {key: value for key, value in catalog.items() if key.startswith("chat.")}


def _build_page_context(
    request: Request,
    active_section: SectionType,
    *,
    is_authenticated: bool = False,
    is_guest: bool = False,
    hide_nav: bool = False,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    lang = resolve_lang(request.cookies.get("lang"))
    theme = resolve_theme(request.cookies.get("theme"))
    active_settings = get_active_settings(request)
    guest_mode_enabled = active_settings.GUEST_MODE_ENABLED
    show_guest_ui = guest_mode_enabled and is_authenticated and is_guest
    guest_ttl_days = active_settings.GUEST_TTL_DAYS
    guest_banner_body = (
        TRANSLATIONS[lang]["guest.banner.body"].format(days=guest_ttl_days) if show_guest_ui else ""
    )
    show_chat_panel = is_authenticated and not hide_nav and active_section != "chat"
    ctx: dict[str, Any] = {
        "lang": lang,
        "theme": theme,
        "active_section": active_section,
        "is_authenticated": is_authenticated,
        "is_guest": is_guest,
        "guest_mode_enabled": guest_mode_enabled,
        "show_guest_ui": show_guest_ui,
        "guest_ttl_days": guest_ttl_days,
        "guest_banner_body": guest_banner_body,
        "hide_nav": hide_nav,
        "show_chat_panel": show_chat_panel,
        "t": make_translator(lang),
    }
    if show_chat_panel:
        ctx["chat_panel_i18n"] = _chat_page_translations(lang)
    if extra:
        ctx.update(extra)
    return ctx


_HOME_I18N_PREFIXES = (
    "home.",
    "status.",
    "files.chip.",
    "files.dialog.",
    "files.alert.",
    "files.error.",
    "files.item_error.",
    "ingestion.error.",
    "chat.date.",
    "chat.empty.",
    "chat.error.",
    "chat.btn.new",
)


def _home_page_translations(lang: str) -> dict[str, str]:
    resolved = resolve_lang(lang)
    catalog = TRANSLATIONS[resolved]
    return {
        key: value
        for key, value in catalog.items()
        if key == "collection.default" or key.startswith(_HOME_I18N_PREFIXES)
    }


def get_home_service() -> HomeService:
    return HomeService()


@router.get("/", response_class=HTMLResponse)
async def home_page(
    request: Request,
    user: Annotated[AuthenticatedUser | None, Depends(optional_current_user)],
    db_session: Annotated[AsyncSession, Depends(get_db_session)],
    home_service: Annotated[HomeService, Depends(get_home_service)],
    collection_id: Annotated[str | None, Query(alias="c")] = None,
) -> Response:
    active_settings = get_active_settings(request)
    if user is None:
        if active_settings.GUEST_MODE_ENABLED:
            welcome_ctx = _build_page_context(
                request,
                active_section="auth",
                is_authenticated=False,
                hide_nav=True,
            )
            return templates.TemplateResponse(
                request=request,
                name="welcome.html",
                context=welcome_ctx,
            )
        return RedirectResponse(url="/login", status_code=status.HTTP_303_SEE_OTHER)

    lang = resolve_lang(request.cookies.get("lang"))
    first_name = (
        "" if user.is_guest else await home_service.get_user_first_name(db_session, user.user_id)
    )
    max_file_size_bytes = (
        active_settings.GUEST_MAX_FILE_SIZE_BYTES
        if user.is_guest
        else active_settings.MAX_FILE_SIZE_BYTES
    )
    max_file_size_mb = max(1, round(max_file_size_bytes / (1024 * 1024)))
    max_files_limit = active_settings.GUEST_MAX_FILES if user.is_guest else MAX_FILES_PER_USER
    max_chats_limit = active_settings.GUEST_MAX_CHATS if user.is_guest else MAX_CHATS_PER_USER
    valid_collection_id = ""
    if collection_id:
        try:
            valid_collection_id = str(UUID(collection_id))
        except ValueError:
            valid_collection_id = ""

    home_state = {
        "firstName": first_name,
        "initialCollectionId": valid_collection_id,
        "maxFileSizeBytes": max_file_size_bytes,
        "maxFileSizeMb": max_file_size_mb,
        "maxFilesLimit": max_files_limit,
        "maxChatsLimit": max_chats_limit,
    }
    context = _build_page_context(
        request,
        active_section="home",
        is_authenticated=True,
        is_guest=user.is_guest,
        extra={
            "first_name": first_name,
            "max_file_size_mb": max_file_size_mb,
            "max_files_limit": max_files_limit,
            "home_state": home_state,
            "home_i18n": _home_page_translations(lang),
        },
    )
    return templates.TemplateResponse(request=request, name="home.html", context=context)


_FILES_I18N_PREFIXES = (
    "files.",
    "status.",
    "collections.",
    "ingestion.error.",
)


def _files_page_translations(lang: str) -> dict[str, str]:
    resolved = resolve_lang(lang)
    catalog = TRANSLATIONS[resolved]
    return {
        key: value
        for key, value in catalog.items()
        if key == "collection.default" or key.startswith(_FILES_I18N_PREFIXES)
    }


def get_viewer_service() -> ViewerService:
    return ViewerService()


def get_chat_service() -> ChatService:
    return ChatService()


def _viewer_page_translations(lang: str) -> dict[str, str]:
    resolved = resolve_lang(lang)
    catalog = TRANSLATIONS[resolved]
    return {key: value for key, value in catalog.items() if key.startswith("viewer.")}


def _resolve_back_url(
    request: Request,
    from_source: str | None,
    chat_id: str | None = None,
) -> str:
    if from_source == "home":
        return "/"
    if from_source == "chat":
        if chat_id:
            try:
                parsed_chat_id = UUID(chat_id)
                return f"/chat/{parsed_chat_id}"
            except ValueError:
                pass
        referer = request.headers.get("referer")
        if referer:
            parsed = urlparse(referer)
            req_url = request.url
            if (
                parsed.scheme == req_url.scheme
                and parsed.netloc == req_url.netloc
                and parsed.path.startswith("/")
                and not parsed.path.startswith("/files/")
            ):
                return f"{parsed.path}?{parsed.query}" if parsed.query else parsed.path
        return "/"
    return "/files"


def _resolve_chat_back_url(request: Request) -> str:
    referer = request.headers.get("referer")
    if referer:
        parsed = urlparse(referer)
        req_url = request.url
        if (
            parsed.scheme == req_url.scheme
            and parsed.netloc == req_url.netloc
            and parsed.path.startswith("/")
            and not parsed.path.startswith("/chat")
            and parsed.path not in {"/login", "/register", "/forgot-password", "/reset-password"}
        ):
            return f"{parsed.path}?{parsed.query}" if parsed.query else parsed.path
    return "/"


@router.get("/files", response_class=HTMLResponse)
async def files_page(
    request: Request,
    user: Annotated[AuthenticatedUser | None, Depends(optional_current_user)],
) -> Response:
    if user is None:
        return RedirectResponse(url="/login", status_code=status.HTTP_303_SEE_OTHER)
    lang = resolve_lang(request.cookies.get("lang"))
    active_settings = get_active_settings(request)
    max_file_size_bytes = (
        active_settings.GUEST_MAX_FILE_SIZE_BYTES
        if user.is_guest
        else active_settings.MAX_FILE_SIZE_BYTES
    )
    max_file_size_mb = max(1, round(max_file_size_bytes / (1024 * 1024)))
    max_files_limit = active_settings.GUEST_MAX_FILES if user.is_guest else MAX_FILES_PER_USER
    context = _build_page_context(
        request,
        active_section="files",
        is_authenticated=True,
        is_guest=user.is_guest,
        extra={
            "files_i18n": _files_page_translations(lang),
            "max_file_size_bytes": max_file_size_bytes,
            "max_file_size_mb": max_file_size_mb,
            "max_files_limit": max_files_limit,
        },
    )
    return templates.TemplateResponse(request=request, name="files.html", context=context)


@router.get("/files/{file_id}", response_class=HTMLResponse)
async def file_viewer_page(
    file_id: str,
    request: Request,
    user: Annotated[AuthenticatedUser | None, Depends(optional_current_user)],
    db_session: Annotated[AsyncSession, Depends(get_db_session)],
    viewer_service: Annotated[ViewerService, Depends(get_viewer_service)],
    chunk: Annotated[list[str] | None, Query()] = None,
    msg: Annotated[str | None, Query()] = None,
    hl_start: Annotated[int | None, Query(ge=0)] = None,
    hl_end: Annotated[int | None, Query(ge=1)] = None,
    sheet: Annotated[str | None, Query()] = None,
    row: Annotated[int | None, Query(ge=1)] = None,
    from_source: Annotated[str | None, Query(alias="from")] = None,
    chat_id: Annotated[str | None, Query(alias="chat")] = None,
) -> Response:
    if user is None:
        return RedirectResponse(url="/login", status_code=status.HTTP_303_SEE_OTHER)

    lang = resolve_lang(request.cookies.get("lang"))
    try:
        parsed_file_id = UUID(file_id)
    except ValueError:
        not_found_ctx = _build_page_context(
            request,
            active_section="files",
            is_authenticated=True,
            is_guest=user.is_guest,
        )
        return templates.TemplateResponse(
            request=request,
            name="not_found.html",
            context=not_found_ctx,
            status_code=status.HTTP_404_NOT_FOUND,
        )

    parsed_msg_id: UUID | None = None
    if msg:
        try:
            parsed_msg_id = UUID(msg)
        except ValueError:
            parsed_msg_id = None

    opened_from: Literal["files", "chat"] = "chat" if from_source == "chat" else "files"
    try:
        doc = await viewer_service.open_document(
            db_session,
            user.user_id,
            parsed_file_id,
            raw_chunk_ids=chunk or (),
            message_id=parsed_msg_id,
            hl_start=hl_start,
            hl_end=hl_end,
            fallback_sheet=sheet,
            fallback_row=row,
            opened_from=opened_from,
            lang=lang,
        )
    except ViewerNotFoundError:
        not_found_ctx = _build_page_context(
            request,
            active_section="files",
            is_authenticated=True,
            is_guest=user.is_guest,
        )
        return templates.TemplateResponse(
            request=request,
            name="not_found.html",
            context=not_found_ctx,
            status_code=status.HTTP_404_NOT_FOUND,
        )
    except ViewerFileNotReadyError:
        return RedirectResponse(url="/files", status_code=status.HTTP_303_SEE_OTHER)

    viewer_state = {
        "fileId": str(doc.file.id),
        "totalPages": doc.total_pages,
        "initialPage": doc.initial_page,
        "initialSheet": doc.initial_sheet,
        "totalParts": doc.total_parts,
        "initialPart": doc.initial_part,
        "chunkIds": doc.chunk_ids,
        "messageId": doc.message_id,
        "hlStart": doc.hl_start,
        "hlEnd": doc.hl_end,
        "fragments": [
            {
                "index": f.index,
                "chunkId": f.chunk_id,
                "part": f.part,
                "pageFrom": f.page_from,
                "pageTo": f.page_to,
                "sheet": f.sheet,
            }
            for f in doc.fragments
        ],
        "outline": [
            {
                "index": item.index,
                "level": item.level,
                "title": item.title,
                "anchorId": item.anchor_id,
                "part": item.part,
                "pageNum": item.page_num,
                "sheetName": item.sheet_name,
            }
            for item in doc.outline
        ],
    }

    context = _build_page_context(
        request,
        active_section="files",
        is_authenticated=True,
        is_guest=user.is_guest,
        extra={
            "body_class": "viewer-page",
            "doc": doc,
            "back_url": _resolve_back_url(request, from_source, chat_id),
            "viewer_state": viewer_state,
            "viewer_i18n": _viewer_page_translations(lang),
        },
    )
    return templates.TemplateResponse(request=request, name="viewer.html", context=context)


def _chat_not_found_response(request: Request, *, is_guest: bool = False) -> HTMLResponse:
    lang = resolve_lang(request.cookies.get("lang"))
    tr = make_translator(lang)
    not_found_ctx = _build_page_context(
        request,
        active_section="chat",
        is_authenticated=True,
        is_guest=is_guest,
        extra={
            "not_found_title": tr("chat.not_found.title"),
            "not_found_body": tr("chat.not_found.body"),
            "not_found_back_url": "/",
            "not_found_back_label": tr("chat.not_found.back_home"),
        },
    )
    return templates.TemplateResponse(
        request=request,
        name="not_found.html",
        context=not_found_ctx,
        status_code=status.HTTP_404_NOT_FOUND,
    )


@router.get("/chat", response_class=HTMLResponse)
async def new_chat_page(
    request: Request,
    user: Annotated[AuthenticatedUser | None, Depends(optional_current_user)],
    db_session: Annotated[AsyncSession, Depends(get_db_session)],
    chat_service: Annotated[ChatService, Depends(get_chat_service)],
) -> Response:
    if user is None:
        return RedirectResponse(url="/login", status_code=status.HTTP_303_SEE_OTHER)

    lang = resolve_lang(request.cookies.get("lang"))
    ready_files_count = await chat_service.count_ready_files(db_session, user.user_id)
    back_url = _resolve_chat_back_url(request)
    chat_state = {
        "chatId": None,
        "title": None,
        "updatedAt": None,
        "readyFilesCount": ready_files_count,
        "backUrl": back_url,
    }
    context = _build_page_context(
        request,
        active_section="chat",
        is_authenticated=True,
        is_guest=user.is_guest,
        extra={
            "body_class": "chat-page",
            "back_url": back_url,
            "chat_title": None,
            "ready_files_count": ready_files_count,
            "chat_state": chat_state,
            "chat_i18n": _chat_page_translations(lang),
        },
    )
    return templates.TemplateResponse(request=request, name="chat.html", context=context)


@router.get("/chat/{chat_id}", response_class=HTMLResponse)
async def saved_chat_page(
    chat_id: str,
    request: Request,
    user: Annotated[AuthenticatedUser | None, Depends(optional_current_user)],
    db_session: Annotated[AsyncSession, Depends(get_db_session)],
    chat_service: Annotated[ChatService, Depends(get_chat_service)],
) -> Response:
    if user is None:
        return RedirectResponse(url="/login", status_code=status.HTTP_303_SEE_OTHER)

    try:
        parsed_chat_id = UUID(chat_id)
    except ValueError:
        return _chat_not_found_response(request, is_guest=user.is_guest)

    try:
        chat, _messages, _citations = await chat_service.get_chat_detail(
            db_session,
            user.user_id,
            parsed_chat_id,
        )
    except ChatServiceError:
        return _chat_not_found_response(request, is_guest=user.is_guest)

    lang = resolve_lang(request.cookies.get("lang"))
    ready_files_count = await chat_service.count_ready_files(db_session, user.user_id)
    back_url = _resolve_chat_back_url(request)
    chat_state = {
        "chatId": str(chat.id),
        "title": chat.title,
        "updatedAt": chat.updated_at.isoformat(),
        "readyFilesCount": ready_files_count,
        "backUrl": back_url,
    }
    context = _build_page_context(
        request,
        active_section="chat",
        is_authenticated=True,
        is_guest=user.is_guest,
        extra={
            "body_class": "chat-page",
            "back_url": back_url,
            "chat_title": chat.title,
            "ready_files_count": ready_files_count,
            "chat_state": chat_state,
            "chat_i18n": _chat_page_translations(lang),
        },
    )
    return templates.TemplateResponse(request=request, name="chat.html", context=context)


@router.get("/login", response_class=HTMLResponse)
async def login_page(
    request: Request,
    user: Annotated[AuthenticatedUser | None, Depends(optional_current_user)],
) -> Response:
    if user is not None:
        return RedirectResponse(url="/", status_code=status.HTTP_303_SEE_OTHER)
    active_settings = get_active_settings(request)
    context = _build_page_context(
        request,
        active_section="auth",
        is_authenticated=False,
        hide_nav=True,
        extra={"show_guest_try_btn": active_settings.GUEST_MODE_ENABLED},
    )
    return templates.TemplateResponse(request=request, name="login.html", context=context)


@router.get("/register", response_class=HTMLResponse)
async def register_page(
    request: Request,
    user: Annotated[AuthenticatedUser | None, Depends(optional_current_user)],
) -> Response:
    if user is not None and not user.is_guest:
        return RedirectResponse(url="/", status_code=status.HTTP_303_SEE_OTHER)
    active_settings = get_active_settings(request)
    context = _build_page_context(
        request,
        active_section="auth",
        is_authenticated=False,
        hide_nav=True,
        extra={"show_guest_try_btn": active_settings.GUEST_MODE_ENABLED and user is None},
    )
    return templates.TemplateResponse(request=request, name="register.html", context=context)


@router.get("/forgot-password", response_class=HTMLResponse)
async def forgot_password_page(
    request: Request,
    user: Annotated[AuthenticatedUser | None, Depends(optional_current_user)],
) -> Response:
    if user is not None and user.is_guest:
        return RedirectResponse(url="/", status_code=status.HTTP_303_SEE_OTHER)
    context = _build_page_context(
        request,
        active_section="auth",
        is_authenticated=False,
        hide_nav=True,
    )
    return templates.TemplateResponse(request=request, name="forgot_password.html", context=context)


@router.get("/reset-password", response_class=HTMLResponse)
async def reset_password_page(
    request: Request,
    user: Annotated[AuthenticatedUser | None, Depends(optional_current_user)],
    error: Annotated[str | None, Query()] = None,
) -> Response:
    if user is not None and user.is_guest:
        return RedirectResponse(url="/", status_code=status.HTTP_303_SEE_OTHER)
    context = _build_page_context(
        request,
        active_section="auth",
        is_authenticated=False,
        hide_nav=True,
        extra={"invalid_link": error is not None},
    )
    return templates.TemplateResponse(request=request, name="reset_password.html", context=context)


@router.get("/_ui", response_class=HTMLResponse, include_in_schema=False)
async def ui_showcase_page(
    request: Request,
    user: Annotated[AuthenticatedUser | None, Depends(optional_current_user)],
) -> HTMLResponse:
    active_settings = get_active_settings(request)
    if active_settings.ENV == "production":
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)
    context = _build_page_context(
        request,
        active_section="ui",
        is_authenticated=user is not None,
        is_guest=bool(user and user.is_guest),
    )
    return templates.TemplateResponse(request=request, name="ui.html", context=context)
