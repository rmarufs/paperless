import logging
import math
import time
from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.i18n import SupportedLang, SupportedTheme
from app.core.rate_limit import RateLimitExceededError
from app.db.models.profile import Profile
from app.db.session import set_rls_user
from app.integrations.auth.types import (
    AuthError,
    AuthErrorCode,
    AuthProvider,
    AuthSession,
    AuthUser,
    SignUpResult,
    VerifyLinkType,
)
from app.repositories.collections import DEFAULT_COLLECTION_NAME, CollectionRepository
from app.repositories.guests import GuestSignupRepository
from app.repositories.profiles import ProfileRepository
from app.schemas.auth import (
    ForgotPasswordRequest,
    LoginRequest,
    RegisterRequest,
    ResetPasswordRequest,
    UpdateSettingsRequest,
)

logger = logging.getLogger(__name__)

_profile_repo = ProfileRepository()
_collection_repo = CollectionRepository()
_guest_signup_repo = GuestSignupRepository()

GUEST_LAST_SEEN_MIN_INTERVAL = timedelta(minutes=10)
GUEST_SIGNUP_RETENTION = timedelta(hours=24)
GUEST_SIGNUP_CLEANUP_BATCH = 500
_GUEST_SIGNUP_CLEANUP_INTERVAL_SECONDS = 900.0
_last_signup_cleanup_ts: float = 0.0


async def touch_guest_last_seen(
    session: AsyncSession,
    user_id: UUID,
    *,
    now: datetime | None = None,
) -> bool:
    await set_rls_user(session, user_id)
    updated = await _profile_repo.touch_last_seen_if_stale(
        session,
        user_id,
        now=now or datetime.now(UTC),
        min_interval=GUEST_LAST_SEEN_MIN_INTERVAL,
    )
    await session.commit()
    return updated


async def ensure_user_initialized(
    session: AsyncSession,
    auth_user: AuthUser,
    *,
    language: SupportedLang = "ru",
    theme: SupportedTheme = "system",
) -> Profile:
    await set_rls_user(session, auth_user.user_id)

    profile = await _profile_repo.get_by_user_id(session, auth_user.user_id)
    now = datetime.now(UTC)
    if profile is None:
        if auth_user.is_anonymous:
            profile = await _profile_repo.create(
                session,
                auth_user.user_id,
                first_name="",
                last_name="",
                profession="",
                email="",
                language=language,
                theme=theme,
                is_guest=True,
                last_seen_at=now,
            )
        else:
            profile = await _profile_repo.create(
                session,
                auth_user.user_id,
                first_name=auth_user.first_name or "User",
                last_name=auth_user.last_name or "",
                profession=auth_user.profession or "",
                email=auth_user.email,
                language=language,
                theme=theme,
                is_guest=False,
            )
    elif auth_user.is_anonymous and profile.is_guest:
        await _profile_repo.touch_last_seen_if_stale(
            session,
            auth_user.user_id,
            now=now,
            min_interval=GUEST_LAST_SEEN_MIN_INTERVAL,
        )

    default_collection = await _collection_repo.get_default(session, auth_user.user_id)
    if default_collection is None:
        await _collection_repo.create_default(
            session,
            auth_user.user_id,
            name=DEFAULT_COLLECTION_NAME,
        )

    await session.commit()
    return profile


