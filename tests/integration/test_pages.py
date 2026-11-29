import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from app.core.config import Settings, settings
from app.main import create_app


@pytest.mark.parametrize("path", ["/", "/files", "/_ui"])
async def test_pages_return_200(test_app: FastAPI, path: str) -> None:
    transport = ASGITransport(app=test_app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get(path)

    assert response.status_code == 200
    assert "text/html" in response.headers["content-type"]
    assert '<html lang="ru" data-theme="system">' in response.text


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
    cookies = {"lang": cookie_lang, "theme": cookie_theme}
    async with AsyncClient(transport=transport, base_url="http://test", cookies=cookies) as client:
        response = await client.get("/")

    assert response.status_code == 200
    assert f'<html lang="{expected_lang}" data-theme="{expected_theme}">' in response.text


async def test_ui_showcase_returns_404_in_production(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    prod_settings = Settings(
        ENV="production",
        AUTH_PROVIDER="supabase",
        LLM_PROVIDER="openrouter",
    )
    prod_app = create_app(prod_settings)
    transport = ASGITransport(app=prod_app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/_ui")
    assert response.status_code == 404

    monkeypatch.setattr(settings, "ENV", "production")
    default_app = create_app()
    transport_default = ASGITransport(app=default_app)
    async with AsyncClient(transport=transport_default, base_url="http://test") as client:
        response_default = await client.get("/_ui")
    assert response_default.status_code == 404
