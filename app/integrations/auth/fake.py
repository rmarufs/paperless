import hashlib
import hmac
import json
import logging
import os
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast
from uuid import UUID, uuid4

import jwt
from cryptography.hazmat.primitives import serialization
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

logger = logging.getLogger(__name__)

_SCRYPT_N = 16384
_SCRYPT_R = 8
_SCRYPT_P = 1
_SCRYPT_DKLEN = 32


def _hash_password(password: str, salt: bytes | None = None) -> tuple[str, str]:
    raw_salt = salt if salt is not None else secrets.token_bytes(16)
    derived = hashlib.scrypt(
        password.encode("utf-8"),
        salt=raw_salt,
        n=_SCRYPT_N,
        r=_SCRYPT_R,
        p=_SCRYPT_P,
        dklen=_SCRYPT_DKLEN,
    )
    return raw_salt.hex(), derived.hex()


def _verify_password(password: str, salt_hex: str, password_hash_hex: str) -> bool:
    try:
        raw_salt = bytes.fromhex(salt_hex)
    except ValueError:
        return False
    _, computed_hex = _hash_password(password, raw_salt)
    return hmac.compare_digest(computed_hex, password_hash_hex)


@dataclass
class _StoredUser:
    user_id: UUID
    email: str
    password_salt: str
    password_hash: str
    first_name: str
    last_name: str
    profession: str
    email_confirmed: bool = False
    is_anonymous: bool = False


