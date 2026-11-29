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
from app.services.auth import ensure_user_initialized


@dataclass(frozen=True, slots=True)
class AuthenticatedUser:
    user_id: UUID
    access_token: str
    refreshed_session: AuthSession | None = None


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
    auth_provider = get_auth_provider(request)
    access_token = get_access_token_from_cookies(request)
    refresh_token = get_refresh_token_from_cookies(request)

    if access_token:
        try:
            user_id = await auth_provider.get_user_id(access_token)
            return AuthenticatedUser(user_id=user_id, access_token=access_token)
        except AuthError:
            pass

    if refresh_token:
        try:
            new_session = await auth_provider.refresh(refresh_token)
        except AuthError:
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
