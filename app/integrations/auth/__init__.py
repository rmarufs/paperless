from app.core.config import Settings
from app.integrations.auth.fake import FakeAuthProvider
from app.integrations.auth.jwt_verifier import (
    DecodedAccessToken,
    JwksVerifier,
    jwk_dict_from_public_key,
)
from app.integrations.auth.supabase import SupabaseAuthProvider, map_supabase_error
from app.integrations.auth.types import (
    AuthError,
    AuthErrorCode,
    AuthProvider,
    AuthSession,
    AuthUser,
    SignUpResult,
    VerifyLinkType,
)


def create_auth_provider(app_settings: Settings) -> AuthProvider:
    if app_settings.AUTH_PROVIDER == "fake":
        if app_settings.ENV == "production":
            msg = "FakeAuthProvider is forbidden when ENV is 'production'."
            raise ValueError(msg)
        store_path = app_settings.FAKE_AUTH_STORE_PATH or None
        return FakeAuthProvider(
            store_path=store_path,
            app_base_url=app_settings.APP_BASE_URL,
        )
    return SupabaseAuthProvider(
        supabase_url=app_settings.SUPABASE_URL,
        supabase_anon_key=app_settings.SUPABASE_ANON_KEY,
        app_base_url=app_settings.APP_BASE_URL,
    )


__all__ = [
    "AuthError",
    "AuthErrorCode",
    "AuthProvider",
    "AuthSession",
    "AuthUser",
    "DecodedAccessToken",
    "FakeAuthProvider",
    "JwksVerifier",
    "SignUpResult",
    "SupabaseAuthProvider",
    "VerifyLinkType",
    "create_auth_provider",
    "jwk_dict_from_public_key",
    "map_supabase_error",
]
