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
