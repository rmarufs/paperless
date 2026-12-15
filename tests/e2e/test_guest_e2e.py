import socket
import threading
import time
from collections.abc import Iterator
from pathlib import Path

import pytest
import uvicorn
from playwright.sync_api import ConsoleMessage, Page

from app.core.config import settings
from tests.fixtures.db import PlaywrightRunner, _build_app_with_db_url, _get_free_port

FILES_DIR = Path(__file__).resolve().parents[1] / "fixtures" / "files"


@pytest.fixture(scope="module")
def guest_live_server_url(migrated_test_db: None) -> Iterator[str]:
    _ = migrated_test_db
    port = _get_free_port()
    base_url = f"http://127.0.0.1:{port}"
    application, test_engine, _, _ = _build_app_with_db_url(
        settings.TEST_MIGRATION_DATABASE_URL,
        fake_llm_mode="search",
    )
    application.state.custom_settings = settings.model_copy(
        update={
            "APP_BASE_URL": base_url,
            "FAKE_LLM_MODE": "search",
            "GUEST_MODE_ENABLED": True,
            "GUEST_SIGNUPS_PER_IP_PER_HOUR": 20,
            "GUEST_SIGNUPS_PER_IP_PER_DAY": 50,
        },
    )
    config = uvicorn.Config(
        application,
        host="127.0.0.1",
        port=port,
        log_level="warning",
    )
    server = uvicorn.Server(config=config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()

    deadline = time.monotonic() + 10.0
    while time.monotonic() < deadline:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            if sock.connect_ex(("127.0.0.1", port)) == 0:
                break
        time.sleep(0.05)
    else:
        msg = f"Guest live test server failed to start on port {port}"
        raise RuntimeError(msg)

    try:
        yield base_url
    finally:
        server.should_exit = True
        thread.join(timeout=5.0)
        test_engine.sync_engine.dispose()


def _has_horizontal_scroll(page: Page) -> bool:
    return bool(
        page.evaluate(
            "() => document.documentElement.scrollWidth > document.documentElement.clientWidth"
        )
    )


def test_disabled_guest_mode_keeps_redirect_to_login(
    run_in_playwright: PlaywrightRunner,
    live_server_url: str,
) -> None:
    def _scenario(page: Page) -> None:
        page.goto(f"{live_server_url}/")
        page.wait_for_url(f"{live_server_url}/login")
        assert page.locator("#login-form").is_visible()
        assert page.locator("#guest-start-btn").count() == 0

    run_in_playwright(_scenario)


@pytest.mark.parametrize(
    ("width", "height"),
    [
        (1440, 900),
        (390, 844),
    ],
)
def test_guest_welcome_login_upload_viewer_and_chat_e2e(
    run_in_playwright: PlaywrightRunner,
    guest_live_server_url: str,
    width: int,
    height: int,
) -> None:
    def _scenario(page: Page) -> None:
        console_errors: list[str] = []
        page_errors: list[str] = []

        def _on_console(msg: ConsoleMessage) -> None:
            if msg.type == "error":
                console_errors.append(msg.text)

        page.on("console", _on_console)
        page.on("pageerror", lambda exc: page_errors.append(str(exc)))
        page.set_viewport_size({"width": width, "height": height})

        # 1. Welcome page in RU and EN + dark theme without horizontal overflow
        page.goto(f"{guest_live_server_url}/", wait_until="networkidle")
        assert page.url == f"{guest_live_server_url}/"
        assert page.locator("#guest-start-btn").is_visible()
        assert "Попробовать без регистрации" in page.locator("#guest-start-btn").inner_text()
        assert page.locator("#welcome-login-link").is_visible()
        assert not _has_horizontal_scroll(page)

        # Toggle language to EN and theme on welcome page, then back to RU
        page.click("#lang-toggle")
        page.wait_for_load_state("networkidle")
        assert page.locator("html").get_attribute("lang") == "en"
        assert "Try without signing up" in page.locator("#guest-start-btn").inner_text()
        page.click("#theme-toggle")
        page.click("#lang-toggle")
        page.wait_for_load_state("networkidle")
        assert page.locator("html").get_attribute("lang") == "ru"

        # 2. Start guest session via button (POST /auth/guest with CSRF)
        page.click("#guest-start-btn")
        page.locator("#home-page").wait_for(state="visible", timeout=10000)
        assert page.locator("body").get_attribute("data-guest") == "true"

        # Neutral greeting without "User"
        page.locator("#home-empty-onboarding").wait_for(state="visible", timeout=10000)
        greeting = page.locator("#home-greeting").inner_text().strip()
        assert greeting == "Здравствуйте"

        # Switching theme as guest updates cookie without firing a failing 403 settings PATCH
        page.click("#theme-toggle")

        # Forbidden pages redirect back to home
        page.goto(f"{guest_live_server_url}/forgot-password")
        page.wait_for_url(f"{guest_live_server_url}/")
        page.goto(f"{guest_live_server_url}/reset-password")
        page.wait_for_url(f"{guest_live_server_url}/")

        # 3. Upload a file on /files and wait until ready
        page.goto(f"{guest_live_server_url}/files", wait_until="networkidle")
        sample_file = FILES_DIR / "sample_utf8.txt"
        page.locator("#files-upload-input").set_input_files(str(sample_file))
        row = page.locator(".file-row[data-file-id]").filter(has_text=sample_file.name)
        row.locator(".st.ok", has_text="Готов").wait_for(state="visible", timeout=20000)
        file_id = row.get_attribute("data-file-id")
        assert file_id is not None

        # 4. Open document in viewer
        page.goto(f"{guest_live_server_url}/files/{file_id}", wait_until="networkidle")
        assert page.locator(".vhd .t1").inner_text().strip() == sample_file.name

        # 5. Ask a question in chat and verify assistant response with source card
        page.goto(f"{guest_live_server_url}/chat", wait_until="networkidle")
        page.fill("[data-chat-input]", "Контакты поддержки администратору")
        page.click("[data-chat-send]")
        page.locator("#chat-full-root .a").first.wait_for(state="visible", timeout=15000)
        page.locator("#chat-full-root .src").first.wait_for(state="visible", timeout=15000)

        # 6. Reload persists guest session and uploaded file
        page.goto(f"{guest_live_server_url}/files", wait_until="networkidle")
        assert (
            page.locator(".file-row[data-file-id]").filter(has_text=sample_file.name).is_visible()
        )
        assert console_errors == []
        assert page_errors == []

    run_in_playwright(_scenario)


def _seed_guest_usage_rows(user_id: str, count: int) -> None:
    import asyncio
    from concurrent.futures import ThreadPoolExecutor

    from sqlalchemy import text
    from sqlalchemy.ext.asyncio import create_async_engine

    async def _insert() -> None:
        eng = create_async_engine(settings.TEST_MIGRATION_DATABASE_URL)
        try:
            async with eng.begin() as conn:
                for _ in range(count):
                    await conn.execute(
                        text(
                            "INSERT INTO app.llm_usage "
                            "(user_id, message_id, model, prompt_tokens, completion_tokens, calls) "
                            "VALUES (CAST(:uid AS uuid), NULL, 'fake/test-model', 10, 5, 1)"
                        ),
                        {"uid": user_id},
                    )
        finally:
            await eng.dispose()

    with ThreadPoolExecutor(max_workers=1) as pool:
        pool.submit(asyncio.run, _insert()).result()


def test_guest_question_limit_shows_remaining_and_register_cta(
    run_in_playwright: PlaywrightRunner,
    guest_live_server_url: str,
) -> None:
    def _scenario(page: Page) -> None:
        page.set_viewport_size({"width": 1440, "height": 900})

        # Start a fresh guest session
        page.goto(f"{guest_live_server_url}/", wait_until="networkidle")
        page.click("#guest-start-btn")
        page.locator("#home-page").wait_for(state="visible", timeout=10000)

        # Fetch guest user_id via /auth/me
        me_data = page.evaluate(
            """async () => {
                const resp = await fetch("/auth/me");
                return await resp.json();
            }"""
        )
        assert me_data["is_guest"] is True
        guest_id = str(me_data["id"])

        # Open /chat -> quota line shows guest remaining questions (NOT "на сегодня")
        page.goto(f"{guest_live_server_url}/chat", wait_until="networkidle")
        quota_el = page.locator("[data-chat-quota]")
        quota_el.wait_for(state="visible", timeout=10000)
        page.wait_for_function(
            "() => (document.querySelector('[data-chat-quota]')?.textContent || '').includes('10')",
            timeout=10000,
        )
        quota_text = quota_el.inner_text()
        assert "10 вопросов" in quota_text
        assert "на сегодня" not in quota_text

        # Exhaust all 10 guest session questions
        _seed_guest_usage_rows(guest_id, 10)
        page.reload(wait_until="networkidle")
        page.wait_for_function(
            "() => (document.querySelector('[data-chat-quota]')?.textContent || '').includes('0')",
            timeout=10000,
        )

        # Send 11th question -> clean limit message + "Зарегистрироваться" link, no retry button
        page.fill("[data-chat-input]", "Ещё один вопрос сверх лимита")
        page.click("[data-chat-send]")
        err_box = page.locator("#chat-full-root .chat-err")
        err_box.wait_for(state="visible", timeout=10000)
        assert "Лимит гостевого режима" in err_box.inner_text()
        assert err_box.locator(".btn-retry").count() == 0

        cta = err_box.locator("a.btn-register-cta")
        assert cta.is_visible()
        assert cta.get_attribute("href") == "/register"
        cta.click()
        page.wait_for_url(f"{guest_live_server_url}/register")
        assert page.locator("#register-form").is_visible()

    run_in_playwright(_scenario)


def test_guest_entry_from_login_and_register_pages(
    run_in_playwright: PlaywrightRunner,
    guest_live_server_url: str,
) -> None:
    def _scenario(page: Page) -> None:
        page.set_viewport_size({"width": 1440, "height": 900})

        # 1. Start guest session from /login
        page.goto(f"{guest_live_server_url}/login", wait_until="networkidle")
        assert page.locator("#guest-try-btn").is_visible()
        page.click("#guest-try-btn")
        page.locator("#home-page").wait_for(state="visible", timeout=10000)
        assert page.locator("body").get_attribute("data-guest") == "true"
        assert page.locator("#guest-header-indicator").is_visible()

        # 2. Visiting /register while already a guest hides the guest-try button
        page.goto(f"{guest_live_server_url}/register", wait_until="networkidle")
        assert page.locator("#register-form").is_visible()
        assert page.locator("#guest-try-btn").count() == 0

        # 3. Exit guest mode via logout dialog
        page.goto(f"{guest_live_server_url}/", wait_until="networkidle")
        page.click("#logout-btn")
        page.locator("#logout-confirm-dialog").wait_for(state="visible", timeout=5000)
        assert page.locator("#logout-dialog-body").is_visible()
        page.click("#logout-confirm-btn")
        page.locator("#guest-start-btn").wait_for(state="visible", timeout=10000)

        # 4. Start guest session from /register
        page.goto(f"{guest_live_server_url}/register", wait_until="networkidle")
        assert page.locator("#guest-try-btn").is_visible()
        page.click("#guest-try-btn")
        page.locator("#home-page").wait_for(state="visible", timeout=10000)
        assert page.locator("body").get_attribute("data-guest") == "true"

    run_in_playwright(_scenario)


@pytest.mark.parametrize(
    ("width", "height"),
    [
        (1440, 900),
        (390, 844),
    ],
)
def test_guest_header_indicator_banner_once_and_logout_dialog_e2e(
    run_in_playwright: PlaywrightRunner,
    guest_live_server_url: str,
    width: int,
    height: int,
) -> None:
    def _scenario(page: Page) -> None:
        console_errors: list[str] = []
        page_errors: list[str] = []

        def _on_console(msg: ConsoleMessage) -> None:
            if msg.type == "error":
                console_errors.append(msg.text)

        page.on("console", _on_console)
        page.on("pageerror", lambda exc: page_errors.append(str(exc)))
        page.set_viewport_size({"width": width, "height": height})

        # Start guest session
        page.goto(f"{guest_live_server_url}/", wait_until="networkidle")
        page.click("#guest-start-btn")
        page.locator("#home-page").wait_for(state="visible", timeout=10000)

        # Quiet header indicator & register link visible without horizontal overflow
        assert page.locator("#guest-header-indicator").is_visible()
        assert "Гостевой режим" in page.locator("#guest-header-indicator").inner_text()
        reg_link = page.locator("#guest-header-register")
        assert reg_link.is_visible()
        assert reg_link.get_attribute("href") == "/register"

        # One-time banner appears on first visit to home with TTL and cookie/device warning
        banner = page.locator("#guest-notice-banner")
        banner.wait_for(state="visible", timeout=5000)
        banner_text = banner.inner_text()
        assert "Данные гостя не сохранятся" in banner_text
        assert "7" in banner_text
        assert not _has_horizontal_scroll(page)

        # Check dark theme layout as well
        page.click("#theme-toggle")
        page.click("#theme-toggle")
        assert not _has_horizontal_scroll(page)

        # Dismiss banner -> hidden immediately and stays hidden across reload & navigation
        page.click("#guest-banner-close")
        banner.wait_for(state="hidden", timeout=5000)
        page.reload(wait_until="networkidle")
        assert banner.is_hidden()

        page.goto(f"{guest_live_server_url}/files", wait_until="networkidle")
        assert page.locator("#guest-header-indicator").is_visible()
        assert banner.is_hidden()
        assert not _has_horizontal_scroll(page)

        # Logout dialog shows warning; cancel keeps session, confirm exits guest mode
        page.click("#logout-btn")
        dialog = page.locator("#logout-confirm-dialog")
        dialog.wait_for(state="visible", timeout=5000)
        assert page.locator("#logout-dialog-body").is_visible()
        assert "потерян" in page.locator("#logout-dialog-body").inner_text()
        page.click("#logout-cancel-btn")
        dialog.wait_for(state="hidden", timeout=5000)
        assert page.locator("body").get_attribute("data-guest") == "true"

        page.click("#logout-btn")
        dialog.wait_for(state="visible", timeout=5000)
        page.click("#logout-confirm-btn")
        page.locator("#guest-start-btn").wait_for(state="visible", timeout=10000)

        assert console_errors == []
        assert page_errors == []

    run_in_playwright(_scenario)
