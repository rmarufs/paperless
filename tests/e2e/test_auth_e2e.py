from pathlib import Path

import pytest
from playwright.sync_api import Page

from app.integrations.auth.fake import FakeAuthProvider
from tests.fixtures.db import PlaywrightRunner

_SCREENSHOTS_DIR = Path(__file__).resolve().parents[2] / "test-results" / "screenshots"


@pytest.mark.parametrize(
    ("width", "height"),
    [
        (1440, 900),
        (390, 844),
    ],
)
def test_full_auth_journey_on_desktop_and_mobile(
    run_in_playwright: PlaywrightRunner,
    live_server_url: str,
    live_fake_auth: FakeAuthProvider,
    width: int,
    height: int,
) -> None:
    email = f"journey_{width}@example.com"
    initial_password = "password123"
    new_password = "newpassword456"

    def _scenario(page: Page) -> None:
        page.set_viewport_size({"width": width, "height": height})

        # 1. Registration -> confirmation message in the same card
        page.goto(f"{live_server_url}/register")
        assert not page.locator(".site-header .tabs").is_visible()
        assert not page.locator("nav.nav").is_visible()

        page.fill("#register-first-name", "Анна")
        page.fill("#register-last-name", "Петрова")
        page.fill("#register-profession", "Юрист")
        page.fill("#register-email", email)
        page.fill("#register-password", initial_password)
        page.click('#register-form button[type="submit"]')

        page.locator("#register-success").wait_for(state="visible")
        assert page.locator("#register-sent-email").inner_text() == email
        assert "Спам" in page.locator("#register-success").inner_text()

        # 2. Follow test confirmation link -> redirected to Home (/)
        signup_hash = live_fake_auth.get_signup_token_hash(email)
        assert signup_hash is not None
        page.goto(f"{live_server_url}/auth/confirm?token_hash={signup_hash}&type=signup")
        page.wait_for_url(f"{live_server_url}/")
        assert page.locator("h1.page-title").inner_text() == "Главная"
        assert page.locator("#logout-btn").is_visible()

        # 3. Logout (with confirmation dialog) -> redirected to /login
        page.click("#logout-btn")
        page.locator("#logout-confirm-dialog").wait_for(state="visible")
        page.click("#logout-confirm-btn")
        page.wait_for_url(f"{live_server_url}/login")
        assert page.locator("#login-form").is_visible()

        # 4. Login with wrong password -> error displayed below form
        page.fill("#login-email", email)
        page.fill("#login-password", "wrongpassword99")
        page.click('#login-form button[type="submit"]')
        page.locator("#auth-error").wait_for(state="visible")
        assert "Неверный email или пароль" in page.locator("#auth-error").inner_text()

        # 5. Login with valid password -> redirected to Home (/)
        page.fill("#login-password", initial_password)
        page.click('#login-form button[type="submit"]')
        page.wait_for_url(f"{live_server_url}/")
        assert page.locator("h1.page-title").inner_text() == "Главная"

        # 6. Switch language while logged in -> persists in profile across logout & re-login
        page.click("#lang-toggle")
        page.wait_for_load_state("networkidle")
        assert page.locator("html").get_attribute("lang") == "en"
        assert page.locator("h1.page-title").inner_text() == "Home"

        # Logout, switch guest cookie back to RU on /login, then log back in
        page.click("#logout-btn")
        page.locator("#logout-confirm-dialog").wait_for(state="visible")
        page.click("#logout-confirm-btn")
        page.wait_for_url(f"{live_server_url}/login")
        page.click("#lang-toggle")
        page.wait_for_load_state("networkidle")
        assert page.locator("html").get_attribute("lang") == "ru"

        # 7. Forgot password -> message -> recovery link -> set new password -> Home
        page.click('a[href="/forgot-password"]')
        page.wait_for_url(f"{live_server_url}/forgot-password")
        page.fill("#forgot-email", email)
        page.click('#forgot-form button[type="submit"]')
        page.locator("#forgot-success").wait_for(state="visible")
        assert "Спам" in page.locator("#forgot-success").inner_text()

        recovery_hash = live_fake_auth.get_recovery_token_hash(email)
        assert recovery_hash is not None
        page.goto(f"{live_server_url}/auth/confirm?token_hash={recovery_hash}&type=recovery")
        page.wait_for_url(f"{live_server_url}/reset-password")

        page.fill("#reset-password", new_password)
        page.fill("#reset-confirm-password", new_password)
        page.click('#reset-form button[type="submit"]')
        page.wait_for_url(f"{live_server_url}/")

        # Logout and log in with new password (login restores language from profile)
        page.click("#logout-btn")
        page.locator("#logout-confirm-dialog").wait_for(state="visible")
        page.click("#logout-confirm-btn")
        page.wait_for_url(f"{live_server_url}/login")
        page.context.add_cookies([{"name": "lang", "value": "ru", "url": live_server_url}])
        page.goto(f"{live_server_url}/login")
        assert page.locator("html").get_attribute("lang") == "ru"

        page.fill("#login-email", email)
        page.fill("#login-password", new_password)
        page.click('#login-form button[type="submit"]')
        page.wait_for_url(f"{live_server_url}/")
        assert page.locator("html").get_attribute("lang") == "en"
        assert page.locator("h1.page-title").inner_text() == "Home"

    run_in_playwright(_scenario)


def test_save_screenshots_for_login_and_register_in_both_themes_and_widths(
    run_in_playwright: PlaywrightRunner,
    live_server_url: str,
) -> None:
    _SCREENSHOTS_DIR.mkdir(parents=True, exist_ok=True)

    def _scenario(page: Page) -> None:
        viewports = [
            ("1440", 1440, 900),
            ("390", 390, 844),
        ]
        pages = [
            ("login", "/login"),
            ("register", "/register"),
        ]
        themes = ["light", "dark"]

        for page_slug, path in pages:
            for width_label, width, height in viewports:
                page.set_viewport_size({"width": width, "height": height})
                for theme in themes:
                    page.context.add_cookies(
                        [
                            {
                                "name": "theme",
                                "value": theme,
                                "url": live_server_url,
                            },
                            {
                                "name": "lang",
                                "value": "ru",
                                "url": live_server_url,
                            },
                        ]
                    )
                    page.goto(f"{live_server_url}{path}")
                    page.wait_for_load_state("networkidle")
                    screenshot_path = _SCREENSHOTS_DIR / f"{page_slug}-{width_label}-{theme}.png"
                    page.screenshot(path=str(screenshot_path), full_page=False)
                    assert screenshot_path.is_file()
                    assert screenshot_path.stat().st_size > 0

    run_in_playwright(_scenario)
