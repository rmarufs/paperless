from dataclasses import dataclass
from typing import Annotated
from uuid import UUID

from fastapi import Depends, HTTPException, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, settings
from app.core.cookies import (
    get_access_token_from_cookies,
    get_refresh_token_from_cookies,
)
from app.core.i18n import resolve_lang, resolve_theme, t
from app.db.session import get_db_session
from app.integrations.auth.types import AuthError, AuthProvider, AuthSession
from app.services.auth import ensure_user_initialized, touch_guest_last_seen


@dataclass(frozen=True, slots=True)
class AuthenticatedUser:
    user_id: UUID
    access_token: str
    refreshed_session: AuthSession | None = None
    is_guest: bool = False


def get_active_settings(request: Request) -> Settings:
    custom_settings: Settings | None = getattr(request.app.state, "custom_settings", None)
    if custom_settings is not None:
        return custom_settings
    return settings


def get_auth_provider(request: Request) -> AuthProvider:
    provider: AuthProvider | None = getattr(request.app.state, "auth_provider", None)
    if provider is None:
        msg = "AuthProvider is not configured on application state"
        raise RuntimeError(msg)
    return provider


async def optional_current_user(
    request: Request,
    db_session: Annotated[AsyncSession, Depends(get_db_session)],
) -> AuthenticatedUser | None:
    active_settings = get_active_settings(request)
    auth_provider = get_auth_provider(request)
    access_token = get_access_token_from_cookies(request)
    refresh_token = get_refresh_token_from_cookies(request)

    if access_token:
        try:
            decoded = await auth_provider.decode_access_token(access_token)
            if decoded.is_anonymous:
                if not active_settings.GUEST_MODE_ENABLED:
                    return None
                await touch_guest_last_seen(db_session, decoded.user_id)
                return AuthenticatedUser(
                    user_id=decoded.user_id,
                    access_token=access_token,
                    is_guest=True,
                )
            return AuthenticatedUser(
                user_id=decoded.user_id,
                access_token=access_token,
                is_guest=False,
            )
        except AuthError:
            pass

    if refresh_token:
        try:
            new_session = await auth_provider.refresh(refresh_token)
        except AuthError:
            return None

        if new_session.user.is_anonymous and not active_settings.GUEST_MODE_ENABLED:
            return None

        lang = resolve_lang(request.cookies.get("lang"))
        theme = resolve_theme(request.cookies.get("theme"))
        await ensure_user_initialized(
            db_session,
            new_session.user,
            language=lang,
            theme=theme,
        )
        request.state.refreshed_session = new_session
        return AuthenticatedUser(
            user_id=new_session.user.user_id,
            access_token=new_session.access_token,
            refreshed_session=new_session,
            is_guest=new_session.user.is_anonymous,
        )

    return None


async def current_user(
    request: Request,
    user: Annotated[AuthenticatedUser | None, Depends(optional_current_user)],
) -> AuthenticatedUser:
    if user is None:
        lang = resolve_lang(request.cookies.get("lang"))
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=t("auth.error.unauthorized", lang),
        )
    return user


async def current_registered_user(
    request: Request,
    user: Annotated[AuthenticatedUser, Depends(current_user)],
) -> AuthenticatedUser:
    if user.is_guest:
        lang = resolve_lang(request.cookies.get("lang"))
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=t("auth.error.guest_forbidden", lang),
        )
    return user
