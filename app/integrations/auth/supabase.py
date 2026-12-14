import logging
from typing import Any
from uuid import UUID

import httpx

from app.integrations.auth.jwt_verifier import JwksVerifier
from app.integrations.auth.types import (
    AuthError,
    AuthErrorCode,
    AuthSession,
    AuthUser,
    DecodedAccessToken,
    SignUpResult,
    VerifyLinkType,
)

logger = logging.getLogger(__name__)


def map_supabase_error(
    status_code: int,
    payload: dict[str, Any] | None,
    *,
    default_code: AuthErrorCode = AuthErrorCode.SERVICE_UNAVAILABLE,
) -> AuthError:
    data = payload or {}
    error_code = str(data.get("error_code") or data.get("code") or "").lower()
    raw_msg = str(
        data.get("msg")
        or data.get("message")
        or data.get("error_description")
        or data.get("error")
        or ""
    )
    msg_lower = raw_msg.lower()

    logger.warning(
        "Supabase Auth error response: status=%s error_code=%s message=%s",
        status_code,
        error_code,
        raw_msg,
    )

    if (
        status_code == 429
        or error_code
        in {
            "over_request_rate_limit",
            "over_email_send_rate_limit",
            "rate_limit_exceeded",
        }
        or "rate limit" in msg_lower
    ):
        return AuthError(AuthErrorCode.RATE_LIMIT_EXCEEDED)

    if status_code >= 500:
        return AuthError(AuthErrorCode.SERVICE_UNAVAILABLE)

    if error_code == "email_not_confirmed" or "email not confirmed" in msg_lower:
        return AuthError(AuthErrorCode.EMAIL_NOT_CONFIRMED)

    if (
        error_code in {"invalid_credentials", "invalid_grant"}
        or "invalid login credentials" in msg_lower
    ):
        return AuthError(AuthErrorCode.INVALID_CREDENTIALS)

    if (
        error_code in {"user_already_exists", "email_exists"}
        or "already registered" in msg_lower
        or "already exists" in msg_lower
    ):
        return AuthError(AuthErrorCode.USER_ALREADY_EXISTS)

    if (
        error_code == "weak_password"
        or "password should be" in msg_lower
        or "weak password" in msg_lower
        or ("password" in msg_lower and "at least" in msg_lower)
    ):
        return AuthError(AuthErrorCode.WEAK_PASSWORD)

    if error_code in {
        "otp_expired",
        "bad_jwt",
        "invalid_token",
        "refresh_token_not_found",
        "refresh_token_already_used",
        "flow_state_expired",
    } or status_code in {401, 403}:
        return AuthError(AuthErrorCode.INVALID_TOKEN)

    return AuthError(default_code)


def _parse_auth_user(user_data: dict[str, Any]) -> AuthUser:
    raw_meta = user_data.get("user_metadata")
    meta: dict[str, Any] = raw_meta if isinstance(raw_meta, dict) else {}
    confirmed_at = user_data.get("email_confirmed_at") or user_data.get("confirmed_at")
    return AuthUser(
        user_id=UUID(str(user_data["id"])),
        email=str(user_data.get("email") or ""),
        first_name=str(meta.get("first_name") or ""),
        last_name=str(meta.get("last_name") or ""),
        profession=str(meta.get("profession") or ""),
        email_confirmed=bool(confirmed_at),
        is_anonymous=user_data.get("is_anonymous") is True,
    )


def _parse_auth_session(data: dict[str, Any]) -> AuthSession:
    raw_user = data.get("user")
    if not isinstance(raw_user, dict):
        raise AuthError(AuthErrorCode.SERVICE_UNAVAILABLE, "Missing user in Supabase response")
    access_token = str(data.get("access_token") or "")
    refresh_token = str(data.get("refresh_token") or "")
    if not access_token or not refresh_token:
        raise AuthError(AuthErrorCode.SERVICE_UNAVAILABLE, "Missing tokens in Supabase response")
    expires_in = int(data.get("expires_in") or 3600)
    return AuthSession(
        access_token=access_token,
        refresh_token=refresh_token,
        expires_in=expires_in,
        user=_parse_auth_user(raw_user),
    )