class AuthService:
    def __init__(self, auth_provider: AuthProvider) -> None:
        self._auth = auth_provider

    async def register(self, data: RegisterRequest) -> SignUpResult:
        return await self._auth.sign_up(
            email=data.email,
            password=data.password,
            first_name=data.first_name,
            last_name=data.last_name,
            profession=data.profession,
        )

    async def login(
        self,
        session: AsyncSession,
        data: LoginRequest,
        *,
        language: SupportedLang,
        theme: SupportedTheme,
    ) -> tuple[AuthSession, Profile]:
        auth_session = await self._auth.sign_in(email=data.email, password=data.password)
        profile = await ensure_user_initialized(
            session,
            auth_session.user,
            language=language,
            theme=theme,
        )
        return auth_session, profile

    async def login_as_guest(
        self,
        session: AsyncSession,
        *,
        language: SupportedLang,
        theme: SupportedTheme,
        ip_hash: str | None = None,
        max_per_hour: int | None = None,
        max_per_day: int | None = None,
    ) -> tuple[AuthSession, Profile]:
        global _last_signup_cleanup_ts

        if ip_hash is not None and (max_per_hour is not None or max_per_day is not None):
            now = datetime.now(UTC)
            await _guest_signup_repo.lock_ip_hash(session, ip_hash)
            if max_per_hour is not None:
                hour_cutoff = now - timedelta(hours=1)
                hour_count = await _guest_signup_repo.count_since(
                    session,
                    ip_hash,
                    since=hour_cutoff,
                )
                if hour_count >= max_per_hour:
                    oldest = await _guest_signup_repo.oldest_since(
                        session,
                        ip_hash,
                        since=hour_cutoff,
                    )
                    retry_after = (
                        max(1, math.ceil((oldest + timedelta(hours=1) - now).total_seconds()))
                        if oldest is not None
                        else 3600
                    )
                    await session.rollback()
                    raise RateLimitExceededError(
                        min(retry_after, 3600),
                        i18n_key="guest.error.signup_rate_limit",
                    )

            if max_per_day is not None:
                day_cutoff = now - timedelta(hours=24)
                day_count = await _guest_signup_repo.count_since(
                    session,
                    ip_hash,
                    since=day_cutoff,
                )
                if day_count >= max_per_day:
                    oldest = await _guest_signup_repo.oldest_since(
                        session,
                        ip_hash,
                        since=day_cutoff,
                    )
                    retry_after = (
                        max(1, math.ceil((oldest + timedelta(hours=24) - now).total_seconds()))
                        if oldest is not None
                        else 86400
                    )
                    await session.rollback()
                    raise RateLimitExceededError(
                        min(retry_after, 86400),
                        i18n_key="guest.error.signup_rate_limit",
                    )
            # Release DB transaction before external auth provider call.
            await session.commit()

        auth_session = await self._auth.sign_in_anonymous()
        profile = await ensure_user_initialized(
            session,
            auth_session.user,
            language=language,
            theme=theme,
        )

        if ip_hash is not None:
            await _guest_signup_repo.create(session, ip_hash)
            now_mono = time.monotonic()
            if (
                _last_signup_cleanup_ts == 0.0
                or now_mono - _last_signup_cleanup_ts >= _GUEST_SIGNUP_CLEANUP_INTERVAL_SECONDS
            ):
                _last_signup_cleanup_ts = now_mono
                await _guest_signup_repo.delete_older_than(
                    session,
                    cutoff=datetime.now(UTC) - GUEST_SIGNUP_RETENTION,
                    batch_limit=GUEST_SIGNUP_CLEANUP_BATCH,
                )
            await session.commit()

        return auth_session, profile

    async def logout(self, access_token: str | None) -> None:
        if not access_token:
            return
        try:
            await self._auth.sign_out(access_token)
        except AuthError as exc:
            logger.debug("Ignoring sign_out error on logout: %s", exc)

    async def refresh(
        self,
        session: AsyncSession,
        refresh_token: str | None,
        *,
        language: SupportedLang,
        theme: SupportedTheme,
        guest_mode_enabled: bool = False,
    ) -> AuthSession:
        if not refresh_token:
            raise AuthError(AuthErrorCode.INVALID_TOKEN)
        auth_session = await self._auth.refresh(refresh_token)
        if auth_session.user.is_anonymous and not guest_mode_enabled:
            raise AuthError(AuthErrorCode.INVALID_TOKEN)
        await ensure_user_initialized(
            session,
            auth_session.user,
            language=language,
            theme=theme,
        )
        return auth_session

    async def confirm_email_link(
        self,
        session: AsyncSession,
        *,
        token_hash: str,
        link_type: VerifyLinkType,
        language: SupportedLang,
        theme: SupportedTheme,
    ) -> tuple[AuthSession, Profile, str]:
        auth_session = await self._auth.verify_email_link(token_hash, link_type)
        profile = await ensure_user_initialized(
            session,
            auth_session.user,
            language=language,
            theme=theme,
        )
        redirect_url = "/reset-password" if link_type == "recovery" else "/"
        return auth_session, profile, redirect_url

    async def forgot_password(self, data: ForgotPasswordRequest) -> None:
        try:
            await self._auth.send_password_reset(data.email)
        except AuthError as exc:
            if exc.code in {
                AuthErrorCode.RATE_LIMIT_EXCEEDED,
                AuthErrorCode.SERVICE_UNAVAILABLE,
            }:
                raise
            logger.debug("Suppressing password reset lookup error: %s", exc)

    async def reset_password(
        self,
        access_token: str,
        data: ResetPasswordRequest,
    ) -> None:
        await self._auth.update_password(access_token, data.new_password)

    async def get_profile(
        self,
        session: AsyncSession,
        user_id: UUID,
    ) -> Profile:
        await set_rls_user(session, user_id)
        profile = await _profile_repo.get_by_user_id(session, user_id)
        if profile is None:
            raise AuthError(AuthErrorCode.INVALID_TOKEN, "Profile not found")
        return profile

    async def update_settings(
        self,
        session: AsyncSession,
        user_id: UUID,
        data: UpdateSettingsRequest,
    ) -> Profile:
        await set_rls_user(session, user_id)
        profile = await _profile_repo.update_settings(
            session,
            user_id,
            language=data.language,
            theme=data.theme,
        )
        if profile is None:
            raise AuthError(AuthErrorCode.INVALID_TOKEN, "Profile not found")
        await session.commit()
        return profile
