import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request, Response, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.api.auth import router as auth_router
from app.api.chats import router as chats_router
from app.api.collections import router as collections_router
from app.api.files import router as files_router
from app.api.health import router as health_router
from app.core.auth import get_active_settings
from app.core.config import Settings, get_settings
from app.core.cookies import CSRF_COOKIE_NAME, set_auth_cookies, set_csrf_cookie
from app.core.csrf import generate_csrf_token, validate_csrf_request, verify_csrf_token
from app.core.i18n import make_translator, resolve_lang, resolve_theme, t
from app.core.logging import configure_logging
from app.core.rate_limit import InMemoryRateLimiter, RateLimitExceededError
from app.core.security import (
    BodySizeLimitMiddleware,
    SecurityHeadersAndLoggingMiddleware,
    build_fallback_500_html,
    is_json_error_path,
)
from app.db.session import async_session_maker, engine
from app.integrations.auth import AuthError, AuthErrorCode, AuthProvider, create_auth_provider
from app.integrations.auth.types import AuthSession
from app.integrations.llm import LLMProvider, create_llm_provider
from app.services.chat import ChatConcurrencyGuard, ChatServiceError
from app.services.collections import CollectionServiceError
from app.services.files import AsyncFileProcessor, FileProcessor, FileServiceError
from app.services.health import verify_production_startup
from app.services.ingestion import IngestionError, IngestionErrorCode
from app.web.pages import router as pages_router
from app.web.pages import templates

logger = logging.getLogger(__name__)

_STATIC_DIR = Path(__file__).resolve().parent / "static"

_AUTH_ERROR_STATUS_MAP: dict[AuthErrorCode, int] = {
    AuthErrorCode.INVALID_CREDENTIALS: status.HTTP_401_UNAUTHORIZED,
    AuthErrorCode.EMAIL_NOT_CONFIRMED: status.HTTP_403_FORBIDDEN,
    AuthErrorCode.USER_ALREADY_EXISTS: status.HTTP_409_CONFLICT,
    AuthErrorCode.WEAK_PASSWORD: status.HTTP_422_UNPROCESSABLE_CONTENT,
    AuthErrorCode.RATE_LIMIT_EXCEEDED: status.HTTP_429_TOO_MANY_REQUESTS,
    AuthErrorCode.SERVICE_UNAVAILABLE: status.HTTP_503_SERVICE_UNAVAILABLE,
    AuthErrorCode.INVALID_TOKEN: status.HTTP_401_UNAUTHORIZED,
}

_INGESTION_ERROR_STATUS_MAP: dict[IngestionErrorCode, int] = {
    IngestionErrorCode.FILE_TOO_LARGE: status.HTTP_413_CONTENT_TOO_LARGE,
    IngestionErrorCode.UNSUPPORTED_FORMAT: status.HTTP_422_UNPROCESSABLE_CONTENT,
    IngestionErrorCode.CORRUPTED: status.HTTP_422_UNPROCESSABLE_CONTENT,
    IngestionErrorCode.NO_TEXT: status.HTTP_422_UNPROCESSABLE_CONTENT,
    IngestionErrorCode.TOO_MUCH_TEXT: status.HTTP_422_UNPROCESSABLE_CONTENT,
    IngestionErrorCode.PARSE_TIMEOUT: status.HTTP_408_REQUEST_TIMEOUT,
}


def _build_internal_error_response(request: Request) -> Response:
    lang = resolve_lang(request.cookies.get("lang"))
    if is_json_error_path(request.url.path):
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content={"detail": t("error.internal_server_error", lang)},
        )

    theme = resolve_theme(request.cookies.get("theme"))
    context = {
        "lang": lang,
        "theme": theme,
        "active_section": "home",
        "is_authenticated": False,
        "hide_nav": True,
        "show_chat_panel": False,
        "t": make_translator(lang),
    }
    try:
        return templates.TemplateResponse(
            request=request,
            name="server_error.html",
            context=context,
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        )
    except Exception:
        logger.exception("Failed to render server_error.html template")
        return build_fallback_500_html(lang)


