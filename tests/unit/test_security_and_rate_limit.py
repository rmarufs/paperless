from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any
from uuid import uuid4

import pytest
from fastapi import FastAPI, Request
from httpx import ASGITransport, AsyncClient
from starlette.responses import Response

from app.core.config import Settings
from app.core.cookies import (
    ACCESS_COOKIE_NAME,
    CSRF_COOKIE_NAME,
    REFRESH_COOKIE_NAME,
    set_auth_cookies,
    set_csrf_cookie,
)
from app.core.rate_limit import (
    InMemoryRateLimiter,
    RateLimitRule,
    get_client_ip,
)
from app.core.security import BodySizeLimitMiddleware
from app.integrations.auth.types import AuthSession, AuthUser
from app.repositories.health import DbRolePrivileges
from app.services.health import verify_production_startup
from tests.fixtures.db import assert_test_database_url


class _ManualClock:
    def __init__(self, initial: float = 1000.0) -> None:
        self.now = initial

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def test_rate_limiter_sliding_window_and_atomic_multi_rule() -> None:
    clock = _ManualClock(100.0)
    limiter = InMemoryRateLimiter(clock=clock)

    ip_email_rule = RateLimitRule(key="login:ip_email:1.2.3.4:a@b.com", limit=2, window_seconds=60)
    ip_rule = RateLimitRule(key="login:ip:1.2.3.4", limit=5, window_seconds=60)

    # First 2 requests allowed
    assert limiter.consume([ip_email_rule, ip_rule]).allowed is True
    clock.advance(10.0)
    assert limiter.consume([ip_email_rule, ip_rule]).allowed is True

    # 3rd request blocked by ip_email_rule (Retry-After = 50s); must NOT consume ip_rule slot
    blocked = limiter.consume([ip_email_rule, ip_rule])
    assert blocked.allowed is False
    assert blocked.retry_after == 50

    # Different email still has 3 slots left in ip_rule (2 consumed, not 3)
    other_email_rule = RateLimitRule(
        key="login:ip_email:1.2.3.4:other@b.com",
        limit=2,
        window_seconds=60,
    )
    assert limiter.consume([other_email_rule, ip_rule]).allowed is True
    assert limiter.consume([other_email_rule, ip_rule]).allowed is True
    third_email_rule = RateLimitRule(
        key="login:ip_email:1.2.3.4:third@b.com",
        limit=2,
        window_seconds=60,
    )
    assert limiter.consume([third_email_rule, ip_rule]).allowed is True
    # Now ip_rule has 5 entries -> 6th fails
    assert limiter.consume([third_email_rule, ip_rule]).allowed is False

    # Advance past first entry's window (50s -> total 60s since first call)
    clock.advance(50.0)
    assert limiter.consume([ip_email_rule, ip_rule]).allowed is True


def test_get_client_ip_respects_trust_proxy() -> None:
    scope_with_xff: dict[str, Any] = {
        "type": "http",
        "method": "POST",
        "path": "/auth/login",
        "headers": [(b"x-forwarded-for", b"203.0.113.42, 10.0.0.1")],
        "client": ("127.0.0.1", 12345),
    }
    request = Request(scope_with_xff)

    assert get_client_ip(request, trust_proxy=False) == "127.0.0.1"
    assert get_client_ip(request, trust_proxy=True) == "203.0.113.42"

    scope_no_xff: dict[str, Any] = {
        "type": "http",
        "method": "POST",
        "path": "/auth/login",
        "headers": [],
        "client": ("198.51.100.7", 54321),
    }
    assert get_client_ip(Request(scope_no_xff), trust_proxy=True) == "198.51.100.7"


