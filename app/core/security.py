import html
import logging
import time
from collections.abc import Callable
from uuid import uuid4

from fastapi import Request, Response, status
from fastapi.responses import HTMLResponse, JSONResponse
from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.auth import get_active_settings
from app.core.cookies import CSRF_COOKIE_NAME, set_auth_cookies, set_csrf_cookie
from app.core.csrf import generate_csrf_token, validate_csrf_request, verify_csrf_token
from app.core.i18n import resolve_lang, t
from app.core.logging import request_id_var
from app.integrations.auth.types import AuthSession

logger = logging.getLogger(__name__)
access_logger = logging.getLogger("app.access")

CONTENT_SECURITY_POLICY = (
    "default-src 'self'; "
    "script-src 'self'; "
    "style-src 'self'; "
    "img-src 'self' data:; "
    "font-src 'self'; "
    "connect-src 'self'; "
    "frame-ancestors 'none'; "
    "base-uri 'self'; "
    "form-action 'self'"
)
PERMISSIONS_POLICY = "camera=(), microphone=(), geolocation=()"
STRICT_TRANSPORT_SECURITY = "max-age=31536000; includeSubDomains"
REQUEST_ID_HEADER = "X-Request-ID"


def is_json_error_path(path: str) -> bool:
    return (
        path == "/api"
        or path.startswith("/api/")
        or (path.startswith("/auth/") and path != "/auth/confirm")
        or path in {"/health", "/healthz", "/openapi.json"}
    )


def apply_security_headers(headers: MutableHeaders, *, is_production: bool) -> None:
    headers["Content-Security-Policy"] = CONTENT_SECURITY_POLICY
    headers["X-Content-Type-Options"] = "nosniff"
    headers["Referrer-Policy"] = "same-origin"
    headers["Permissions-Policy"] = PERMISSIONS_POLICY
    if is_production:
        headers["Strict-Transport-Security"] = STRICT_TRANSPORT_SECURITY


class _RequestBodyTooLargeError(Exception):
    pass


class CsrfAndCookieMiddleware:
    """Pure ASGI CSRF and cookie middleware so streaming SSE responses are never buffered."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        request = Request(scope, receive=receive)
        active_settings = get_active_settings(request)
        csrf_error_response = await validate_csrf_request(request, active_settings)
        if csrf_error_response is not None:
            await csrf_error_response(scope, receive, send)
            return

        cached_body: bytes | None = getattr(request, "_body", None)
        downstream_receive = receive
        if cached_body is not None:
            body_sent = False

            async def _replay_receive() -> Message:
                nonlocal body_sent
                if not body_sent:
                    body_sent = True
                    return {"type": "http.request", "body": cached_body, "more_body": False}
                return await receive()

            downstream_receive = _replay_receive

        async def _send_with_cookies(message: Message) -> None:
            if message["type"] == "http.response.start":
                state_dict = scope.get("state") or {}
                refreshed_session: AuthSession | None = state_dict.get("refreshed_session")
                existing_csrf = request.cookies.get(CSRF_COOKIE_NAME)
                needs_csrf = not verify_csrf_token(existing_csrf, active_settings.SECRET_KEY)

                if refreshed_session is not None or needs_csrf:
                    cookie_carrier = Response()
                    if refreshed_session is not None:
                        set_auth_cookies(cookie_carrier, refreshed_session, active_settings)
                    if needs_csrf:
                        new_csrf = generate_csrf_token(active_settings.SECRET_KEY)
                        set_csrf_cookie(cookie_carrier, new_csrf, active_settings)
                    headers = MutableHeaders(scope=message)
                    for set_cookie_val in cookie_carrier.headers.getlist("set-cookie"):
                        headers.append("set-cookie", set_cookie_val)
            await send(message)

        await self.app(scope, downstream_receive, _send_with_cookies)


class BodySizeLimitMiddleware:
    """Reject bodies exceeding MAX_REQUEST_BODY_BYTES without reading the whole stream."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        request = Request(scope)
        active_settings = get_active_settings(request)
        max_bytes = active_settings.MAX_REQUEST_BODY_BYTES

        content_length_raw = request.headers.get("content-length")
        if content_length_raw is not None:
            try:
                content_length = int(content_length_raw)
            except ValueError:
                content_length = -1
            if content_length > max_bytes:
                response = _build_payload_too_large_response(request)
                await response(scope, receive, send)
                return

        received_bytes = 0
        response_started = False

        async def _limited_receive() -> Message:
            nonlocal received_bytes
            message = await receive()
            if message["type"] == "http.request":
                body = message.get("body", b"")
                received_bytes += len(body)
                if received_bytes > max_bytes:
                    raise _RequestBodyTooLargeError
            return message

        async def _tracking_send(message: Message) -> None:
            nonlocal response_started
            if message["type"] == "http.response.start":
                response_started = True
            await send(message)

        try:
            await self.app(scope, _limited_receive, _tracking_send)
        except _RequestBodyTooLargeError:
            if not response_started:
                response = _build_payload_too_large_response(request)
                await response(scope, receive, send)


