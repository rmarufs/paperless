import re
from uuid import UUID

from pydantic import AliasChoices, BaseModel, ConfigDict, Field, field_validator, model_validator

from app.core.i18n import SupportedLang, SupportedTheme

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def _validate_and_normalize_email(value: str) -> str:
    cleaned = value.strip().lower()
    if not cleaned or len(cleaned) > 254 or not _EMAIL_RE.match(cleaned):
        msg = "Invalid email address"
        raise ValueError(msg)
    return cleaned


def _validate_required_text(value: str) -> str:
    cleaned = value.strip()
    if not cleaned or len(cleaned) > 100:
        msg = "Field must be between 1 and 100 characters"
        raise ValueError(msg)
    return cleaned


class RegisterRequest(BaseModel):
    email: str
    password: str = Field(min_length=8, max_length=256)
    first_name: str = Field(min_length=1, max_length=100)
    last_name: str = Field(min_length=1, max_length=100)
    profession: str = Field(min_length=1, max_length=100)

    @field_validator("email")
    @classmethod
    def validate_email(cls, value: str) -> str:
        return _validate_and_normalize_email(value)

    @field_validator("first_name", "last_name", "profession")
    @classmethod
    def validate_names(cls, value: str) -> str:
        return _validate_required_text(value)


class RegisterResponse(BaseModel):
    user_id: UUID
    email: str
    email_confirmation_required: bool
    message: str


class LoginRequest(BaseModel):
    email: str
    password: str = Field(min_length=1, max_length=256)

    @field_validator("email")
    @classmethod
    def validate_email(cls, value: str) -> str:
        return _validate_and_normalize_email(value)


class ForgotPasswordRequest(BaseModel):
    email: str

    @field_validator("email")
    @classmethod
    def validate_email(cls, value: str) -> str:
        return _validate_and_normalize_email(value)


class ResetPasswordRequest(BaseModel):
    new_password: str = Field(
        min_length=8,
        max_length=256,
        validation_alias=AliasChoices("new_password", "password"),
    )


class UpdateSettingsRequest(BaseModel):
    language: SupportedLang | None = None
    theme: SupportedTheme | None = None

    @model_validator(mode="after")
    def validate_at_least_one_field(self) -> UpdateSettingsRequest:
        if self.language is None and self.theme is None:
            msg = "At least one of 'language' or 'theme' must be provided"
            raise ValueError(msg)
        return self


class UserProfileResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    first_name: str
    last_name: str
    profession: str
    email: str
    language: SupportedLang
    theme: SupportedTheme
    is_guest: bool = False


class GuestSessionResponse(BaseModel):
    user_id: UUID
    is_guest: bool
    created: bool
    redirect_url: str = "/"


class MessageResponse(BaseModel):
    message: str
