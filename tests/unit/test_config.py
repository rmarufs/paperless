import pytest
from pydantic import ValidationError

from app.core.config import Settings


def test_default_settings() -> None:
    cfg = Settings(
        _env_file=None,
        ENV="development",
        DATABASE_URL="postgresql+asyncpg://paperless_app@localhost:5432/paperless",
        MIGRATION_DATABASE_URL="postgresql+asyncpg://localhost:5432/paperless",
        TEST_DATABASE_URL="postgresql+asyncpg://paperless_app@localhost:5432/paperless_test",
        TEST_MIGRATION_DATABASE_URL="postgresql+asyncpg://localhost:5432/paperless_test",
        AUTH_PROVIDER="supabase",
        LLM_PROVIDER="openrouter",
    )
    assert cfg.ENV == "development"
    assert cfg.AUTH_PROVIDER == "supabase"
    assert cfg.LLM_PROVIDER == "openrouter"
    assert cfg.active_database_url == "postgresql+asyncpg://paperless_app@localhost:5432/paperless"
    assert cfg.MIGRATION_DATABASE_URL == "postgresql+asyncpg://localhost:5432/paperless"
    assert cfg.TEST_MIGRATION_DATABASE_URL == "postgresql+asyncpg://localhost:5432/paperless_test"


def test_test_environment_allows_fake_providers_and_uses_test_db() -> None:
    cfg = Settings(
        _env_file=None,
        ENV="test",
        DATABASE_URL="postgresql+asyncpg://paperless_app@localhost:5432/paperless",
        TEST_DATABASE_URL="postgresql+asyncpg://paperless_app@localhost:5432/paperless_test",
        AUTH_PROVIDER="fake",
        LLM_PROVIDER="fake",
    )
    assert cfg.ENV == "test"
    assert cfg.AUTH_PROVIDER == "fake"
    assert cfg.LLM_PROVIDER == "fake"
    assert (
        cfg.active_database_url
        == "postgresql+asyncpg://paperless_app@localhost:5432/paperless_test"
    )


def test_development_environment_allows_fake_providers() -> None:
    cfg = Settings(
        _env_file=None,
        ENV="development",
        AUTH_PROVIDER="fake",
        LLM_PROVIDER="fake",
    )
    assert cfg.AUTH_PROVIDER == "fake"
    assert cfg.LLM_PROVIDER == "fake"


def test_production_allows_real_providers() -> None:
    cfg = Settings(
        _env_file=None,
        ENV="production",
        AUTH_PROVIDER="supabase",
        LLM_PROVIDER="openrouter",
    )
    assert cfg.ENV == "production"


def test_production_forbids_fake_auth_provider() -> None:
    with pytest.raises(ValidationError, match="Fake providers are not allowed"):
        Settings(
            _env_file=None,
            ENV="production",
            AUTH_PROVIDER="fake",
            LLM_PROVIDER="openrouter",
        )


def test_production_forbids_fake_llm_provider() -> None:
    with pytest.raises(ValidationError, match="Fake providers are not allowed"):
        Settings(
            _env_file=None,
            ENV="production",
            AUTH_PROVIDER="supabase",
            LLM_PROVIDER="fake",
        )


def test_production_forbids_both_fake_providers() -> None:
    with pytest.raises(ValidationError, match="Fake providers are not allowed"):
        Settings(
            _env_file=None,
            ENV="production",
            AUTH_PROVIDER="fake",
            LLM_PROVIDER="fake",
        )
