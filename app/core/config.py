from pathlib import Path
from typing import Literal

from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

EnvType = Literal["development", "test", "production"]
AuthProviderType = Literal["supabase", "fake"]
LlmProviderType = Literal["openrouter", "fake"]
FakeLlmModeType = Literal["", "scripted", "search"]

_DEFAULT_DEV_SECRET_KEY = "dev-insecure-csrf-secret-key"
_ENV_EXAMPLE_PATH = Path(__file__).resolve().parents[2] / ".env.example"
DEFAULT_LLM_MODELS = (
    "google/gemma-4-31b-it:free,"
    "baidu/ernie-5.5-flash-preview:free,"
    "nvidia/nemotron-3-ultra-550b-a55b:free,"
    "google/gemma-4-26b-a4b-it:free"
)


def _read_env_example_secret_key(env_example_path: Path = _ENV_EXAMPLE_PATH) -> str | None:
    if not env_example_path.is_file():
        return None
    try:
        for raw_line in env_example_path.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#"):
                continue
            key, sep, value = line.partition("=")
            if sep and key.strip() == "SECRET_KEY":
                cleaned = value.strip().strip('"').strip("'")
                return cleaned or None
    except OSError:
        return None
    return None


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    ENV: EnvType = "development"
    DATABASE_URL: str = "postgresql+asyncpg://paperless_app@localhost:5432/paperless"
    MIGRATION_DATABASE_URL: str = ""
    TEST_DATABASE_URL: str = "postgresql+asyncpg://paperless_app@localhost:5432/paperless_test"
    TEST_MIGRATION_DATABASE_URL: str = "postgresql+asyncpg://localhost:5432/paperless_test"
    AUTH_PROVIDER: AuthProviderType = "supabase"
    LLM_PROVIDER: LlmProviderType = "openrouter"
    FAKE_LLM_MODE: FakeLlmModeType = ""

    SUPABASE_URL: str = "https://example.supabase.co"
    SUPABASE_ANON_KEY: str = "public-anon-key-placeholder"
    FAKE_AUTH_STORE_PATH: str = ""
    OPENROUTER_API_KEY: str = ""
    OPENROUTER_BASE_URL: str = "https://openrouter.ai/api/v1"
    LLM_MODELS: str = DEFAULT_LLM_MODELS
    LLM_TIMEOUT_SECONDS: float = 60.0
    CHAT_DAILY_LIMIT: int = 30
    MAX_FILE_SIZE_BYTES: int = 9 * 1024 * 1024
    MAX_REQUEST_BODY_BYTES: int = 10 * 1024 * 1024
    TRUST_PROXY: bool = False
    APP_BASE_URL: str = "http://localhost:8000"
    SECRET_KEY: str = _DEFAULT_DEV_SECRET_KEY

    GUEST_MODE_ENABLED: bool = False
    GUEST_MAX_FILES: int = 5
    GUEST_MAX_FILE_SIZE_BYTES: int = 3 * 1024 * 1024
    GUEST_CHAT_QUESTIONS_PER_SESSION: int = 10
    GUEST_MAX_CHATS: int = 3
    GUEST_TTL_DAYS: int = 7
    GUEST_DAILY_QUESTIONS_LIMIT: int = 200
    GUEST_SIGNUPS_PER_IP_PER_HOUR: int = 3
    GUEST_SIGNUPS_PER_IP_PER_DAY: int = 10
    GUEST_UPLOAD_RATE_LIMIT: int = 5
    GUEST_UPLOAD_RATE_WINDOW_SECONDS: int = 60
    GUEST_CHAT_RATE_LIMIT: int = 4
    GUEST_CHAT_RATE_WINDOW_SECONDS: int = 60
    GUEST_IP_HASH_SALT: str = ""

    @property
    def llm_model_list(self) -> list[str]:
        return [item.strip() for item in self.LLM_MODELS.split(",") if item.strip()]

    def check_production_settings(self) -> None:
        if self.ENV != "production":
            return

        if self.AUTH_PROVIDER == "fake":
            msg = "Fake providers are not allowed when ENV is 'production': AUTH_PROVIDER=fake."
            raise ValueError(msg)
        if self.LLM_PROVIDER == "fake":
            msg = "Fake providers are not allowed when ENV is 'production': LLM_PROVIDER=fake."
            raise ValueError(msg)
        if self.FAKE_LLM_MODE:
            msg = (
                "Fake providers are not allowed when ENV is 'production': "
                f"FAKE_LLM_MODE='{self.FAKE_LLM_MODE}' must be empty."
            )
            raise ValueError(msg)

        secret_value = self.SECRET_KEY.strip()
        forbidden_secrets = {_DEFAULT_DEV_SECRET_KEY}
        example_secret = _read_env_example_secret_key()
        if example_secret:
            forbidden_secrets.add(example_secret)
        if not secret_value or secret_value in forbidden_secrets or len(secret_value) < 32:
            msg = (
                "SECRET_KEY is required, must not match .env.example or the default dev key, "
                "and must be at least 32 characters long when ENV is 'production'."
            )
            raise ValueError(msg)

        if not self.OPENROUTER_API_KEY.strip():
            msg = "OPENROUTER_API_KEY is required when ENV is 'production'."
            raise ValueError(msg)

    def check_guest_settings(self) -> None:
        # Guest settings are validated only when guest mode is on, so a disabled
        # guest mode never affects startup of the existing application.
        if not self.GUEST_MODE_ENABLED:
            return
        limits = {
            "GUEST_MAX_FILES": self.GUEST_MAX_FILES,
            "GUEST_MAX_FILE_SIZE_BYTES": self.GUEST_MAX_FILE_SIZE_BYTES,
            "GUEST_CHAT_QUESTIONS_PER_SESSION": self.GUEST_CHAT_QUESTIONS_PER_SESSION,
            "GUEST_MAX_CHATS": self.GUEST_MAX_CHATS,
            "GUEST_TTL_DAYS": self.GUEST_TTL_DAYS,
            "GUEST_DAILY_QUESTIONS_LIMIT": self.GUEST_DAILY_QUESTIONS_LIMIT,
            "GUEST_SIGNUPS_PER_IP_PER_HOUR": self.GUEST_SIGNUPS_PER_IP_PER_HOUR,
            "GUEST_SIGNUPS_PER_IP_PER_DAY": self.GUEST_SIGNUPS_PER_IP_PER_DAY,
            "GUEST_UPLOAD_RATE_LIMIT": self.GUEST_UPLOAD_RATE_LIMIT,
            "GUEST_UPLOAD_RATE_WINDOW_SECONDS": self.GUEST_UPLOAD_RATE_WINDOW_SECONDS,
            "GUEST_CHAT_RATE_LIMIT": self.GUEST_CHAT_RATE_LIMIT,
            "GUEST_CHAT_RATE_WINDOW_SECONDS": self.GUEST_CHAT_RATE_WINDOW_SECONDS,
        }
        for name, value in limits.items():
            if value < 1:
                msg = f"{name} must be a positive integer."
                raise ValueError(msg)
        if self.GUEST_MAX_FILE_SIZE_BYTES > self.MAX_FILE_SIZE_BYTES:
            msg = "GUEST_MAX_FILE_SIZE_BYTES must not exceed MAX_FILE_SIZE_BYTES."
            raise ValueError(msg)

        if self.ENV == "production":
            salt = self.GUEST_IP_HASH_SALT.strip()
            if len(salt) < 32 or salt == self.SECRET_KEY.strip():
                msg = (
                    "GUEST_IP_HASH_SALT is required, must differ from SECRET_KEY, "
                    "and must be at least 32 characters long when GUEST_MODE_ENABLED "
                    "is true and ENV is 'production'."
                )
                raise ValueError(msg)

    @model_validator(mode="after")
    def validate_production_settings(self) -> Settings:
        self.check_production_settings()
        self.check_guest_settings()
        return self

    @property
    def active_database_url(self) -> str:
        if self.ENV == "test":
            return self.TEST_DATABASE_URL
        return self.DATABASE_URL

    @property
    def effective_migration_database_url(self) -> str:
        return self.MIGRATION_DATABASE_URL.strip() or self.DATABASE_URL


def get_settings() -> Settings:
    return Settings()


settings = get_settings()
