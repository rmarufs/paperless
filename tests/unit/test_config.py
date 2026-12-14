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
    assert cfg.APP_BASE_URL == "http://localhost:8000"
    assert cfg.SUPABASE_URL
    assert cfg.SUPABASE_ANON_KEY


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
        OPENROUTER_API_KEY="sk-or-test-key",
        SECRET_KEY="x" * 32,
    )
    assert cfg.ENV == "production"


def test_production_requires_secret_key_at_least_32_chars() -> None:
    with pytest.raises(ValidationError, match="SECRET_KEY is required"):
        Settings(
            _env_file=None,
            ENV="production",
            AUTH_PROVIDER="supabase",
            LLM_PROVIDER="openrouter",
            OPENROUTER_API_KEY="sk-or-test-key",
        )

    with pytest.raises(ValidationError, match="SECRET_KEY is required"):
        Settings(
            _env_file=None,
            ENV="production",
            AUTH_PROVIDER="supabase",
            LLM_PROVIDER="openrouter",
            OPENROUTER_API_KEY="sk-or-test-key",
            SECRET_KEY="short-key-under-32-chars",
        )


def test_production_forbids_fake_auth_provider() -> None:
    with pytest.raises(ValidationError, match="Fake providers are not allowed"):
        Settings(
            _env_file=None,
            ENV="production",
            AUTH_PROVIDER="fake",
            LLM_PROVIDER="openrouter",
            OPENROUTER_API_KEY="sk-or-test-key",
            SECRET_KEY="x" * 32,
        )


def test_production_forbids_fake_llm_provider() -> None:
    with pytest.raises(ValidationError, match="Fake providers are not allowed"):
        Settings(
            _env_file=None,
            ENV="production",
            AUTH_PROVIDER="supabase",
            LLM_PROVIDER="fake",
            OPENROUTER_API_KEY="sk-or-test-key",
            SECRET_KEY="x" * 32,
        )


def test_production_forbids_both_fake_providers() -> None:
    with pytest.raises(ValidationError, match="Fake providers are not allowed"):
        Settings(
            _env_file=None,
            ENV="production",
            AUTH_PROVIDER="fake",
            LLM_PROVIDER="fake",
            OPENROUTER_API_KEY="sk-or-test-key",
            SECRET_KEY="x" * 32,
        )


def test_production_forbids_fake_llm_mode() -> None:
    for mode in ("scripted", "search"):
        with pytest.raises(ValidationError, match="FAKE_LLM_MODE"):
            Settings(
                _env_file=None,
                ENV="production",
                AUTH_PROVIDER="supabase",
                LLM_PROVIDER="openrouter",
                FAKE_LLM_MODE=mode,
                OPENROUTER_API_KEY="sk-or-test-key",
                SECRET_KEY="x" * 32,
            )


def test_production_requires_openrouter_api_key() -> None:
    with pytest.raises(ValidationError, match="OPENROUTER_API_KEY is required"):
        Settings(
            _env_file=None,
            ENV="production",
            AUTH_PROVIDER="supabase",
            LLM_PROVIDER="openrouter",
            OPENROUTER_API_KEY="",
            SECRET_KEY="x" * 32,
        )