def _build_not_found_page_response(request: Request) -> Response:
    lang = resolve_lang(request.cookies.get("lang"))
    theme = resolve_theme(request.cookies.get("theme"))
    tr = make_translator(lang)
    context = {
        "lang": lang,
        "theme": theme,
        "active_section": "home",
        "is_authenticated": False,
        "hide_nav": True,
        "show_chat_panel": False,
        "t": tr,
        "not_found_title": tr("error.page_404.title"),
        "not_found_body": tr("error.page_404.body"),
        "not_found_back_url": "/",
        "not_found_back_label": tr("error.page_404.back_home"),
    }
    return templates.TemplateResponse(
        request=request,
        name="not_found.html",
        context=context,
        status_code=status.HTTP_404_NOT_FOUND,
    )


@asynccontextmanager
async def lifespan(application: FastAPI) -> AsyncIterator[None]:
    active_settings: Settings = (
        getattr(application.state, "custom_settings", None) or get_settings()
    )
    session_factory: async_sessionmaker[AsyncSession] = application.state.session_factory
    await verify_production_startup(active_settings, session_factory)

    processor: FileProcessor = application.state.file_processor
    await processor.recover_interrupted_files()
    await processor.start()
    try:
        yield
    finally:
        await processor.stop()
        if getattr(application.state, "dispose_global_engine", True):
            await engine.dispose()


