import re
from pathlib import Path
from uuid import uuid4

import pytest
from playwright.sync_api import ConsoleMessage, Page

from app.integrations.auth.fake import FakeAuthProvider
from tests.fixtures.db import PlaywrightRunner

FILES_DIR = Path(__file__).resolve().parents[1] / "fixtures" / "files"
JOURNEY_SHOTS_DIR = Path(__file__).resolve().parents[2] / "test-results" / "screenshots" / "journey"


@pytest.mark.parametrize(
    ("width", "height"),
    [
        (1440, 900),
        (390, 844),
    ],
)
def test_full_user_journey_desktop_and_mobile(
    run_in_playwright: PlaywrightRunner,
    live_server_url: str,
    live_fake_auth: FakeAuthProvider,
    width: int,
    height: int,
) -> None:
    JOURNEY_SHOTS_DIR.mkdir(parents=True, exist_ok=True)
    tag = f"{width}"
    email = f"journey_user_{width}_{uuid4().hex[:8]}@example.com"
    initial_password = "Password123!"
    new_password = "NewPassword456!"

    def _scenario(page: Page) -> None:
        console_errors: list[str] = []
        page_errors: list[str] = []

        def _on_console(msg: ConsoleMessage) -> None:
            if msg.type == "error" or "Content Security Policy" in msg.text:
                console_errors.append(f"[{msg.type}] {msg.text}")

        page.on("console", _on_console)
        page.on("pageerror", lambda exc: page_errors.append(str(exc)))
        page.set_viewport_size({"width": width, "height": height})
        page.emulate_media(color_scheme="light")

        # 1. Register -> confirm link from fake auth -> lands on empty Home with greeting by name
        page.goto(f"{live_server_url}/register", wait_until="networkidle")
        page.fill("#register-first-name", "Мария")
        page.fill("#register-last-name", "Соколова")
        page.fill("#register-profession", "Юрист")
        page.fill("#register-email", email)
        page.fill("#register-password", initial_password)
        page.click('#register-form button[type="submit"]')
        page.locator("#register-success").wait_for(state="visible", timeout=10000)
        assert email in page.locator("#register-sent-email").inner_text()

        signup_hash = live_fake_auth.get_signup_token_hash(email)
        assert signup_hash is not None
        page.goto(
            f"{live_server_url}/auth/confirm?token_hash={signup_hash}&type=signup",
            wait_until="networkidle",
        )
        page.wait_for_url(f"{live_server_url}/", timeout=10000)

        # Logout and log in via login form to verify full sign-in flow as well
        page.click("#logout-btn")
        page.locator("#logout-confirm-dialog").wait_for(state="visible", timeout=5000)
        page.click("#logout-confirm-btn")
        page.wait_for_url(f"{live_server_url}/login", timeout=10000)

        page.fill("#login-email", email)
        page.fill("#login-password", initial_password)
        page.click('#login-form button[type="submit"]')
        page.wait_for_url(f"{live_server_url}/", timeout=10000)

        # 2. Empty Home with greeting by name -> upload 5 formats from Home + scan rejection
        page.locator("#home-empty-onboarding").wait_for(state="visible", timeout=10000)
        assert "Здравствуйте, Мария" in page.locator("#home-greeting").inner_text()
        page.screenshot(path=str(JOURNEY_SHOTS_DIR / f"01-home-empty-{tag}.png"))

        fixture_files = [
            FILES_DIR / "sample_3pages_with_image.pdf",
            FILES_DIR / "sample_doc.docx",
            FILES_DIR / "sample_workbook.xlsx",
            FILES_DIR / "sample_cp1251.csv",
            FILES_DIR / "sample_utf8.txt",
        ]
        page.locator("#home-upload-input").set_input_files([str(p) for p in fixture_files])
        page.locator("#home-recent-section").wait_for(state="visible", timeout=25000)

        # Verify all 5 files reach "Готов" on /files
        page.goto(f"{live_server_url}/files", wait_until="networkidle")
        for fpath in fixture_files:
            row = page.locator(".file-row[data-file-id]").filter(has_text=fpath.name)
            row.locator(".st.ok", has_text="Готов").wait_for(state="visible", timeout=25000)

        # Upload scan PDF -> rejected with clear error "В файле нет текста"
        page.locator("#files-upload-input").set_input_files(str(FILES_DIR / "sample_scan.pdf"))
        scan_row = page.locator(".file-row").filter(has_text="sample_scan.pdf")
        scan_row.locator(".st.err", has_text="Ошибка").wait_for(state="visible", timeout=20000)
        assert "В файле нет текста" in scan_row.inner_text()
        page.screenshot(path=str(JOURNEY_SHOTS_DIR / f"02-files-uploaded-{tag}.png"))

        # 3. Create collection "Договоры", move PDF into it, verify chip filters on Home
        page.click("#add-collection-btn")
        col_input = page.locator(".chip-inline-input")
        col_input.wait_for(state="visible", timeout=5000)
        col_input.fill("Договоры")
        col_input.press("Enter")
        page.locator("#files-chips button", has_text="Договоры").wait_for(
            state="visible", timeout=5000
        )

        pdf_row = page.locator(".file-row[data-file-id]").filter(
            has_text="sample_3pages_with_image.pdf"
        )
        pdf_row.locator('[data-action="file-menu"]').click()
        page.locator('#files-action-menu [data-menu-action="move"]').click()
        page.locator("#files-move-dialog").wait_for(state="visible", timeout=5000)
        page.locator("#move-dialog-list button", has_text="Договоры").click()
        page.locator("#files-move-dialog").wait_for(state="hidden", timeout=5000)

        # 4. Search by title with typo in "Файлах"
        page.fill("#files-search", "workbok")
        page.wait_for_timeout(500)
        xlsx_row = page.locator(".file-row[data-file-id]").filter(has_text="sample_workbook.xlsx")
        assert xlsx_row.is_visible()
        assert not pdf_row.is_visible()
        page.click("#files-search-clear")
        pdf_row.wait_for(state="visible", timeout=5000)

        # Verify collection chip on Home filters recent files
        page.goto(f"{live_server_url}/", wait_until="networkidle")
        home_contracts_chip = page.locator("#home-chips button", has_text="Договоры")
        home_contracts_chip.wait_for(state="visible", timeout=10000)
        home_contracts_chip.click()
        page.wait_for_function(
            "() => document.querySelectorAll('#home-recent-list .rf-item').length === 1",
            timeout=10000,
        )
        assert "sample_3pages_with_image.pdf" in page.locator("#home-recent-list").inner_text()
        page.locator("#home-chips button", has_text="Все").click()

        # 5. Ask a question in chat -> answer with source -> click source -> viewer with highlight
        page.goto(f"{live_server_url}/chat", wait_until="networkidle")
        chat_input = page.locator("#chat-full-root [data-chat-input]")
        chat_input.fill("Какая пеня при просрочке?")
        page.locator("#chat-full-root [data-chat-send]").click()

        source_card = page.locator("#chat-full-root .src").first
        source_card.wait_for(state="visible", timeout=20000)
        page.screenshot(path=str(JOURNEY_SHOTS_DIR / f"03-chat-answer-{tag}.png"))

        source_card.click()
        page.wait_for_url(re.compile(r"/files/.+\?.*chunk="), timeout=15000)
        page.locator("#viewer-doc mark.hl").first.wait_for(state="visible", timeout=15000)

        if width >= 900:
            side_panel = page.locator("#chat-side-panel")
            side_panel.wait_for(state="visible", timeout=10000)
            assert side_panel.is_visible()
        page.screenshot(path=str(JOURNEY_SHOTS_DIR / f"04-viewer-highlight-{tag}.png"))

        # 6. Second question in the same chat, rename chat, verify new title on Home
        if width >= 900:
            side_input = page.locator("#chat-side-panel [data-chat-input]")
            side_input.fill("Контакты поддержки")
            page.locator("#chat-side-panel [data-chat-send]").click()
            page.wait_for_function(
                "() => document.querySelectorAll('#chat-side-panel .chat-turn').length >= 2"
                " && document.querySelector('#chat-side-panel [data-chat-send]')"
                "?.getAttribute('data-state') === 'send'",
                timeout=20000,
            )
            page.locator('#chat-side-panel [data-chat-action="expand"]').click()
            page.wait_for_url(re.compile(r"/chat/"), timeout=10000)
        else:
            page.locator("#viewer-back").click()
            page.wait_for_url(re.compile(r"/chat/"), timeout=10000)
            full_input = page.locator("#chat-full-root [data-chat-input]")
            full_input.fill("Контакты поддержки")
            page.locator("#chat-full-root [data-chat-send]").click()
            page.wait_for_function(
                "() => document.querySelectorAll('#chat-full-root .chat-turn').length >= 2"
                " && document.querySelector('#chat-full-root [data-chat-send]')"
                "?.getAttribute('data-state') === 'send'",
                timeout=20000,
            )

        saved_chat_url = page.url
        chat_id = saved_chat_url.rstrip("/").rsplit("/", 1)[-1]
        page.locator("#chat-full-root [data-chat-title-trigger]").click()
        title_input = page.locator("#chat-full-root [data-chat-title-input]")
        title_input.wait_for(state="visible", timeout=5000)
        title_input.fill("Проверка договора поставки")
        with page.expect_response(
            lambda resp: (
                resp.request.method == "PATCH" and resp.url.endswith(f"/api/chats/{chat_id}")
            ),
            timeout=5000,
        ) as rename_resp_info:
            title_input.press("Enter")
        assert rename_resp_info.value.status == 200
        title_input.wait_for(state="hidden", timeout=5000)
        assert (
            page.locator("#chat-full-root [data-chat-title]").inner_text().strip()
            == "Проверка договора поставки"
        )

        page.goto(f"{live_server_url}/", wait_until="networkidle")
        page.locator("#home-chats-list .ch-row").first.wait_for(state="visible", timeout=10000)
        assert "Проверка договора поставки" in page.locator("#home-chats-list").inner_text()
        page.screenshot(path=str(JOURNEY_SHOTS_DIR / f"05-home-renamed-chat-{tag}.png"))

        # 7. Replace cited PDF, then delete it -> citation in saved chat becomes inactive
        page.goto(f"{live_server_url}/files", wait_until="networkidle")
        pdf_row = page.locator(".file-row[data-file-id]").filter(
            has_text="sample_3pages_with_image.pdf"
        )
        pdf_row.locator('[data-action="file-menu"]').click()
        with page.expect_file_chooser() as fc_info:
            page.locator('#files-action-menu [data-menu-action="replace"]').click()
        fc_info.value.set_files(str(FILES_DIR / "sample_cp1251.txt"))

        replaced_row = page.locator(".file-row[data-file-id]").filter(has_text="sample_cp1251.txt")
        replaced_row.locator(".st.ok", has_text="Готов").wait_for(state="visible", timeout=20000)

        replaced_row.locator('[data-action="file-menu"]').click()
        page.locator('#files-action-menu [data-menu-action="delete"]').click()
        page.locator("#files-confirm-dialog").wait_for(state="visible", timeout=5000)
        page.click("#confirm-dialog-submit")
        page.locator("#files-confirm-dialog").wait_for(state="hidden", timeout=5000)
        replaced_row.wait_for(state="hidden", timeout=10000)

        page.goto(saved_chat_url, wait_until="networkidle")
        unavailable_src = page.locator("#chat-full-root .src.is-unavailable").first
        unavailable_src.wait_for(state="visible", timeout=10000)
        assert "Файл удалён или заменён" in unavailable_src.inner_text()

        # 8. Switch to EN and dark theme on Home -> persist across reload
        page.goto(f"{live_server_url}/", wait_until="networkidle")
        page.click("#theme-toggle")  # system -> light
        page.click("#theme-toggle")  # light -> dark
        assert page.locator("html").get_attribute("data-theme") == "dark"
        page.click("#lang-toggle")
        page.wait_for_load_state("networkidle")
        assert page.locator("html").get_attribute("lang") == "en"
        assert page.locator("html").get_attribute("data-theme") == "dark"

        page.reload(wait_until="networkidle")
        assert page.locator("html").get_attribute("lang") == "en"
        assert page.locator("html").get_attribute("data-theme") == "dark"
        page.screenshot(path=str(JOURNEY_SHOTS_DIR / f"06-dark-en-{tag}.png"))

        # 9. Logout with confirmation -> reset password via fake link -> login with new password
        page.click("#logout-btn")
        page.locator("#logout-confirm-dialog").wait_for(state="visible", timeout=5000)
        page.click("#logout-confirm-btn")
        page.wait_for_url(f"{live_server_url}/login", timeout=10000)

        page.click('a[href="/forgot-password"]')
        page.wait_for_url(f"{live_server_url}/forgot-password", timeout=10000)
        page.fill("#forgot-email", email)
        page.click('#forgot-form button[type="submit"]')
        page.locator("#forgot-success").wait_for(state="visible", timeout=10000)

        recovery_hash = live_fake_auth.get_recovery_token_hash(email)
        assert recovery_hash is not None
        page.goto(
            f"{live_server_url}/auth/confirm?token_hash={recovery_hash}&type=recovery",
            wait_until="networkidle",
        )
        page.wait_for_url(f"{live_server_url}/reset-password", timeout=10000)
        page.fill("#reset-password", new_password)
        page.fill("#reset-confirm-password", new_password)
        page.click('#reset-form button[type="submit"]')
        page.wait_for_url(f"{live_server_url}/", timeout=10000)

        page.click("#logout-btn")
        page.locator("#logout-confirm-dialog").wait_for(state="visible", timeout=5000)
        page.click("#logout-confirm-btn")
        page.wait_for_url(f"{live_server_url}/login", timeout=10000)

        page.fill("#login-email", email)
        page.fill("#login-password", new_password)
        page.click('#login-form button[type="submit"]')
        page.wait_for_url(f"{live_server_url}/", timeout=10000)

        assert console_errors == [], f"Console errors during journey ({width}px): {console_errors}"
        assert page_errors == [], f"Page errors during journey ({width}px): {page_errors}"

    run_in_playwright(_scenario)