def _build_payload_too_large_response(request: Request) -> JSONResponse:
    lang = resolve_lang(request.cookies.get("lang"))
    return JSONResponse(
        status_code=status.HTTP_413_CONTENT_TOO_LARGE,
        content={
            "code": "request_too_large",
            "detail": t("error.request_too_large", lang),
        },
    )


class SecurityHeadersAndLoggingMiddleware:
    """Attach request_id, security headers, safe access logging, and clean 500 responses."""

    def __init__(
        self,
        app: ASGIApp,
        *,
        error_response_builder: Callable[[Request], Response],
    ) -> None:
        self.app = app
        self._error_response_builder = error_response_builder

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        request_id = uuid4().hex
        scope.setdefault("state", {})["request_id"] = request_id
        ctx_token = request_id_var.set(request_id)

        request = Request(scope)
        active_settings = get_active_settings(request)
        is_production = active_settings.ENV == "production"
        method = str(scope.get("method", "GET"))
        path = str(scope.get("path", "/"))

        start = time.perf_counter()
        status_code = status.HTTP_500_INTERNAL_SERVER_ERROR
        response_started = False

        async def _send_wrapper(message: Message) -> None:
            nonlocal status_code, response_started
            if message["type"] == "http.response.start":
                response_started = True
                status_code = int(message["status"])
                headers = MutableHeaders(scope=message)
                headers[REQUEST_ID_HEADER] = request_id
                apply_security_headers(headers, is_production=is_production)
                if (
                    path.startswith(("/static/css/", "/static/js/"))
                    and "cache-control" not in headers
                ):
                    headers["Cache-Control"] = "no-cache"
            await send(message)

        try:
            await self.app(scope, receive, _send_wrapper)
        except Exception:
            logger.exception(
                "Unhandled exception request_id=%s method=%s path=%s",
                request_id,
                method,
                path,
            )
            if not response_started:
                error_response = self._error_response_builder(request)
                await error_response(scope, receive, _send_wrapper)
        finally:
            duration_ms = (time.perf_counter() - start) * 1000.0
            access_logger.info(
                "request_id=%s method=%s path=%s status=%d duration_ms=%.1f",
                request_id,
                method,
                path,
                status_code,
                duration_ms,
            )
            request_id_var.reset(ctx_token)


def build_fallback_500_html(lang: str) -> HTMLResponse:
    title = html.escape(t("error.page_500.title", lang))
    body = html.escape(t("error.page_500.body", lang))
    back_label = html.escape(t("error.page_500.back_home", lang))
    brand = html.escape(t("brand.name", lang))
    content = (
        f'<!DOCTYPE html><html lang="{html.escape(lang)}"><head>'
        f'<meta charset="utf-8">'
        f'<meta name="viewport" content="width=device-width, initial-scale=1">'
        f"<title>{title} — {brand}</title>"
        f'<link rel="icon" href="/static/icons/favicon.svg" type="image/svg+xml">'
        f'<link rel="icon" href="/static/icons/favicon-32.png" sizes="32x32" type="image/png">'
        f'<link rel="apple-touch-icon" href="/static/icons/apple-touch-icon.png">'
        f'<link rel="manifest" href="/static/site.webmanifest">'
        f'<meta name="theme-color" content="#6B7A44">'
        f'<link rel="stylesheet" href="/static/css/tokens.css">'
        f'<link rel="stylesheet" href="/static/css/base.css">'
        f'<link rel="stylesheet" href="/static/css/components.css">'
        f"</head><body>"
        f'<main class="page-main"><section class="page-container not-found-page">'
        f'<div class="card not-found-card">'
        f'<h1 class="not-found-title">{title}</h1>'
        f'<p class="not-found-body">{body}</p>'
        f'<a href="/" class="btn soft">{back_label}</a>'
        f"</div></section></main></body></html>"
    )
    return HTMLResponse(content=content, status_code=status.HTTP_500_INTERNAL_SERVER_ERROR)
