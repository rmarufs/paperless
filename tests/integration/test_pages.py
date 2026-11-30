from uuid import uuid4

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from app.core.config import Settings, settings
from app.core.cookies import ACCESS_COOKIE_NAME
from app.integrations.auth.fake import FakeAuthProvider
from app.main import create_app


def _auth_cookies_for_test_app(test_app: FastAPI) -> dict[str, str]:
    provider: FakeAuthProvider = test_app.state.auth_provider
    token = provider.issue_access_token(uuid4())
    return {ACCESS_COOKIE_NAME: token}


@pytest.mark.parametrize("path", ["/", "/files", "/_ui"])
async def test_pages_return_200(test_app: FastAPI, path: str) -> None:
    transport = ASGITransport(app=test_app)
    cookies = _auth_cookies_for_test_app(test_app)
    async with AsyncClient(transport=transport, base_url="http://test", cookies=cookies) as client:
        response = await client.get(path)

    assert response.status_code == 200
    assert "text/html" in response.headers["content-type"]
    assert '<html lang="ru" data-theme="system">' in response.text


@pytest.mark.parametrize("path", ["/", "/files"])
async def test_protected_pages_redirect_to_login_without_auth(
    test_app: FastAPI,
    path: str,
) -> None:
    transport = ASGITransport(app=test_app)
    async with AsyncClient(
        transport=transport,
        base_url="http://test",
        follow_redirects=False,
    ) as client:
        response = await client.get(path)

    assert response.status_code in {302, 303}
    assert response.headers["location"] == "/login"


@pytest.mark.parametrize(
    "path",
    ["/login", "/register", "/forgot-password", "/reset-password"],
)
async def test_auth_pages_return_200_to_guest(
    test_app: FastAPI,
    path: str,
) -> None:
    transport = ASGITransport(app=test_app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get(path)

    assert response.status_code == 200
    assert "text/html" in response.headers["content-type"]
    assert 'class="tabs"' not in response.text
    assert 'class="nav"' not in response.text


@pytest.mark.parametrize("path", ["/login", "/register"])
async def test_login_and_register_redirect_authenticated_user_to_home(
    test_app: FastAPI,
    path: str,
) -> None:
    transport = ASGITransport(app=test_app)
    cookies = _auth_cookies_for_test_app(test_app)
    async with AsyncClient(
        transport=transport,
        base_url="http://test",
        cookies=cookies,
        follow_redirects=False,
    ) as client:
        response = await client.get(path)

    assert response.status_code in {302, 303}
    assert response.headers["location"] == "/"


@pytest.mark.parametrize(
    ("cookie_lang", "cookie_theme", "expected_lang", "expected_theme"),
    [
        ("ru", "light", "ru", "light"),
        ("en", "dark", "en", "dark"),
        ("en", "system", "en", "system"),
        ("invalid", "invalid", "ru", "system"),
    ],
)
async def test_html_lang_and_data_theme_come_from_cookies(
    test_app: FastAPI,
    cookie_lang: str,
    cookie_theme: str,
    expected_lang: str,
    expected_theme: str,
) -> None:
    transport = ASGITransport(app=test_app)
    cookies = {
        **_auth_cookies_for_test_app(test_app),
        "lang": cookie_lang,
        "theme": cookie_theme,
    }
    async with AsyncClient(transport=transport, base_url="http://test", cookies=cookies) as client:
        response = await client.get("/")

    assert response.status_code == 200
    assert f'<html lang="{expected_lang}" data-theme="{expected_theme}">' in response.text


async def test_ui_showcase_returns_404_in_production(
    test_app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    prod_settings = Settings(
        _env_file=None,
        ENV="production",
        AUTH_PROVIDER="supabase",
        LLM_PROVIDER="openrouter",
        OPENROUTER_API_KEY="sk-or-test-key",
        SECRET_KEY="x" * 32,
    )
    prod_app = create_app(
        prod_settings,
        session_factory=test_app.state.session_factory,
    )
    prod_app.dependency_overrides = dict(test_app.dependency_overrides)
    transport = ASGITransport(app=prod_app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/_ui")
    assert response.status_code == 404

    monkeypatch.setattr(settings, "ENV", "production")
    monkeypatch.setattr(settings, "AUTH_PROVIDER", "supabase")
    monkeypatch.setattr(settings, "LLM_PROVIDER", "openrouter")
    monkeypatch.setattr(settings, "FAKE_LLM_MODE", "")
    monkeypatch.setattr(settings, "OPENROUTER_API_KEY", "sk-or-test-key")
    monkeypatch.setattr(settings, "SECRET_KEY", "x" * 32)
    default_app = create_app(session_factory=test_app.state.session_factory)
    default_app.dependency_overrides = dict(test_app.dependency_overrides)
    transport_default = ASGITransport(app=default_app)
    async with AsyncClient(transport=transport_default, base_url="http://test") as client:
        response_default = await client.get("/_ui")
    assert response_default.status_code == 404
