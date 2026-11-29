from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request, Response, status
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from app.api.auth import router as auth_router
from app.api.health import router as health_router
from app.core.auth import get_active_settings
from app.core.config import Settings, get_settings
from app.core.cookies import CSRF_COOKIE_NAME, set_auth_cookies, set_csrf_cookie
from app.core.csrf import generate_csrf_token, validate_csrf_request, verify_csrf_token
from app.core.i18n import resolve_lang, t
from app.db.session import engine
from app.integrations.auth import AuthError, AuthErrorCode, AuthProvider, create_auth_provider
from app.integrations.auth.types import AuthSession
from app.web.pages import router as pages_router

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


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    yield
    await engine.dispose()


def create_app(
    app_settings: Settings | None = None,
    *,
    auth_provider: AuthProvider | None = None,
) -> FastAPI:
    resolved_settings = app_settings or get_settings()
    application = FastAPI(
        title="Paperless",
        lifespan=lifespan,
    )
    application.state.custom_settings = app_settings
    application.state.auth_provider = auth_provider or create_auth_provider(resolved_settings)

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

    application.mount("/static", StaticFiles(directory=str(_STATIC_DIR)), name="static")
    application.include_router(health_router)
    application.include_router(auth_router)
    application.include_router(pages_router)
    return application


app = create_app()