def create_app(
    app_settings: Settings | None = None,
    *,
    auth_provider: AuthProvider | None = None,
    llm_provider: LLMProvider | None = None,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
    file_processor: FileProcessor | None = None,
    rate_limiter: InMemoryRateLimiter | None = None,
) -> FastAPI:
    configure_logging()
    resolved_settings = app_settings or get_settings()
    resolved_session_factory = session_factory or async_session_maker
    is_production = resolved_settings.ENV == "production"

    application = FastAPI(
        title="Paperless",
        lifespan=lifespan,
        docs_url=None if is_production else "/docs",
        redoc_url=None if is_production else "/redoc",
        openapi_url=None if is_production else "/openapi.json",
    )
    application.state.custom_settings = app_settings
    application.state.auth_provider = auth_provider or create_auth_provider(resolved_settings)
    application.state.llm_provider = llm_provider or create_llm_provider(resolved_settings)
    application.state.chat_guard = ChatConcurrencyGuard()
    application.state.rate_limiter = rate_limiter or InMemoryRateLimiter()
    application.state.session_factory = resolved_session_factory
    application.state.file_processor = file_processor or AsyncFileProcessor(
        resolved_session_factory
    )
    application.state.dispose_global_engine = session_factory is None

    @application.exception_handler(RateLimitExceededError)
    async def handle_rate_limit_error(
        request: Request,
        exc: RateLimitExceededError,
    ) -> JSONResponse:
        lang = resolve_lang(request.cookies.get("lang"))
        return JSONResponse(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            content={
                "code": "rate_limit_exceeded",
                "detail": t(exc.i18n_key, lang),
            },
            headers={"Retry-After": str(exc.retry_after)},
        )

    @application.exception_handler(AuthError)
    async def handle_auth_error(request: Request, exc: AuthError) -> JSONResponse:
        lang = resolve_lang(request.cookies.get("lang"))
        status_code = _AUTH_ERROR_STATUS_MAP.get(exc.code, status.HTTP_400_BAD_REQUEST)
        message_key = f"auth.error.{exc.code}"
        return JSONResponse(
            status_code=status_code,
            content={
                "code": str(exc.code),
                "detail": t(message_key, lang),
            },
        )

    @application.exception_handler(ChatServiceError)
    async def handle_chat_service_error(
        request: Request,
        exc: ChatServiceError,
    ) -> JSONResponse:
        lang = resolve_lang(request.cookies.get("lang"))
        return JSONResponse(
            status_code=exc.status_code,
            content={
                "code": str(exc.code),
                "detail": t(exc.i18n_key, lang),
            },
        )

    @application.exception_handler(CollectionServiceError)
    async def handle_collection_service_error(
        request: Request,
        exc: CollectionServiceError,
    ) -> JSONResponse:
        lang = resolve_lang(request.cookies.get("lang"))
        return JSONResponse(
            status_code=exc.status_code,
            content={
                "code": str(exc.code),
                "detail": t(exc.i18n_key, lang),
            },
        )

    @application.exception_handler(FileServiceError)
    async def handle_file_service_error(
        request: Request,
        exc: FileServiceError,
    ) -> JSONResponse:
        lang = resolve_lang(request.cookies.get("lang"))
        return JSONResponse(
            status_code=exc.status_code,
            content={
                "code": str(exc.code),
                "detail": t(exc.i18n_key, lang),
            },
        )

    @application.exception_handler(IngestionError)
    async def handle_ingestion_error(
        request: Request,
        exc: IngestionError,
    ) -> JSONResponse:
        lang = resolve_lang(request.cookies.get("lang"))
        status_code = _INGESTION_ERROR_STATUS_MAP.get(
            exc.code,
            status.HTTP_422_UNPROCESSABLE_CONTENT,
        )
        return JSONResponse(
            status_code=status_code,
            content={
                "code": str(exc.code),
                "detail": exc.user_message(lang),
            },
        )

    @application.exception_handler(RequestValidationError)
    async def handle_validation_error(
        request: Request,
        _exc: RequestValidationError,
    ) -> JSONResponse:
        lang = resolve_lang(request.cookies.get("lang"))
        return JSONResponse(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            content={"detail": t("error.validation", lang)},
        )

    @application.exception_handler(StarletteHTTPException)
    async def handle_http_exception(
        request: Request,
        exc: StarletteHTTPException,
    ) -> Response:
        lang = resolve_lang(request.cookies.get("lang"))
        if is_json_error_path(request.url.path):
            if exc.status_code >= status.HTTP_500_INTERNAL_SERVER_ERROR:
                detail = t("error.internal_server_error", lang)
            elif exc.status_code == status.HTTP_404_NOT_FOUND and (
                not isinstance(exc.detail, str) or exc.detail == "Not Found"
            ):
                detail = t("error.not_found", lang)
            elif isinstance(exc.detail, str) and exc.detail:
                detail = exc.detail
            else:
                detail = t("error.internal_server_error", lang)
            return JSONResponse(
                status_code=exc.status_code,
                content={"detail": detail},
                headers=exc.headers,
            )

        if exc.status_code == status.HTTP_404_NOT_FOUND:
            return _build_not_found_page_response(request)
        if exc.status_code >= status.HTTP_500_INTERNAL_SERVER_ERROR:
            return _build_internal_error_response(request)
        detail = exc.detail if isinstance(exc.detail, str) and exc.detail else ""
        return JSONResponse(
            status_code=exc.status_code,
            content={"detail": detail or t("error.internal_server_error", lang)},
            headers=exc.headers,
        )

    @application.middleware("http")
    async def security_and_cookie_middleware(
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        active_settings = get_active_settings(request)
        csrf_error_response = await validate_csrf_request(request, active_settings)
        if csrf_error_response is not None:
            return csrf_error_response

        response = await call_next(request)

        refreshed_session: AuthSession | None = getattr(
            request.state,
            "refreshed_session",
            None,
        )
        if refreshed_session is not None:
            set_auth_cookies(response, refreshed_session, active_settings)

        existing_csrf = request.cookies.get(CSRF_COOKIE_NAME)
        if not verify_csrf_token(existing_csrf, active_settings.SECRET_KEY):
            new_csrf = generate_csrf_token(active_settings.SECRET_KEY)
            set_csrf_cookie(response, new_csrf, active_settings)

        return response

    application.add_middleware(BodySizeLimitMiddleware)
    application.add_middleware(
        SecurityHeadersAndLoggingMiddleware,
        error_response_builder=_build_internal_error_response,
    )

    application.mount("/static", StaticFiles(directory=str(_STATIC_DIR)), name="static")
    application.include_router(health_router)
    application.include_router(auth_router)
    application.include_router(collections_router)
    application.include_router(files_router)
    application.include_router(chats_router)
    application.include_router(pages_router)
    return application


app = create_app()
