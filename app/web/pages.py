from pathlib import Path
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

from app.core.auth import AuthenticatedUser, get_active_settings, optional_current_user
from app.core.i18n import TRANSLATIONS, make_translator, resolve_lang, resolve_theme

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


@router.get("/files", response_class=HTMLResponse)
async def files_page(
    request: Request,
    user: Annotated[AuthenticatedUser | None, Depends(optional_current_user)],
) -> Response:
    if user is None:
        return RedirectResponse(url="/login", status_code=status.HTTP_303_SEE_OTHER)
    lang = resolve_lang(request.cookies.get("lang"))
    context = _build_page_context(
        request,
        active_section="files",
        is_authenticated=True,
        extra={"files_i18n": _files_page_translations(lang)},
    )
    return templates.TemplateResponse(request=request, name="files.html", context=context)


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
