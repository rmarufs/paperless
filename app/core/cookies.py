from fastapi import Request, Response

from app.core.config import Settings
from app.integrations.auth.types import AuthSession

ACCESS_COOKIE_NAME = "access_token"
REFRESH_COOKIE_NAME = "refresh_token"
CSRF_COOKIE_NAME = "csrf_token"
LANG_COOKIE_NAME = "lang"
THEME_COOKIE_NAME = "theme"

REFRESH_COOKIE_MAX_AGE = 60 * 60 * 24 * 30  # 30 days
PREF_COOKIE_MAX_AGE = 60 * 60 * 24 * 365  # 1 year


def get_access_token_from_cookies(request: Request) -> str | None:
    return request.cookies.get(ACCESS_COOKIE_NAME) or request.cookies.get("access")


def get_refresh_token_from_cookies(request: Request) -> str | None:
    return request.cookies.get(REFRESH_COOKIE_NAME) or request.cookies.get("refresh")


def set_auth_cookies(
    response: Response,
    auth_session: AuthSession,
    app_settings: Settings,
) -> None:
    is_secure = app_settings.ENV == "production"
    response.set_cookie(
        key=ACCESS_COOKIE_NAME,
        value=auth_session.access_token,
        max_age=auth_session.expires_in,
        httponly=True,
        samesite="lax",
        secure=is_secure,
        path="/",
    )
    response.set_cookie(
        key=REFRESH_COOKIE_NAME,
        value=auth_session.refresh_token,
        max_age=REFRESH_COOKIE_MAX_AGE,
        httponly=True,
        samesite="lax",
        secure=is_secure,
        path="/",
    )


def clear_auth_cookies(response: Response, app_settings: Settings) -> None:
    is_secure = app_settings.ENV == "production"
    response.delete_cookie(
        key=ACCESS_COOKIE_NAME,
        httponly=True,
        samesite="lax",
        secure=is_secure,
        path="/",
    )
    response.delete_cookie(
        key=REFRESH_COOKIE_NAME,
        httponly=True,
        samesite="lax",
        secure=is_secure,
        path="/",
    )


def set_preference_cookies(
    response: Response,
    *,
    lang: str | None = None,
    theme: str | None = None,
    app_settings: Settings,
) -> None:
    is_secure = app_settings.ENV == "production"
    if lang is not None:
        response.set_cookie(
            key=LANG_COOKIE_NAME,
            value=lang,
            max_age=PREF_COOKIE_MAX_AGE,
            httponly=False,
            samesite="lax",
            secure=is_secure,
            path="/",
        )
    if theme is not None:
        response.set_cookie(
            key=THEME_COOKIE_NAME,
            value=theme,
            max_age=PREF_COOKIE_MAX_AGE,
            httponly=False,
            samesite="lax",
            secure=is_secure,
            path="/",
        )


def set_csrf_cookie(
    response: Response,
    token: str,
    app_settings: Settings,
) -> None:
    is_secure = app_settings.ENV == "production"
    response.set_cookie(
        key=CSRF_COOKIE_NAME,
        value=token,
        max_age=PREF_COOKIE_MAX_AGE,
        httponly=False,
        samesite="lax",
        secure=is_secure,
        path="/",
    )
