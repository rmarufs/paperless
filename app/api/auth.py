from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from fastapi.responses import RedirectResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import (
    AuthenticatedUser,
    current_registered_user,
    current_user,
    get_active_settings,
    get_auth_provider,
    optional_current_user,
)
from app.core.cookies import (
    clear_auth_cookies,
    get_access_token_from_cookies,
    get_refresh_token_from_cookies,
    set_auth_cookies,
    set_preference_cookies,
)
from app.core.i18n import resolve_lang, resolve_theme, t
from app.core.rate_limit import (
    InMemoryRateLimiter,
    forgot_password_rate_limit_rules,
    get_client_ip,
    get_rate_limiter,
    hash_guest_ip,
    login_rate_limit_rules,
    register_rate_limit_rules,
)
from app.db.session import get_db_session
from app.integrations.auth.types import AuthError, AuthProvider, VerifyLinkType
from app.schemas.auth import (
    ForgotPasswordRequest,
    GuestSessionResponse,
    LoginRequest,
    MessageResponse,
    RegisterRequest,
    RegisterResponse,
    ResetPasswordRequest,
    UpdateSettingsRequest,
    UserProfileResponse,
)
from app.services.auth import AuthService

router = APIRouter(prefix="/auth", tags=["auth"])


def get_auth_service(
    auth_provider: Annotated[AuthProvider, Depends(get_auth_provider)],
) -> AuthService:
    return AuthService(auth_provider)


@router.post("/register", response_model=RegisterResponse, status_code=status.HTTP_201_CREATED)
async def register(
    payload: RegisterRequest,
    request: Request,
    auth_service: Annotated[AuthService, Depends(get_auth_service)],
    rate_limiter: Annotated[InMemoryRateLimiter, Depends(get_rate_limiter)],
) -> RegisterResponse:
    app_settings = get_active_settings(request)
    client_ip = get_client_ip(request, trust_proxy=app_settings.TRUST_PROXY)
    rate_limiter.enforce(register_rate_limit_rules(client_ip))

    lang = resolve_lang(request.cookies.get("lang"))
    result = await auth_service.register(payload)
    return RegisterResponse(
        user_id=result.user.user_id,
        email=result.user.email,
        email_confirmation_required=result.session is None,
        message=t("auth.message.registered", lang),
    )


@router.post("/login", response_model=UserProfileResponse)
async def login(
    payload: LoginRequest,
    request: Request,
    response: Response,
    db_session: Annotated[AsyncSession, Depends(get_db_session)],
    auth_service: Annotated[AuthService, Depends(get_auth_service)],
    rate_limiter: Annotated[InMemoryRateLimiter, Depends(get_rate_limiter)],
) -> UserProfileResponse:
    lang = resolve_lang(request.cookies.get("lang"))
    theme = resolve_theme(request.cookies.get("theme"))
    app_settings = get_active_settings(request)
    client_ip = get_client_ip(request, trust_proxy=app_settings.TRUST_PROXY)
    rate_limiter.enforce(login_rate_limit_rules(client_ip, payload.email))

    auth_session, profile = await auth_service.login(
        db_session,
        payload,
        language=lang,
        theme=theme,
    )
    set_auth_cookies(response, auth_session, app_settings)
    set_preference_cookies(
        response,
        lang=profile.language,
        theme=profile.theme,
        app_settings=app_settings,
    )
    return UserProfileResponse.model_validate(profile)


@router.post("/guest", response_model=GuestSessionResponse)
async def start_guest_session(
    request: Request,
    response: Response,
    existing_user: Annotated[AuthenticatedUser | None, Depends(optional_current_user)],
    db_session: Annotated[AsyncSession, Depends(get_db_session)],
    auth_service: Annotated[AuthService, Depends(get_auth_service)],
) -> GuestSessionResponse:
    app_settings = get_active_settings(request)
    if not app_settings.GUEST_MODE_ENABLED:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)

    if existing_user is not None:
        return GuestSessionResponse(
            user_id=existing_user.user_id,
            is_guest=existing_user.is_guest,
            created=False,
            redirect_url="/",
        )

    lang = resolve_lang(request.cookies.get("lang"))
    theme = resolve_theme(request.cookies.get("theme"))
    client_ip = get_client_ip(request, trust_proxy=app_settings.TRUST_PROXY)
    salt = app_settings.GUEST_IP_HASH_SALT.strip() or app_settings.SECRET_KEY
    ip_hash = hash_guest_ip(client_ip, salt=salt)
    auth_session, profile = await auth_service.login_as_guest(
        db_session,
        language=lang,
        theme=theme,
        ip_hash=ip_hash,
        max_per_hour=app_settings.GUEST_SIGNUPS_PER_IP_PER_HOUR,
        max_per_day=app_settings.GUEST_SIGNUPS_PER_IP_PER_DAY,
    )
    set_auth_cookies(response, auth_session, app_settings)
    set_preference_cookies(
        response,
        lang=profile.language,
        theme=profile.theme,
        app_settings=app_settings,
    )
    return GuestSessionResponse(
        user_id=profile.id,
        is_guest=True,
        created=True,
        redirect_url="/",
    )


