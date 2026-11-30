from pathlib import Path

from playwright.sync_api import Page

from tests.fixtures.db import PlaywrightRunner

_SCREENSHOTS_DIR = Path(__file__).resolve().parents[2] / "test-results" / "screenshots"


def _body_bg_hex(page: Page) -> str:
    return str(
        page.evaluate(
            """() => {
                const rgb = window.getComputedStyle(document.body).backgroundColor;
                const match = rgb.match(/^rgba?\\((\\d+),\\s*(\\d+),\\s*(\\d+)/);
                if (!match) return rgb;
                const toHex = (n) => Number(n).toString(16).padStart(2, "0").toUpperCase();
                return "#" + toHex(match[1]) + toHex(match[2]) + toHex(match[3]);
            }"""
        )
    )


def _has_horizontal_scroll(page: Page) -> bool:
    return bool(
        page.evaluate(
            "() => document.documentElement.scrollWidth > document.documentElement.clientWidth"
        )
    )


def _login_e2e_user(page: Page, live_server_url: str) -> None:
    page.goto(f"{live_server_url}/_ui")
    status_code = page.evaluate(
        """async () => {
            const match = document.cookie.match(/(?:^|;\\s*)csrf_token=([^;]+)/);
            const csrf = match ? decodeURIComponent(match[1]) : "";
            const resp = await fetch("/auth/login", {
                method: "POST",
                headers: {
                    "Content-Type": "application/json",
                    "X-CSRF-Token": csrf,
                },
                body: JSON.stringify({
                    email: "e2e@example.com",
                    password: "password123",
                }),
            });
            return resp.status;
        }"""
    )
    assert status_code == 200


def test_desktop_and_mobile_navigation_visibility(
    run_in_playwright: PlaywrightRunner,
    live_server_url: str,
) -> None:
    def _scenario(page: Page) -> None:
        _login_e2e_user(page, live_server_url)

        # 1440 px: desktop header tabs visible, mobile bottom nav hidden
        page.set_viewport_size({"width": 1440, "height": 900})
        page.goto(f"{live_server_url}/")
        assert page.locator(".site-header .tabs").is_visible()
        assert not page.locator("nav.nav").is_visible()
        assert page.locator(".site-header .tabs").inner_text().strip().splitlines() == [
            "Главная",
            "Файлы",
        ]

        # 390 px: desktop header tabs hidden, mobile bottom nav visible, no horizontal scroll
        page.set_viewport_size({"width": 390, "height": 844})
        page.goto(f"{live_server_url}/")
        assert not page.locator(".site-header .tabs").is_visible()
        assert page.locator("nav.nav").is_visible()
        assert page.locator("nav.nav a").count() == 2
        assert not _has_horizontal_scroll(page)

        # Also check no horizontal scroll at 360 px and across breakpoints on /, /files, /_ui
        for check_path in ("/", "/files", "/_ui"):
            page.goto(f"{live_server_url}{check_path}")
            for width in (360, 390, 768, 900, 1280, 1440):
                page.set_viewport_size({"width": width, "height": 844})
                assert not _has_horizontal_scroll(page), (
                    f"Horizontal scroll detected on {check_path} at {width}px"
                )

    run_in_playwright(_scenario)


def test_language_and_theme_switching_and_system_dark_emulation(
    run_in_playwright: PlaywrightRunner,
    live_server_url: str,
) -> None:
    def _scenario(page: Page) -> None:
        _login_e2e_user(page, live_server_url)
        page.set_viewport_size({"width": 1440, "height": 900})
        page.emulate_media(color_scheme="light")
        page.goto(f"{live_server_url}/")

        # Default: lang=ru, data-theme=system (light background when system is light)
        assert page.locator("html").get_attribute("lang") == "ru"
        assert page.locator("html").get_attribute("data-theme") == "system"
        assert page.locator("h1.page-title").inner_text() == "Главная"
        assert _body_bg_hex(page) == "#FBFAF6"

        # Emulate dark color scheme while data-theme is system -> background becomes #000000
        page.emulate_media(color_scheme="dark")
        assert _body_bg_hex(page) == "#000000"

        # Click theme toggle: system -> light (stays #FBFAF6 even with dark system preference)
        page.locator("#theme-toggle").click()
        assert page.locator("html").get_attribute("data-theme") == "light"
        assert _body_bg_hex(page) == "#FBFAF6"

        # Click theme toggle: light -> dark (#000000 even if system preference is light)
        page.emulate_media(color_scheme="light")
        page.locator("#theme-toggle").click()
        assert page.locator("html").get_attribute("data-theme") == "dark"
        assert _body_bg_hex(page) == "#000000"

        # Click theme toggle: dark -> system (back to system light -> #FBFAF6)
        page.locator("#theme-toggle").click()
        assert page.locator("html").get_attribute("data-theme") == "system"
        assert _body_bg_hex(page) == "#FBFAF6"

        # Switch language RU -> EN (reloads page and changes labels)
        page.locator("#lang-toggle").click()
        page.wait_for_load_state("networkidle")
        assert page.locator("html").get_attribute("lang") == "en"
        assert page.locator("h1.page-title").inner_text() == "Home"
        assert page.locator("#lang-toggle").inner_text().strip() == "EN"

        # Switch language EN -> RU
        page.locator("#lang-toggle").click()
        page.wait_for_load_state("networkidle")
        assert page.locator("html").get_attribute("lang") == "ru"
        assert page.locator("h1.page-title").inner_text() == "Главная"
        assert page.locator("#lang-toggle").inner_text().strip() == "RU"

    run_in_playwright(_scenario)