def test_cookie_flags_for_development_and_production() -> None:
    user = AuthUser(
        user_id=uuid4(),
        email="user@example.com",
        first_name="Анна",
        last_name="Петрова",
        profession="Юрист",
    )
    session = AuthSession(
        user=user,
        access_token="acc-token-123",
        refresh_token="ref-token-456",
        expires_in=3600,
    )

    dev_settings = Settings(_env_file=None, ENV="development")
    dev_response = Response()
    set_auth_cookies(dev_response, session, dev_settings)
    set_csrf_cookie(dev_response, "csrf-value", dev_settings)
    dev_headers = dev_response.headers.getlist("set-cookie")

    for name, expect_httponly in (
        (ACCESS_COOKIE_NAME, True),
        (REFRESH_COOKIE_NAME, True),
        (CSRF_COOKIE_NAME, False),
    ):
        header = next(h for h in dev_headers if h.startswith(f"{name}="))
        lower = header.lower()
        assert "samesite=lax" in lower
        assert "secure" not in lower
        assert ("httponly" in lower) is expect_httponly

    prod_settings = Settings(
        _env_file=None,
        ENV="production",
        AUTH_PROVIDER="supabase",
        LLM_PROVIDER="openrouter",
        OPENROUTER_API_KEY="sk-or-test-key",
        SECRET_KEY="x" * 32,
    )
    prod_response = Response()
    set_auth_cookies(prod_response, session, prod_settings)
    set_csrf_cookie(prod_response, "csrf-value", prod_settings)
    prod_headers = prod_response.headers.getlist("set-cookie")

    for name, expect_httponly in (
        (ACCESS_COOKIE_NAME, True),
        (REFRESH_COOKIE_NAME, True),
        (CSRF_COOKIE_NAME, False),
    ):
        header = next(h for h in prod_headers if h.startswith(f"{name}="))
        lower = header.lower()
        assert "samesite=lax" in lower
        assert "; secure" in lower
        assert ("httponly" in lower) is expect_httponly


async def test_body_size_limit_middleware_aborts_streaming_body_early() -> None:
    mini_app = FastAPI()
    mini_app.state.custom_settings = Settings(
        _env_file=None,
        ENV="test",
        MAX_REQUEST_BODY_BYTES=1024,
    )
    mini_app.add_middleware(BodySizeLimitMiddleware)

    @mini_app.post("/upload")
    async def _echo(request: Request) -> dict[str, int]:
        body = await request.body()
        return {"size": len(body)}

    chunks_yielded = 0

    async def _huge_stream() -> AsyncIterator[bytes]:
        nonlocal chunks_yielded
        for _ in range(100):
            chunks_yielded += 1
            yield b"a" * 400

    transport = ASGITransport(app=mini_app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.post("/upload", content=_huge_stream())

    assert resp.status_code == 413
    assert resp.json()["code"] == "request_too_large"
    # Stopped as soon as 3 * 400 = 1200 > 1024 without reading all 100 chunks
    assert chunks_yielded <= 4


@pytest.mark.parametrize(
    ("is_superuser", "bypass_rls", "should_fail"),
    [
        (True, False, True),
        (False, True, True),
        (True, True, True),
        (False, False, False),
    ],
)
async def test_verify_production_startup_checks_pg_roles(
    monkeypatch: pytest.MonkeyPatch,
    is_superuser: bool,
    bypass_rls: bool,
    should_fail: bool,
) -> None:
    prod_settings = Settings(
        _env_file=None,
        ENV="production",
        AUTH_PROVIDER="supabase",
        LLM_PROVIDER="openrouter",
        OPENROUTER_API_KEY="sk-or-test-key",
        SECRET_KEY="z" * 40,
    )

    @asynccontextmanager
    async def _fake_session_factory() -> AsyncIterator[Any]:
        yield object()

    async def _fake_get_privileges(self: Any) -> DbRolePrivileges:
        return DbRolePrivileges(
            role_name="test_role",
            is_superuser=is_superuser,
            bypass_rls=bypass_rls,
        )

    monkeypatch.setattr(
        "app.repositories.health.HealthRepository.get_current_role_privileges",
        _fake_get_privileges,
    )

    if should_fail:
        with pytest.raises(RuntimeError, match="Production startup aborted"):
            await verify_production_startup(prod_settings, _fake_session_factory)  # type: ignore[arg-type]
    else:
        await verify_production_startup(prod_settings, _fake_session_factory)  # type: ignore[arg-type]


def test_assert_test_database_url_rejects_non_test_db() -> None:
    assert_test_database_url("postgresql+asyncpg://paperless_app@localhost:5432/paperless_test")
    with pytest.raises(RuntimeError, match="non-test database"):
        assert_test_database_url("postgresql+asyncpg://paperless_app@localhost:5432/paperless")