@router.post("/logout", response_model=MessageResponse)
async def logout(
    request: Request,
    response: Response,
    auth_service: Annotated[AuthService, Depends(get_auth_service)],
) -> MessageResponse:
    lang = resolve_lang(request.cookies.get("lang"))
    app_settings = get_active_settings(request)
    access_token = get_access_token_from_cookies(request)

    await auth_service.logout(access_token)
    clear_auth_cookies(response, app_settings)
    return MessageResponse(message=t("auth.message.logged_out", lang))


@router.post("/refresh", response_model=MessageResponse)
async def refresh_session(
    request: Request,
    response: Response,
    db_session: Annotated[AsyncSession, Depends(get_db_session)],
    auth_service: Annotated[AuthService, Depends(get_auth_service)],
) -> MessageResponse:
    lang = resolve_lang(request.cookies.get("lang"))
    theme = resolve_theme(request.cookies.get("theme"))
    app_settings = get_active_settings(request)
    refresh_token = get_refresh_token_from_cookies(request)

    new_session = await auth_service.refresh(
        db_session,
        refresh_token,
        language=lang,
        theme=theme,
        guest_mode_enabled=app_settings.GUEST_MODE_ENABLED,
    )
    set_auth_cookies(response, new_session, app_settings)
    return MessageResponse(message=t("auth.message.refreshed", lang))


@router.get("/confirm")
async def confirm_email_link(
    request: Request,
    token_hash: Annotated[str, Query(min_length=1)],
    link_type: Annotated[VerifyLinkType, Query(alias="type")],
    db_session: Annotated[AsyncSession, Depends(get_db_session)],
    auth_service: Annotated[AuthService, Depends(get_auth_service)],
) -> RedirectResponse:
    lang = resolve_lang(request.cookies.get("lang"))
    theme = resolve_theme(request.cookies.get("theme"))
    app_settings = get_active_settings(request)

    try:
        auth_session, profile, redirect_url = await auth_service.confirm_email_link(
            db_session,
            token_hash=token_hash,
            link_type=link_type,
            language=lang,
            theme=theme,
        )
    except AuthError:
        return RedirectResponse(
            url="/reset-password?error=invalid_token",
            status_code=status.HTTP_303_SEE_OTHER,
        )
    redirect_response = RedirectResponse(
        url=redirect_url,
        status_code=status.HTTP_303_SEE_OTHER,
    )
    set_auth_cookies(redirect_response, auth_session, app_settings)
    set_preference_cookies(
        redirect_response,
        lang=profile.language,
        theme=profile.theme,
        app_settings=app_settings,
    )
    return redirect_response


@router.post("/password/forgot", response_model=MessageResponse)
async def forgot_password(
    payload: ForgotPasswordRequest,
    request: Request,
    user: Annotated[AuthenticatedUser | None, Depends(optional_current_user)],
    auth_service: Annotated[AuthService, Depends(get_auth_service)],
    rate_limiter: Annotated[InMemoryRateLimiter, Depends(get_rate_limiter)],
) -> MessageResponse:
    lang = resolve_lang(request.cookies.get("lang"))
    if user is not None and user.is_guest:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=t("auth.error.guest_forbidden", lang),
        )
    rate_limiter.enforce(forgot_password_rate_limit_rules(payload.email))
    await auth_service.forgot_password(payload)
    return MessageResponse(message=t("auth.message.password_reset_sent", lang))


@router.post("/password/reset", response_model=MessageResponse)
async def reset_password(
    payload: ResetPasswordRequest,
    request: Request,
    user: Annotated[AuthenticatedUser, Depends(current_registered_user)],
    auth_service: Annotated[AuthService, Depends(get_auth_service)],
) -> MessageResponse:
    lang = resolve_lang(request.cookies.get("lang"))
    await auth_service.reset_password(user.access_token, payload)
    return MessageResponse(message=t("auth.message.password_updated", lang))


@router.get("/me", response_model=UserProfileResponse)
async def get_me(
    user: Annotated[AuthenticatedUser, Depends(current_user)],
    db_session: Annotated[AsyncSession, Depends(get_db_session)],
    auth_service: Annotated[AuthService, Depends(get_auth_service)],
) -> UserProfileResponse:
    profile = await auth_service.get_profile(db_session, user.user_id)
    return UserProfileResponse.model_validate(profile)


@router.patch("/me/settings", response_model=UserProfileResponse)
async def update_my_settings(
    payload: UpdateSettingsRequest,
    request: Request,
    response: Response,
    user: Annotated[AuthenticatedUser, Depends(current_registered_user)],
    db_session: Annotated[AsyncSession, Depends(get_db_session)],
    auth_service: Annotated[AuthService, Depends(get_auth_service)],
) -> UserProfileResponse:
    app_settings = get_active_settings(request)
    profile = await auth_service.update_settings(db_session, user.user_id, payload)
    set_preference_cookies(
        response,
        lang=profile.language,
        theme=profile.theme,
        app_settings=app_settings,
    )
    return UserProfileResponse.model_validate(profile)