class SupabaseAuthProvider:
    def __init__(
        self,
        supabase_url: str,
        supabase_anon_key: str,
        app_base_url: str,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        jwks_verifier: JwksVerifier | None = None,
    ) -> None:
        self._base_url = supabase_url.rstrip("/")
        self._anon_key = supabase_anon_key
        self._app_base_url = app_base_url.rstrip("/")
        self._transport = transport
        self._verifier = jwks_verifier or JwksVerifier(self._fetch_jwks)

    def _headers(self, access_token: str | None = None) -> dict[str, str]:
        headers = {
            "apikey": self._anon_key,
            "Content-Type": "application/json",
        }
        if access_token:
            headers["Authorization"] = f"Bearer {access_token}"
        return headers

    async def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, str] | None = None,
        json_body: dict[str, Any] | None = None,
        access_token: str | None = None,
        default_error: AuthErrorCode = AuthErrorCode.SERVICE_UNAVAILABLE,
    ) -> dict[str, Any]:
        url = f"{self._base_url}{path}"
        try:
            async with httpx.AsyncClient(
                transport=self._transport,
                timeout=10.0,
            ) as client:
                response = await client.request(
                    method,
                    url,
                    params=params,
                    json=json_body,
                    headers=self._headers(access_token),
                )
        except httpx.HTTPError as exc:
            logger.error("Supabase HTTP request failed (%s %s): %s", method, path, exc)
            raise AuthError(AuthErrorCode.SERVICE_UNAVAILABLE) from exc

        payload: dict[str, Any] | None = None
        if response.content:
            try:
                parsed = response.json()
                if isinstance(parsed, dict):
                    payload = parsed
            except ValueError:
                payload = None

        if response.status_code >= 400:
            raise map_supabase_error(
                response.status_code,
                payload,
                default_code=default_error,
            )

        return payload or {}

    async def _fetch_jwks(self) -> dict[str, Any]:
        return await self._request("GET", "/auth/v1/.well-known/jwks.json")

    async def sign_up(
        self,
        email: str,
        password: str,
        first_name: str,
        last_name: str,
        profession: str,
    ) -> SignUpResult:
        redirect_url = f"{self._app_base_url}/auth/confirm"
        data = await self._request(
            "POST",
            "/auth/v1/signup",
            params={"redirect_to": redirect_url},
            json_body={
                "email": email,
                "password": password,
                "data": {
                    "first_name": first_name,
                    "last_name": last_name,
                    "profession": profession,
                },
            },
        )
        if "access_token" in data and isinstance(data.get("user"), dict):
            session = _parse_auth_session(data)
            return SignUpResult(user=session.user, session=session)

        user_dict = data.get("user") if isinstance(data.get("user"), dict) else data
        if not isinstance(user_dict, dict) or "id" not in user_dict:
            raise AuthError(AuthErrorCode.SERVICE_UNAVAILABLE, "Invalid signup response")
        identities = user_dict.get("identities")
        if isinstance(identities, list) and len(identities) == 0:
            raise AuthError(AuthErrorCode.USER_ALREADY_EXISTS)
        return SignUpResult(user=_parse_auth_user(user_dict), session=None)

    async def sign_in(self, email: str, password: str) -> AuthSession:
        data = await self._request(
            "POST",
            "/auth/v1/token",
            params={"grant_type": "password"},
            json_body={"email": email, "password": password},
            default_error=AuthErrorCode.INVALID_CREDENTIALS,
        )
        return _parse_auth_session(data)

    async def sign_in_anonymous(self) -> AuthSession:
        data = await self._request(
            "POST",
            "/auth/v1/signup",
            json_body={},
            default_error=AuthErrorCode.SERVICE_UNAVAILABLE,
        )
        return _parse_auth_session(data)

    async def refresh(self, refresh_token: str) -> AuthSession:
        data = await self._request(
            "POST",
            "/auth/v1/token",
            params={"grant_type": "refresh_token"},
            json_body={"refresh_token": refresh_token},
            default_error=AuthErrorCode.INVALID_TOKEN,
        )
        return _parse_auth_session(data)

    async def sign_out(self, access_token: str) -> None:
        await self._request(
            "POST",
            "/auth/v1/logout",
            access_token=access_token,
            default_error=AuthErrorCode.INVALID_TOKEN,
        )

    async def verify_email_link(
        self,
        token_hash: str,
        link_type: VerifyLinkType,
    ) -> AuthSession:
        data = await self._request(
            "POST",
            "/auth/v1/verify",
            json_body={"token_hash": token_hash, "type": link_type},
            default_error=AuthErrorCode.INVALID_TOKEN,
        )
        return _parse_auth_session(data)

    async def send_password_reset(self, email: str) -> None:
        redirect_url = f"{self._app_base_url}/auth/confirm"
        await self._request(
            "POST",
            "/auth/v1/recover",
            params={"redirect_to": redirect_url},
            json_body={"email": email},
        )

    async def update_password(self, access_token: str, new_password: str) -> None:
        await self._request(
            "PUT",
            "/auth/v1/user",
            access_token=access_token,
            json_body={"password": new_password},
            default_error=AuthErrorCode.INVALID_TOKEN,
        )

    async def get_user_id(self, access_token: str) -> UUID:
        return await self._verifier.verify_access_token(access_token)

    async def decode_access_token(self, access_token: str) -> DecodedAccessToken:
        return await self._verifier.decode_access_token(access_token)
