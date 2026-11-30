from pathlib import Path
from typing import Any

import yaml

from app.core.config import Settings

_PROJECT_ROOT = Path(__file__).resolve().parents[2]
_RENDER_YAML_PATH = _PROJECT_ROOT / "render.yaml"

_SECRET_AND_EXTERNAL_KEYS = frozenset(
    {
        "DATABASE_URL",
        "MIGRATION_DATABASE_URL",
        "SUPABASE_URL",
        "SUPABASE_ANON_KEY",
        "OPENROUTER_API_KEY",
        "APP_BASE_URL",
    }
)


def test_alembic_uses_migration_database_url_when_set() -> None:
    cfg = Settings(
        _env_file=None,
        DATABASE_URL="postgresql+asyncpg://paperless_app:pass@host:5432/paperless",
        MIGRATION_DATABASE_URL="postgresql+asyncpg://postgres:owner@host:5432/paperless",
    )
    assert (
        cfg.effective_migration_database_url
        == "postgresql+asyncpg://postgres:owner@host:5432/paperless"
    )


def test_alembic_falls_back_to_database_url_when_migration_url_not_set() -> None:
    cfg = Settings(
        _env_file=None,
        DATABASE_URL="postgresql+asyncpg://paperless_app@localhost:5432/paperless",
        MIGRATION_DATABASE_URL="",
    )
    assert (
        cfg.effective_migration_database_url
        == "postgresql+asyncpg://paperless_app@localhost:5432/paperless"
    )


def test_render_yaml_parses_and_contains_no_secret_values() -> None:
    assert _RENDER_YAML_PATH.is_file()
    raw = yaml.safe_load(_RENDER_YAML_PATH.read_text(encoding="utf-8"))
    assert isinstance(raw, dict)

    services: list[dict[str, Any]] = raw["services"]
    assert len(services) == 1
    svc = services[0]

    assert svc["type"] == "web"
    assert svc["runtime"] == "docker"
    assert svc["plan"] == "free"
    assert svc["region"] in {"frankfurt", "virginia", "oregon", "ohio", "singapore"}
    assert svc["branch"] == "main"
    assert svc["autoDeploy"] is True
    assert svc["healthCheckPath"] == "/healthz"

    env_vars: dict[str, dict[str, Any]] = {entry["key"]: entry for entry in svc["envVars"]}

    assert env_vars["ENV"]["value"] == "production"
    assert env_vars["AUTH_PROVIDER"]["value"] == "supabase"
    assert env_vars["LLM_PROVIDER"]["value"] == "openrouter"
    assert env_vars["TRUST_PROXY"]["value"] == "true"
    assert env_vars["CHAT_DAILY_LIMIT"]["value"] == "30"
    assert env_vars["PYTHONUNBUFFERED"]["value"] == "1"
    assert env_vars["LLM_MODELS"]["value"] == (
        "baidu/ernie-5.5-flash-preview:free,"
        "nvidia/nemotron-3-ultra-550b-a55b:free,"
        "google/gemma-4-31b-it:free,"
        "google/gemma-4-26b-a4b-it:free"
    )

    assert env_vars["SECRET_KEY"].get("generateValue") is True
    assert "value" not in env_vars["SECRET_KEY"]

    for secret_key in _SECRET_AND_EXTERNAL_KEYS:
        assert secret_key in env_vars, f"Missing {secret_key} in render.yaml"
        assert env_vars[secret_key].get("sync") is False
        assert "value" not in env_vars[secret_key]
