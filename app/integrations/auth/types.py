from dataclasses import dataclass
from enum import StrEnum
from typing import Literal, Protocol
from uuid import UUID

VerifyLinkType = Literal["signup", "email", "recovery"]


class AuthErrorCode(StrEnum):
    INVALID_CREDENTIALS = "invalid_credentials"
    EMAIL_NOT_CONFIRMED = "email_not_confirmed"
    USER_ALREADY_EXISTS = "user_already_exists"
    WEAK_PASSWORD = "weak_password"
    RATE_LIMIT_EXCEEDED = "rate_limit_exceeded"
    SERVICE_UNAVAILABLE = "service_unavailable"
    INVALID_TOKEN = "invalid_token"


class AuthError(Exception):
    def __init__(self, code: AuthErrorCode, detail: str = "") -> None:
        super().__init__(detail or str(code))
        self.code = code
        self.detail = detail


@dataclass(frozen=True, slots=True)
class DecodedAccessToken:
    user_id: UUID
    email: str
    first_name: str
    last_name: str
    profession: str
    is_anonymous: bool = False


@dataclass(frozen=True, slots=True)
class AuthUser:
    user_id: UUID
    email: str
    first_name: str
    last_name: str
    profession: str
    email_confirmed: bool = True
    is_anonymous: bool = False


@dataclass(frozen=True, slots=True)
class AuthSession:
    access_token: str
    refresh_token: str
    expires_in: int
    user: AuthUser


@dataclass(frozen=True, slots=True)
class SignUpResult:
    user: AuthUser
    session: AuthSession | None = None


class AuthProvider(Protocol):
    async def sign_up(
        self,
        email: str,
        password: str,
        first_name: str,
        last_name: str,
        profession: str,
    ) -> SignUpResult: ...

    async def sign_in(self, email: str, password: str) -> AuthSession: ...

    async def sign_in_anonymous(self) -> AuthSession: ...

    async def refresh(self, refresh_token: str) -> AuthSession: ...

    async def sign_out(self, access_token: str) -> None: ...

    async def verify_email_link(
        self,
        token_hash: str,
        link_type: VerifyLinkType,
    ) -> AuthSession: ...

    async def send_password_reset(self, email: str) -> None: ...

    async def update_password(self, access_token: str, new_password: str) -> None: ...

    async def get_user_id(self, access_token: str) -> UUID: ...

    async def decode_access_token(self, access_token: str) -> DecodedAccessToken: ...
