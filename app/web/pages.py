from pathlib import Path
from typing import Annotated, Any, Literal
from urllib.parse import urlparse
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import AuthenticatedUser, get_active_settings, optional_current_user
from app.core.i18n import TRANSLATIONS, make_translator, resolve_lang, resolve_theme
from app.db.session import get_db_session
from app.services.viewer import (
    ViewerFileNotReadyError,
    ViewerNotFoundError,
    ViewerService,
)

router = APIRouter()

_TEMPLATES_DIR = Path(__file__).resolve().parents[1] / "templates"
templates = Jinja2Templates(directory=str(_TEMPLATES_DIR))

SectionType = Literal["home", "files", "ui", "auth"]


def _build_page_context(
    request: Request,
    active_section: SectionType,
    *,
    is_authenticated: bool = False,
    hide_nav: bool = False,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    lang = resolve_lang(request.cookies.get("lang"))
    theme = resolve_theme(request.cookies.get("theme"))
    ctx: dict[str, Any] = {
        "lang": lang,
        "theme": theme,
        "active_section": active_section,
        "is_authenticated": is_authenticated,
        "hide_nav": hide_nav,
        "t": make_translator(lang),
    }
    if extra:
        ctx.update(extra)
    return ctx


@router.get("/", response_class=HTMLResponse)
async def home_page(
    request: Request,
    user: Annotated[AuthenticatedUser | None, Depends(optional_current_user)],
) -> Response:
    if user is None:
        return RedirectResponse(url="/login", status_code=status.HTTP_303_SEE_OTHER)
    context = _build_page_context(
        request,
        active_section="home",
        is_authenticated=True,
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


def _viewer_page_translations(lang: str) -> dict[str, str]:
    resolved = resolve_lang(lang)
    catalog = TRANSLATIONS[resolved]
    return {key: value for key, value in catalog.items() if key.startswith("viewer.")}


def _resolve_back_url(request: Request, from_source: str | None) -> str:
    if from_source == "home":
        return "/"
    if from_source == "chat":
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


@router.get("/files", response_class=HTMLResponse)
async def files_page(
    request: Request,
    user: Annotated[AuthenticatedUser | None, Depends(optional_current_user)],
) -> Response:
    if user is None:
        return RedirectResponse(url="/login", status_code=status.HTTP_303_SEE_OTHER)
    lang = resolve_lang(request.cookies.get("lang"))
    active_settings = get_active_settings(request)
    context = _build_page_context(
        request,
        active_section="files",
        is_authenticated=True,
        extra={
            "files_i18n": _files_page_translations(lang),
            "max_file_size_bytes": active_settings.MAX_FILE_SIZE_BYTES,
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
    from_source: Annotated[str | None, Query(alias="from")] = None,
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
        )
        return templates.TemplateResponse(
            request=request,
            name="not_found.html",
            context=not_found_ctx,
            status_code=status.HTTP_404_NOT_FOUND,
        )

    opened_from: Literal["files", "chat"] = "chat" if from_source == "chat" else "files"
    try:
        doc = await viewer_service.open_document(
            db_session,
            user.user_id,
            parsed_file_id,
            raw_chunk_ids=chunk or (),
            opened_from=opened_from,
            lang=lang,
        )
    except ViewerNotFoundError:
        not_found_ctx = _build_page_context(
            request,
            active_section="files",
            is_authenticated=True,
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
        extra={
            "body_class": "viewer-page",
            "doc": doc,
            "back_url": _resolve_back_url(request, from_source),
            "viewer_state": viewer_state,
            "viewer_i18n": _viewer_page_translations(lang),
        },
    )
    return templates.TemplateResponse(request=request, name="viewer.html", context=context)


@router.get("/login", response_class=HTMLResponse)
async def login_page(
    request: Request,
    user: Annotated[AuthenticatedUser | None, Depends(optional_current_user)],
) -> Response:
    if user is not None:
        return RedirectResponse(url="/", status_code=status.HTTP_303_SEE_OTHER)
    context = _build_page_context(
        request,
        active_section="auth",
        is_authenticated=False,
        hide_nav=True,
    )
    return templates.TemplateResponse(request=request, name="login.html", context=context)


@router.get("/register", response_class=HTMLResponse)
async def register_page(
    request: Request,
    user: Annotated[AuthenticatedUser | None, Depends(optional_current_user)],
) -> Response:
    if user is not None:
        return RedirectResponse(url="/", status_code=status.HTTP_303_SEE_OTHER)
    context = _build_page_context(
        request,
        active_section="auth",
        is_authenticated=False,
        hide_nav=True,
    )
    return templates.TemplateResponse(request=request, name="register.html", context=context)


@router.get("/forgot-password", response_class=HTMLResponse)
async def forgot_password_page(request: Request) -> HTMLResponse:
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
    error: Annotated[str | None, Query()] = None,
) -> HTMLResponse:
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
    )
    return templates.TemplateResponse(request=request, name="ui.html", context=context)
