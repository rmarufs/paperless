from pathlib import Path
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

from app.core.auth import AuthenticatedUser, get_active_settings, optional_current_user
from app.core.i18n import make_translator, resolve_lang, resolve_theme

router = APIRouter()

_TEMPLATES_DIR = Path(__file__).resolve().parents[1] / "templates"
templates = Jinja2Templates(directory=str(_TEMPLATES_DIR))

SectionType = Literal["home", "files", "ui"]


def _build_page_context(request: Request, active_section: SectionType) -> dict[str, Any]:
    lang = resolve_lang(request.cookies.get("lang"))
    theme = resolve_theme(request.cookies.get("theme"))
    return {
        "lang": lang,
        "theme": theme,
        "active_section": active_section,
        "t": make_translator(lang),
    }


@router.get("/", response_class=HTMLResponse)
async def home_page(
    request: Request,
    user: Annotated[AuthenticatedUser | None, Depends(optional_current_user)],
) -> Response:
    if user is None:
        return RedirectResponse(url="/login", status_code=status.HTTP_303_SEE_OTHER)
    context = _build_page_context(request, active_section="home")
    return templates.TemplateResponse(request=request, name="home.html", context=context)


@router.get("/files", response_class=HTMLResponse)
async def files_page(
    request: Request,
    user: Annotated[AuthenticatedUser | None, Depends(optional_current_user)],
) -> Response:
    if user is None:
        return RedirectResponse(url="/login", status_code=status.HTTP_303_SEE_OTHER)
    context = _build_page_context(request, active_section="files")
    return templates.TemplateResponse(request=request, name="files.html", context=context)


@router.get("/_ui", response_class=HTMLResponse, include_in_schema=False)
async def ui_showcase_page(request: Request) -> HTMLResponse:
    active_settings = get_active_settings(request)
    if active_settings.ENV == "production":
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)
    context = _build_page_context(request, active_section="ui")
    return templates.TemplateResponse(request=request, name="ui.html", context=context)
