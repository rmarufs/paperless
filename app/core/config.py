from typing import Literal

from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

EnvType = Literal["development", "test", "production"]
AuthProviderType = Literal["supabase", "fake"]
LlmProviderType = Literal["openrouter", "fake"]

_DEFAULT_DEV_SECRET_KEY = "dev-insecure-csrf-secret-key"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    ENV: EnvType = "development"
    DATABASE_URL: str = "postgresql+asyncpg://paperless_app@localhost:5432/paperless"
    MIGRATION_DATABASE_URL: str = "postgresql+asyncpg://localhost:5432/paperless"
    TEST_DATABASE_URL: str = "postgresql+asyncpg://paperless_app@localhost:5432/paperless_test"
    TEST_MIGRATION_DATABASE_URL: str = "postgresql+asyncpg://localhost:5432/paperless_test"
    AUTH_PROVIDER: AuthProviderType = "supabase"
    LLM_PROVIDER: LlmProviderType = "openrouter"

    SUPABASE_URL: str = "https://example.supabase.co"
    SUPABASE_ANON_KEY: str = "public-anon-key-placeholder"
    FAKE_AUTH_STORE_PATH: str = ""
    APP_BASE_URL: str = "http://localhost:8000"
    SECRET_KEY: str = _DEFAULT_DEV_SECRET_KEY

    @model_validator(mode="after")
    def validate_production_settings(self) -> Settings:
        if self.ENV == "production" and (
            self.AUTH_PROVIDER == "fake" or self.LLM_PROVIDER == "fake"
        ):
            msg = "Fake providers are not allowed when ENV is 'production'."
            raise ValueError(msg)
        if self.ENV == "production" and (
            not self.SECRET_KEY
            or self.SECRET_KEY == _DEFAULT_DEV_SECRET_KEY
            or len(self.SECRET_KEY) < 32
        ):
            msg = (
                "SECRET_KEY is required and must be at least 32 characters "
                "long when ENV is 'production'."
            )
            raise ValueError(msg)
        return self

    @property
    def active_database_url(self) -> str:
        if self.ENV == "test":
            return self.TEST_DATABASE_URL
        return self.DATABASE_URL


def get_settings() -> Settings:
    return Settings()


settings = get_settings()