def test_production_forbids_secret_key_from_env_example(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    example_secret = "example-secret-key-from-env-example-1234567890"
    monkeypatch.setattr(
        "app.core.config._read_env_example_secret_key",
        lambda *_args, **_kwargs: example_secret,
    )
    with pytest.raises(ValidationError, match="SECRET_KEY is required"):
        Settings(
            _env_file=None,
            ENV="production",
            AUTH_PROVIDER="supabase",
            LLM_PROVIDER="openrouter",
            OPENROUTER_API_KEY="sk-or-test-key",
            SECRET_KEY=example_secret,
        )


def _production_kwargs(**overrides: object) -> dict[str, object]:
    kwargs: dict[str, object] = {
        "_env_file": None,
        "ENV": "production",
        "AUTH_PROVIDER": "supabase",
        "LLM_PROVIDER": "openrouter",
        "OPENROUTER_API_KEY": "sk-or-test-key",
        "SECRET_KEY": "x" * 32,
    }
    kwargs.update(overrides)
    return kwargs


def test_guest_settings_defaults_keep_guest_mode_disabled() -> None:
    cfg = Settings(_env_file=None, ENV="development")
    assert cfg.GUEST_MODE_ENABLED is False
    assert cfg.GUEST_MAX_FILES == 5
    assert cfg.GUEST_MAX_FILE_SIZE_BYTES == 3 * 1024 * 1024
    assert cfg.GUEST_CHAT_QUESTIONS_PER_SESSION == 10
    assert cfg.GUEST_MAX_CHATS == 3
    assert cfg.GUEST_TTL_DAYS == 7
    assert cfg.GUEST_DAILY_QUESTIONS_LIMIT == 200
    assert cfg.GUEST_SIGNUPS_PER_IP_PER_HOUR == 3
    assert cfg.GUEST_SIGNUPS_PER_IP_PER_DAY == 10
    assert cfg.GUEST_UPLOAD_RATE_LIMIT == 5
    assert cfg.GUEST_UPLOAD_RATE_WINDOW_SECONDS == 60
    assert cfg.GUEST_CHAT_RATE_LIMIT == 4
    assert cfg.GUEST_CHAT_RATE_WINDOW_SECONDS == 60
    assert cfg.GUEST_IP_HASH_SALT == ""


def test_production_with_guest_mode_disabled_needs_no_salt() -> None:
    cfg = Settings(**_production_kwargs())  # type: ignore[arg-type]
    assert cfg.GUEST_MODE_ENABLED is False
    assert cfg.GUEST_IP_HASH_SALT == ""


def test_disabled_guest_mode_ignores_guest_limits() -> None:
    cfg = Settings(_env_file=None, ENV="development", GUEST_MAX_FILES=0)
    assert cfg.GUEST_MAX_FILES == 0


def test_production_guest_mode_requires_salt() -> None:
    with pytest.raises(ValidationError, match="GUEST_IP_HASH_SALT is required"):
        Settings(**_production_kwargs(GUEST_MODE_ENABLED=True))  # type: ignore[arg-type]

    with pytest.raises(ValidationError, match="GUEST_IP_HASH_SALT is required"):
        Settings(
            **_production_kwargs(  # type: ignore[arg-type]
                GUEST_MODE_ENABLED=True,
                GUEST_IP_HASH_SALT="short-salt",
            )
        )


def test_production_guest_mode_salt_must_differ_from_secret_key() -> None:
    with pytest.raises(ValidationError, match="GUEST_IP_HASH_SALT is required"):
        Settings(
            **_production_kwargs(  # type: ignore[arg-type]
                GUEST_MODE_ENABLED=True,
                GUEST_IP_HASH_SALT="x" * 32,
            )
        )


def test_production_guest_mode_with_salt_is_allowed() -> None:
    cfg = Settings(
        **_production_kwargs(  # type: ignore[arg-type]
            GUEST_MODE_ENABLED=True,
            GUEST_IP_HASH_SALT="s" * 32,
        )
    )
    assert cfg.GUEST_MODE_ENABLED is True


def test_development_guest_mode_does_not_require_salt() -> None:
    cfg = Settings(_env_file=None, ENV="development", GUEST_MODE_ENABLED=True)
    assert cfg.GUEST_MODE_ENABLED is True


@pytest.mark.parametrize(
    "field",
    [
        "GUEST_MAX_FILES",
        "GUEST_MAX_FILE_SIZE_BYTES",
        "GUEST_CHAT_QUESTIONS_PER_SESSION",
        "GUEST_MAX_CHATS",
        "GUEST_TTL_DAYS",
        "GUEST_DAILY_QUESTIONS_LIMIT",
        "GUEST_SIGNUPS_PER_IP_PER_HOUR",
        "GUEST_SIGNUPS_PER_IP_PER_DAY",
        "GUEST_UPLOAD_RATE_LIMIT",
        "GUEST_UPLOAD_RATE_WINDOW_SECONDS",
        "GUEST_CHAT_RATE_LIMIT",
        "GUEST_CHAT_RATE_WINDOW_SECONDS",
    ],
)
@pytest.mark.parametrize("value", [0, -1])
def test_enabled_guest_mode_rejects_non_positive_limits(field: str, value: int) -> None:
    with pytest.raises(ValidationError, match=f"{field} must be a positive integer"):
        Settings(  # type: ignore[call-arg]
            _env_file=None,
            ENV="development",
            GUEST_MODE_ENABLED=True,
            **{field: value},
        )


def test_enabled_guest_mode_file_size_must_not_exceed_global_limit() -> None:
    with pytest.raises(ValidationError, match="GUEST_MAX_FILE_SIZE_BYTES must not exceed"):
        Settings(
            _env_file=None,
            ENV="development",
            GUEST_MODE_ENABLED=True,
            MAX_FILE_SIZE_BYTES=1024 * 1024,
            GUEST_MAX_FILE_SIZE_BYTES=2 * 1024 * 1024,
        )


def test_pytest_session_isolates_guest_and_provider_settings_from_dotenv() -> None:
    from app.core.config import get_settings, settings

    assert settings.GUEST_MODE_ENABLED is False
    assert settings.AUTH_PROVIDER == "fake"
    assert settings.GUEST_MAX_FILES == 5

    fresh = get_settings()
    assert fresh.GUEST_MODE_ENABLED is False
    assert fresh.AUTH_PROVIDER == "fake"
    assert fresh.GUEST_MAX_FILES == 5