def test_save_screenshots_for_home_and_ui_in_both_themes_and_widths(
    run_in_playwright: PlaywrightRunner,
    live_server_url: str,
) -> None:
    _SCREENSHOTS_DIR.mkdir(parents=True, exist_ok=True)

    def _scenario(page: Page) -> None:
        _login_e2e_user(page, live_server_url)
        viewports = [
            ("1440", 1440, 900),
            ("390", 390, 844),
        ]
        pages = [
            ("home", "/", False),
            ("ui", "/_ui", True),
        ]
        themes = ["light", "dark"]

        for page_slug, path, full_page in pages:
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
                    page.screenshot(path=str(screenshot_path), full_page=full_page)
                    assert screenshot_path.is_file()
                    assert screenshot_path.stat().st_size > 0

    run_in_playwright(_scenario)


def test_theme_and_language_toggle_feedback_icons_toast_and_reduced_motion(
    run_in_playwright: PlaywrightRunner,
    live_server_url: str,
) -> None:
    def _scenario(page: Page) -> None:
        csp_errors: list[str] = []
        page.on(
            "console",
            lambda msg: (
                csp_errors.append(msg.text)
                if "Content Security Policy" in msg.text or msg.type == "error"
                else None
            ),
        )

        _login_e2e_user(page, live_server_url)

        for width, height in ((1440, 900), (390, 844)):
            page.set_viewport_size({"width": width, "height": height})
            page.emulate_media(color_scheme="light", reduced_motion="no-preference")
            page.context.add_cookies(
                [
                    {"name": "theme", "value": "system", "url": live_server_url},
                    {"name": "lang", "value": "ru", "url": live_server_url},
                ]
            )
            page.goto(f"{live_server_url}/", wait_until="networkidle")

            theme_btn = page.locator("#theme-toggle")
            lang_btn = page.locator("#lang-toggle")
            toast = page.locator("#header-tool-toast")
            assert toast.get_attribute("aria-live") == "polite"

            # Initial system state
            assert theme_btn.get_attribute("data-theme-icon") == "system"
            assert theme_btn.get_attribute("aria-label") == "Тема: как в системе. Сменить"

            # Click 1: system -> light (sun icon + aria-label + toast)
            theme_btn.click()
            assert theme_btn.get_attribute("data-theme-icon") == "light"
            assert theme_btn.get_attribute("aria-label") == "Тема: светлая. Сменить"
            assert theme_btn.get_attribute("title") == "Тема: светлая. Сменить"
            assert "is-visible" in (toast.get_attribute("class") or "")
            assert toast.inner_text().strip() == "Светлая тема"
            assert not _has_horizontal_scroll(page)

            # Click 2: light -> dark (moon icon + aria-label + toast)
            theme_btn.click()
            assert theme_btn.get_attribute("data-theme-icon") == "dark"
            assert theme_btn.get_attribute("aria-label") == "Тема: тёмная. Сменить"
            assert toast.inner_text().strip() == "Тёмная тема"
            assert not _has_horizontal_scroll(page)

            # Click 3: dark -> system (half-circle icon + aria-label + toast)
            theme_btn.click()
            assert theme_btn.get_attribute("data-theme-icon") == "system"
            assert theme_btn.get_attribute("aria-label") == "Тема: как в системе. Сменить"
            assert toast.inner_text().strip() == "Как в системе"

            # Language switch RU -> EN -> RU updates label, aria-label, and shows toast
            assert lang_btn.inner_text().strip() == "RU"
            assert lang_btn.get_attribute("aria-label") == "Язык: русский. Сменить"
            lang_btn.click()
            page.wait_for_load_state("networkidle")
            assert lang_btn.inner_text().strip() == "EN"
            assert lang_btn.get_attribute("aria-label") == "Language: English. Switch"
            assert "is-visible" in (toast.get_attribute("class") or "")
            assert toast.inner_text().strip() == "English"

            lang_btn.click()
            page.wait_for_load_state("networkidle")
            assert lang_btn.inner_text().strip() == "RU"
            assert "is-visible" in (toast.get_attribute("class") or "")
            assert toast.inner_text().strip() == "Русский"

        # prefers-reduced-motion: animations/transitions disabled, toast still appears
        page.set_viewport_size({"width": 1440, "height": 900})
        page.emulate_media(reduced_motion="reduce")
        page.goto(f"{live_server_url}/", wait_until="networkidle")

        durations = page.evaluate(
            """() => {
                const btn = document.getElementById("theme-toggle");
                const icon = document.querySelector(".theme-icon-light");
                const toast = document.getElementById("header-tool-toast");
                const langLabel = document.querySelector(".lang-code-label");
                langLabel.classList.add("is-entering");
                return {
                    btnTransition: getComputedStyle(btn).transitionDuration,
                    iconTransition: getComputedStyle(icon).transitionDuration,
                    toastTransition: getComputedStyle(toast).transitionDuration,
                    langAnimation: getComputedStyle(langLabel).animationName,
                };
            }"""
        )
        assert durations["btnTransition"] == "0s"
        assert durations["iconTransition"] == "0s"
        assert durations["toastTransition"] == "0s"
        assert durations["langAnimation"] == "none"

        page.locator("#theme-toggle").click()
        toast = page.locator("#header-tool-toast")
        assert "is-visible" in (toast.get_attribute("class") or "")
        assert toast.inner_text().strip() == "Светлая тема"
        # Reset theme back to system so e2e user profile stays clean
        page.locator("#theme-toggle").click()
        page.locator("#theme-toggle").click()
        assert page.locator("html").get_attribute("data-theme") == "system"

        assert csp_errors == [], f"Unexpected console/CSP errors: {csp_errors}"

    run_in_playwright(_scenario)