class FakeAuthProvider:
    def __init__(
        self,
        access_ttl_seconds: int = 3600,
        *,
        store_path: str | Path | None = None,
        app_base_url: str = "http://localhost:8000",
    ) -> None:
        self._access_ttl_seconds = access_ttl_seconds
        self._app_base_url = app_base_url.rstrip("/")
        cleaned_store = str(store_path).strip() if store_path is not None else ""
        self._store_path: Path | None = Path(cleaned_store) if cleaned_store else None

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

        if self._store_path is not None and self._store_path.is_file():
            self._load_from_disk()

    def _serialize_private_key(self) -> str:
        pem_bytes = self._private_key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.PKCS8,
            encryption_algorithm=serialization.NoEncryption(),
        )
        return pem_bytes.decode("utf-8")

    def _load_private_key_from_pem(self, pem_str: str, kid: str) -> None:
        loaded_key = serialization.load_pem_private_key(
            pem_str.encode("utf-8"),
            password=None,
        )
        if not isinstance(loaded_key, rsa.RSAPrivateKey):
            msg = "Stored fake auth key is not an RSA private key"
            raise ValueError(msg)
        self._kid = kid
        self._private_key = loaded_key
        self._public_key = self._private_key.public_key()
        self._jwks_payload = {
            "keys": [jwk_dict_from_public_key(self._public_key, kid=self._kid, algorithm="RS256")]
        }
        self._verifier = JwksVerifier(self._load_jwks)

    def _load_from_disk(self) -> None:
        if self._store_path is None or not self._store_path.is_file():
            return
        raw_text = self._store_path.read_text(encoding="utf-8")
        data = json.loads(raw_text)
        if not isinstance(data, dict):
            return

        pem_str = data.get("private_key_pem")
        kid = str(data.get("kid") or self._kid)
        if isinstance(pem_str, str) and pem_str:
            self._load_private_key_from_pem(pem_str, kid)

        users_by_id: dict[UUID, _StoredUser] = {}
        users_by_email: dict[str, _StoredUser] = {}
        raw_users = data.get("users")
        if isinstance(raw_users, list):
            for item in raw_users:
                if not isinstance(item, dict):
                    continue
                record = _StoredUser(
                    user_id=UUID(str(item["user_id"])),
                    email=str(item["email"]),
                    password_salt=str(item["password_salt"]),
                    password_hash=str(item["password_hash"]),
                    first_name=str(item["first_name"]),
                    last_name=str(item["last_name"]),
                    profession=str(item["profession"]),
                    email_confirmed=bool(item.get("email_confirmed", False)),
                    is_anonymous=bool(item.get("is_anonymous", False)),
                )
                users_by_id[record.user_id] = record
                if record.email:
                    users_by_email[record.email] = record

        self._users_by_id = users_by_id
        self._users_by_email = users_by_email

        raw_refresh = data.get("refresh_tokens")
        if isinstance(raw_refresh, dict):
            self._refresh_tokens = {str(k): UUID(str(v)) for k, v in raw_refresh.items()}

        raw_revoked = data.get("revoked_access_tokens")
        if isinstance(raw_revoked, list):
            self._revoked_access_tokens = {str(t) for t in raw_revoked}

        raw_links = data.get("pending_links")
        if isinstance(raw_links, dict):
            pending: dict[str, tuple[UUID, VerifyLinkType]] = {}
            for k, v in raw_links.items():
                if isinstance(v, list) and len(v) == 2:
                    link_type = cast(VerifyLinkType, str(v[1]))
                    pending[str(k)] = (UUID(str(v[0])), link_type)
            self._pending_links = pending

        raw_signup = data.get("latest_signup_tokens")
        if isinstance(raw_signup, dict):
            self._latest_signup_tokens = {str(k): str(v) for k, v in raw_signup.items()}

        raw_recovery = data.get("latest_recovery_tokens")
        if isinstance(raw_recovery, dict):
            self._latest_recovery_tokens = {str(k): str(v) for k, v in raw_recovery.items()}

    def _save_to_disk(self) -> None:
        if self._store_path is None:
            return
        parent = self._store_path.parent
        parent.mkdir(parents=True, exist_ok=True)

        payload: dict[str, Any] = {
            "kid": self._kid,
            "private_key_pem": self._serialize_private_key(),
            "users": [
                {
                    "user_id": str(u.user_id),
                    "email": u.email,
                    "password_salt": u.password_salt,
                    "password_hash": u.password_hash,
                    "first_name": u.first_name,
                    "last_name": u.last_name,
                    "profession": u.profession,
                    "email_confirmed": u.email_confirmed,
                    "is_anonymous": u.is_anonymous,
                }
                for u in self._users_by_id.values()
            ],
            "refresh_tokens": {k: str(v) for k, v in self._refresh_tokens.items()},
            "revoked_access_tokens": sorted(self._revoked_access_tokens),
            "pending_links": {
                k: [str(uid), ltype] for k, (uid, ltype) in self._pending_links.items()
            },
            "latest_signup_tokens": dict(self._latest_signup_tokens),
            "latest_recovery_tokens": dict(self._latest_recovery_tokens),
        }

        tmp_path = parent / f".{self._store_path.name}.{secrets.token_hex(6)}.tmp"
        serialized = json.dumps(payload, ensure_ascii=False, indent=2)
        with tmp_path.open("w", encoding="utf-8") as fh:
            fh.write(serialized)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, self._store_path)

    async def _load_jwks(self) -> dict[str, Any]:
        return self._jwks_payload

    @property
    def verifier(self) -> JwksVerifier:
        return self._verifier

    def get_signup_token_hash(self, email: str) -> str | None:
        self._load_from_disk()
        return self._latest_signup_tokens.get(email.strip().lower())

    def get_recovery_token_hash(self, email: str) -> str | None:
        self._load_from_disk()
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
        self._load_from_disk()
        normalized_email = email.strip().lower()
        existing = self._users_by_email.get(normalized_email)
        if existing is not None:
            existing.email_confirmed = True
            self._save_to_disk()
            return self._to_auth_user(existing)
        salt_hex, hash_hex = _hash_password(password)
        record = _StoredUser(
            user_id=uuid4(),
            email=normalized_email,
            password_salt=salt_hex,
            password_hash=hash_hex,
            first_name=first_name,
            last_name=last_name,
            profession=profession,
            email_confirmed=True,
        )
        self._users_by_id[record.user_id] = record
        self._users_by_email[normalized_email] = record
        self._save_to_disk()
        return self._to_auth_user(record)

    def _to_auth_user(self, record: _StoredUser) -> AuthUser:
        return AuthUser(
            user_id=record.user_id,
            email=record.email,
            first_name=record.first_name,
            last_name=record.last_name,
            profession=record.profession,
            email_confirmed=record.email_confirmed,
            is_anonymous=record.is_anonymous,
        )

    def issue_access_token(
        self,
        user_id: UUID,
        *,
        expires_delta_seconds: int | None = None,
        audience: str = "authenticated",
        private_key: Any | None = None,
        kid: str | None = None,
        is_anonymous: bool | None = None,
    ) -> str:
        self._load_from_disk()
        record = self._users_by_id.get(user_id)
        resolved_is_anonymous = (
            is_anonymous
            if is_anonymous is not None
            else (record.is_anonymous if record is not None else False)
        )
        now = datetime.now(UTC)
        ttl = self._access_ttl_seconds if expires_delta_seconds is None else expires_delta_seconds
        payload: dict[str, Any] = {
            "sub": str(user_id),
            "aud": audience,
            "iat": int(now.timestamp()),
            "exp": int((now + timedelta(seconds=ttl)).timestamp()),
            "email": record.email if record else "",
            "is_anonymous": resolved_is_anonymous,
            "user_metadata": {
                "first_name": record.first_name if record else "",
                "last_name": record.last_name if record else "",
                "profession": record.profession if record else "",
            },
            "jti": secrets.token_hex(8),
        }
        signing_key = private_key or self._private_key
        header_kid = kid or self._kid
        if private_key is None and self._store_path is not None and not self._store_path.is_file():
            self._save_to_disk()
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
        self._save_to_disk()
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
        self._load_from_disk()
        normalized_email = email.strip().lower()
        if len(password) < 8:
            raise AuthError(AuthErrorCode.WEAK_PASSWORD)
        if normalized_email in self._users_by_email:
            raise AuthError(AuthErrorCode.USER_ALREADY_EXISTS)

        salt_hex, hash_hex = _hash_password(password)
        record = _StoredUser(
            user_id=uuid4(),
            email=normalized_email,
            password_salt=salt_hex,
            password_hash=hash_hex,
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
        self._save_to_disk()

        confirm_link = f"{self._app_base_url}/auth/confirm?token_hash={token_hash}&type=signup"
        logger.disabled = False
        logger.warning(
            "FakeAuth email confirmation link for %s: %s",
            normalized_email,
            confirm_link,
        )

        return SignUpResult(user=self._to_auth_user(record), session=None)

    async def sign_in(self, email: str, password: str) -> AuthSession:
        self._load_from_disk()
        normalized_email = email.strip().lower()
        if not normalized_email:
            raise AuthError(AuthErrorCode.INVALID_CREDENTIALS)
        record = self._users_by_email.get(normalized_email)
        if (
            record is None
            or record.is_anonymous
            or not _verify_password(
                password,
                record.password_salt,
                record.password_hash,
            )
        ):
            raise AuthError(AuthErrorCode.INVALID_CREDENTIALS)
        if not record.email_confirmed:
            raise AuthError(AuthErrorCode.EMAIL_NOT_CONFIRMED)
        return self._issue_session(record)

    async def sign_in_anonymous(self) -> AuthSession:
        self._load_from_disk()
        record = _StoredUser(
            user_id=uuid4(),
            email="",
            password_salt="",
            password_hash="",
            first_name="",
            last_name="",
            profession="",
            email_confirmed=False,
            is_anonymous=True,
        )
        self._users_by_id[record.user_id] = record
        return self._issue_session(record)

    async def refresh(self, refresh_token: str) -> AuthSession:
        self._load_from_disk()
        user_id = self._refresh_tokens.pop(refresh_token, None)
        if user_id is None:
            raise AuthError(AuthErrorCode.INVALID_TOKEN)
        record = self._users_by_id.get(user_id)
        if record is None:
            self._save_to_disk()
            raise AuthError(AuthErrorCode.INVALID_TOKEN)
        return self._issue_session(record)

    async def sign_out(self, access_token: str) -> None:
        self._load_from_disk()
        _ = await self.get_user_id(access_token)
        self._revoked_access_tokens.add(access_token)
        self._save_to_disk()

    async def verify_email_link(
        self,
        token_hash: str,
        link_type: VerifyLinkType,
    ) -> AuthSession:
        self._load_from_disk()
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
            self._save_to_disk()
            raise AuthError(AuthErrorCode.INVALID_TOKEN)
        record.email_confirmed = True
        self._save_to_disk()
        return self._issue_session(record)

    async def send_password_reset(self, email: str) -> None:
        self._load_from_disk()
        normalized_email = email.strip().lower()
        record = self._users_by_email.get(normalized_email)
        if record is None:
            return
        token_hash = f"th_recovery_{secrets.token_urlsafe(18)}"
        self._pending_links[token_hash] = (record.user_id, "recovery")
        self._latest_recovery_tokens[normalized_email] = token_hash
        self._save_to_disk()

        recovery_link = f"{self._app_base_url}/auth/confirm?token_hash={token_hash}&type=recovery"
        logger.disabled = False
        logger.warning(
            "FakeAuth password recovery link for %s: %s",
            normalized_email,
            recovery_link,
        )

    async def update_password(self, access_token: str, new_password: str) -> None:
        self._load_from_disk()
        user_id = await self.get_user_id(access_token)
        if len(new_password) < 8:
            raise AuthError(AuthErrorCode.WEAK_PASSWORD)
        record = self._users_by_id.get(user_id)
        if record is None:
            raise AuthError(AuthErrorCode.INVALID_TOKEN)
        salt_hex, hash_hex = _hash_password(new_password)
        record.password_salt = salt_hex
        record.password_hash = hash_hex
        self._save_to_disk()

    async def get_user_id(self, access_token: str) -> UUID:
        self._load_from_disk()
        if access_token in self._revoked_access_tokens:
            raise AuthError(AuthErrorCode.INVALID_TOKEN)
        return await self._verifier.verify_access_token(access_token)

    async def decode_access_token(self, access_token: str) -> DecodedAccessToken:
        self._load_from_disk()
        if access_token in self._revoked_access_tokens:
            raise AuthError(AuthErrorCode.INVALID_TOKEN)
        return await self._verifier.decode_access_token(access_token)
