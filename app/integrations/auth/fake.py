import secrets
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa

from app.integrations.auth.jwt_verifier import (
    DecodedAccessToken,
    JwksVerifier,
    jwk_dict_from_public_key,
)
from app.integrations.auth.types import (
    AuthError,
    AuthErrorCode,
    AuthSession,
    AuthUser,
    SignUpResult,
    VerifyLinkType,
)


@dataclass
class _StoredUser:
    user_id: UUID
    email: str
    password: str
    first_name: str
    last_name: str
    profession: str
    email_confirmed: bool = False


class FakeAuthProvider:
    def __init__(self, access_ttl_seconds: int = 3600) -> None:
        self._access_ttl_seconds = access_ttl_seconds
        self._kid = "fake-test-key-1"
        self._private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self._public_key = self._private_key.public_key()
        self._jwks_payload: dict[str, Any] = {
            "keys": [jwk_dict_from_public_key(self._public_key, kid=self._kid, algorithm="RS256")]
        }
        self._verifier = JwksVerifier(self._load_jwks)

        self._users_by_id: dict[UUID, _StoredUser] = {}
        self._users_by_email: dict[str, _StoredUser] = {}
        self._refresh_tokens: dict[str, UUID] = {}
        self._revoked_access_tokens: set[str] = set()
        self._pending_links: dict[str, tuple[UUID, VerifyLinkType]] = {}
        self._latest_signup_tokens: dict[str, str] = {}
        self._latest_recovery_tokens: dict[str, str] = {}

    async def _load_jwks(self) -> dict[str, Any]:
        return self._jwks_payload

    @property
    def verifier(self) -> JwksVerifier:
        return self._verifier

    def get_signup_token_hash(self, email: str) -> str | None:
        return self._latest_signup_tokens.get(email.strip().lower())

    def get_recovery_token_hash(self, email: str) -> str | None:
        return self._latest_recovery_tokens.get(email.strip().lower())

    def seed_confirmed_user(
        self,
        *,
        email: str,
        password: str,
        first_name: str = "Test",
        last_name: str = "User",
        profession: str = "Engineer",
    ) -> AuthUser:
        normalized_email = email.strip().lower()
        existing = self._users_by_email.get(normalized_email)
        if existing is not None:
            existing.email_confirmed = True
            return self._to_auth_user(existing)
        record = _StoredUser(
            user_id=uuid4(),
            email=normalized_email,
            password=password,
            first_name=first_name,
            last_name=last_name,
            profession=profession,
            email_confirmed=True,
        )
        self._users_by_id[record.user_id] = record
        self._users_by_email[normalized_email] = record
        return self._to_auth_user(record)

    def _to_auth_user(self, record: _StoredUser) -> AuthUser:
        return AuthUser(
            user_id=record.user_id,
            email=record.email,
            first_name=record.first_name,
            last_name=record.last_name,
            profession=record.profession,
            email_confirmed=record.email_confirmed,
        )

    def issue_access_token(
        self,
        user_id: UUID,
        *,
        expires_delta_seconds: int | None = None,
        audience: str = "authenticated",
        private_key: Any | None = None,
        kid: str | None = None,
    ) -> str:
        record = self._users_by_id.get(user_id)
        now = datetime.now(UTC)
        ttl = self._access_ttl_seconds if expires_delta_seconds is None else expires_delta_seconds
        payload: dict[str, Any] = {
            "sub": str(user_id),
            "aud": audience,
            "iat": int(now.timestamp()),
            "exp": int((now + timedelta(seconds=ttl)).timestamp()),
            "email": record.email if record else "",
            "user_metadata": {
                "first_name": record.first_name if record else "",
                "last_name": record.last_name if record else "",
                "profession": record.profession if record else "",
            },
            "jti": secrets.token_hex(8),
        }
        signing_key = private_key or self._private_key
        header_kid = kid or self._kid
        return jwt.encode(
            payload,
            signing_key,
            algorithm="RS256",
            headers={"kid": header_kid},
        )

    def _issue_session(self, record: _StoredUser) -> AuthSession:
        access_token = self.issue_access_token(record.user_id)
        refresh_token = f"rt_{secrets.token_urlsafe(24)}"
        self._refresh_tokens[refresh_token] = record.user_id
        return AuthSession(
            access_token=access_token,
            refresh_token=refresh_token,
            expires_in=self._access_ttl_seconds,
            user=self._to_auth_user(record),
        )

    async def sign_up(
        self,
        email: str,
        password: str,
        first_name: str,
        last_name: str,
        profession: str,
    ) -> SignUpResult:
        normalized_email = email.strip().lower()
        if len(password) < 8:
            raise AuthError(AuthErrorCode.WEAK_PASSWORD)
        if normalized_email in self._users_by_email:
            raise AuthError(AuthErrorCode.USER_ALREADY_EXISTS)

        record = _StoredUser(
            user_id=uuid4(),
            email=normalized_email,
            password=password,
            first_name=first_name,
            last_name=last_name,
            profession=profession,
            email_confirmed=False,
        )
        self._users_by_id[record.user_id] = record
        self._users_by_email[normalized_email] = record

        token_hash = f"th_signup_{secrets.token_urlsafe(18)}"
        self._pending_links[token_hash] = (record.user_id, "signup")
        self._latest_signup_tokens[normalized_email] = token_hash

        return SignUpResult(user=self._to_auth_user(record), session=None)

    async def sign_in(self, email: str, password: str) -> AuthSession:
        normalized_email = email.strip().lower()
        record = self._users_by_email.get(normalized_email)
        if record is None or record.password != password:
            raise AuthError(AuthErrorCode.INVALID_CREDENTIALS)
        if not record.email_confirmed:
            raise AuthError(AuthErrorCode.EMAIL_NOT_CONFIRMED)
        return self._issue_session(record)

    async def refresh(self, refresh_token: str) -> AuthSession:
        user_id = self._refresh_tokens.pop(refresh_token, None)
        if user_id is None:
            raise AuthError(AuthErrorCode.INVALID_TOKEN)
        record = self._users_by_id.get(user_id)
        if record is None:
            raise AuthError(AuthErrorCode.INVALID_TOKEN)
        return self._issue_session(record)

    async def sign_out(self, access_token: str) -> None:
        _ = await self.get_user_id(access_token)
        self._revoked_access_tokens.add(access_token)

    async def verify_email_link(
        self,
        token_hash: str,
        link_type: VerifyLinkType,
    ) -> AuthSession:
        entry = self._pending_links.get(token_hash)
        if entry is None:
            raise AuthError(AuthErrorCode.INVALID_TOKEN)
        user_id, stored_type = entry
        allowed_types: set[str] = (
            {"signup", "email"} if stored_type in {"signup", "email"} else {stored_type}
        )
        if link_type not in allowed_types:
            raise AuthError(AuthErrorCode.INVALID_TOKEN)

        del self._pending_links[token_hash]
        record = self._users_by_id.get(user_id)
        if record is None:
            raise AuthError(AuthErrorCode.INVALID_TOKEN)
        record.email_confirmed = True
        return self._issue_session(record)

    async def send_password_reset(self, email: str) -> None:
        normalized_email = email.strip().lower()
        record = self._users_by_email.get(normalized_email)
        if record is None:
            return
        token_hash = f"th_recovery_{secrets.token_urlsafe(18)}"
        self._pending_links[token_hash] = (record.user_id, "recovery")
        self._latest_recovery_tokens[normalized_email] = token_hash

    async def update_password(self, access_token: str, new_password: str) -> None:
        user_id = await self.get_user_id(access_token)
        if len(new_password) < 8:
            raise AuthError(AuthErrorCode.WEAK_PASSWORD)
        record = self._users_by_id.get(user_id)
        if record is None:
            raise AuthError(AuthErrorCode.INVALID_TOKEN)
        record.password = new_password

    async def get_user_id(self, access_token: str) -> UUID:
        if access_token in self._revoked_access_tokens:
            raise AuthError(AuthErrorCode.INVALID_TOKEN)
        return await self._verifier.verify_access_token(access_token)

    async def decode_access_token(self, access_token: str) -> DecodedAccessToken:
        if access_token in self._revoked_access_tokens:
            raise AuthError(AuthErrorCode.INVALID_TOKEN)
        return await self._verifier.decode_access_token(access_token)
