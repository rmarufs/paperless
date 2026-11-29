import hashlib
import hmac
import secrets
from urllib.parse import urlparse

from fastapi import Request, status
from fastapi.responses import JSONResponse

from app.core.config import Settings
from app.core.cookies import CSRF_COOKIE_NAME
from app.core.i18n import resolve_lang, t

CSRF_HEADER_NAME = "X-CSRF-Token"
CSRF_FORM_FIELD = "csrf_token"
MUTATING_METHODS: frozenset[str] = frozenset({"POST", "PUT", "PATCH", "DELETE"})


def generate_csrf_token(secret_key: str) -> str:
    nonce = secrets.token_urlsafe(24)
    signature = hmac.new(
        secret_key.encode("utf-8"),
        nonce.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    return f"{nonce}.{signature}"


def verify_csrf_token(token: str | None, secret_key: str) -> bool:
    if not token or "." not in token:
        return False
    parts = token.split(".")
    if len(parts) != 2:
        return False
    nonce, signature = parts
    if not nonce or not signature:
        return False
    expected_signature = hmac.new(
        secret_key.encode("utf-8"),
        nonce.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    return hmac.compare_digest(signature, expected_signature)


def is_origin_allowed(origin_header: str | None, app_base_url: str) -> bool:
    if not origin_header:
        return True
    parsed_origin = urlparse(origin_header)
    parsed_base = urlparse(app_base_url)
    if not parsed_origin.scheme or not parsed_origin.netloc:
        return False
    return (
        parsed_origin.scheme.lower() == parsed_base.scheme.lower()
        and parsed_origin.netloc.lower() == parsed_base.netloc.lower()
    )


_MAX_CSRF_FORM_BYTES = 128 * 1024


async def extract_submitted_csrf_token(request: Request) -> str | None:
    header_token = request.headers.get(CSRF_HEADER_NAME)
    if header_token:
        return header_token

    content_type = (request.headers.get("content-type") or "").lower()
    if "application/x-www-form-urlencoded" in content_type or "multipart/form-data" in content_type:
        content_length_raw = request.headers.get("content-length")
        if content_length_raw is not None:
            try:
                if int(content_length_raw) > _MAX_CSRF_FORM_BYTES:
                    return None
            except ValueError:
                return None
        elif "multipart/form-data" in content_type:
            # Avoid buffering unbounded streaming multipart uploads in CSRF middleware;
            # multipart uploads should pass X-CSRF-Token in the request header.
            return None
        form = await request.form()
        field_val = form.get(CSRF_FORM_FIELD)
        if isinstance(field_val, str):
            return field_val
    return None


async def validate_csrf_request(
    request: Request,
    app_settings: Settings,
) -> JSONResponse | None:
    if request.method.upper() not in MUTATING_METHODS:
        return None

    lang = resolve_lang(request.cookies.get("lang"))
    origin_header = request.headers.get("origin")
    if origin_header and not is_origin_allowed(origin_header, app_settings.APP_BASE_URL):
        return JSONResponse(
            status_code=status.HTTP_403_FORBIDDEN,
            content={
                "code": "origin_invalid",
                "detail": t("auth.error.origin_invalid", lang),
            },
        )

    cookie_token = request.cookies.get(CSRF_COOKIE_NAME)
    if not cookie_token or not verify_csrf_token(cookie_token, app_settings.SECRET_KEY):
        return JSONResponse(
            status_code=status.HTTP_403_FORBIDDEN,
            content={
                "code": "csrf_invalid",
                "detail": t("auth.error.csrf_invalid", lang),
            },
        )

    submitted_token = await extract_submitted_csrf_token(request)

    if (
        not submitted_token
        or not verify_csrf_token(submitted_token, app_settings.SECRET_KEY)
        or not hmac.compare_digest(cookie_token, submitted_token)
    ):
        return JSONResponse(
            status_code=status.HTTP_403_FORBIDDEN,
            content={
                "code": "csrf_invalid",
                "detail": t("auth.error.csrf_invalid", lang),
            },
        )

    return None
