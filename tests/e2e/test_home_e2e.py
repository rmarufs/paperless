import re
from pathlib import Path
from uuid import uuid4

import pytest
from playwright.sync_api import Page

from app.integrations.auth.fake import FakeAuthProvider
from app.integrations.llm.fake import FakeLLMProvider
from tests.fixtures.db import PlaywrightRunner

FILES_DIR = Path(__file__).resolve().parents[1] / "fixtures" / "files"
SCREENSHOTS_DIR = Path(__file__).resolve().parents[2] / "test-results" / "screenshots"


def _login_fresh_user(
    page: Page,
    live_server_url: str,
    live_fake_auth: FakeAuthProvider,
    email: str,
    *,
    first_name: str = "Маруф",
) -> None:
    live_fake_auth.seed_confirmed_user(
        email=email,
        password="password123",
        first_name=first_name,
        last_name="Каримов",
        profession="Юрист",
    )
    page.goto(f"{live_server_url}/login")
    status_code = page.evaluate(
        """async (email) => {
            const match = document.cookie.match(/(?:^|;\\s*)csrf_token=([^;]+)/);
            const csrf = match ? decodeURIComponent(match[1]) : "";
            const resp = await fetch("/auth/login", {
                method: "POST",
                headers: {
                    "Content-Type": "application/json",
                    "X-CSRF-Token": csrf,
                },
                body: JSON.stringify({ email, password: "password123" }),
            });
            return resp.status;
        }""",
        email,
    )
    assert status_code == 200


def _has_horizontal_scroll(page: Page) -> bool:
    return bool(
        page.evaluate(
            "() => document.documentElement.scrollWidth > document.documentElement.clientWidth"
        )
    )


def _set_theme(page: Page, theme: str) -> None:
    page.evaluate(
        """(theme) => {
            document.documentElement.setAttribute("data-theme", theme);
            document.cookie = "theme=" + theme + "; Path=/; Max-Age=31536000; SameSite=Lax";
        }""",
        theme,
    )


def _create_collection(page: Page, name: str) -> str:
    col_id = page.evaluate(
        """async (name) => {
            const match = document.cookie.match(/(?:^|;\\s*)csrf_token=([^;]+)/);
            const csrf = match ? decodeURIComponent(match[1]) : "";
            const resp = await fetch("/api/collections", {
                method: "POST",
                headers: {
                    "Content-Type": "application/json",
                    "X-CSRF-Token": csrf,
                },
                body: JSON.stringify({ name }),
            });
            if (!resp.ok) throw new Error("Failed to create collection: " + resp.status);
            const data = await resp.json();
            return data.id;
        }""",
        name,
    )
    return str(col_id)


def _send_chat_via_api(page: Page, question: str) -> None:
    ok = page.evaluate(
        """async (question) => {
            const match = document.cookie.match(/(?:^|;\\s*)csrf_token=([^;]+)/);
            const csrf = match ? decodeURIComponent(match[1]) : "";
            const resp = await fetch("/api/chats/messages", {
                method: "POST",
                headers: {
                    "Content-Type": "application/json",
                    "X-CSRF-Token": csrf,
                },
                body: JSON.stringify({ chat_id: null, text: question }),
            });
            if (!resp.ok) return false;
            await resp.text();
            return true;
        }""",
        question,
    )
    assert ok is True


@pytest.mark.parametrize(
    ("width", "height"),
    [
        (1440, 900),
        (390, 844),
    ],
)
def test_home_empty_states_full_layout_filters_delete_logout_and_screenshots(
    live_server_url: str,
    live_fake_auth: FakeAuthProvider,
    live_fake_llm: FakeLLMProvider,
    run_in_playwright: PlaywrightRunner,
    width: int,
    height: int,
) -> None:
    SCREENSHOTS_DIR.mkdir(parents=True, exist_ok=True)
    email = f"home-e2e-{width}-{uuid4().hex[:8]}@example.com"
    live_fake_llm.reset()
    live_fake_llm.mode = "search"

    def _scenario(page: Page) -> None:
        page.set_viewport_size({"width": width, "height": height})
        _login_fresh_user(page, live_server_url, live_fake_auth, email, first_name="Маруф")
        _set_theme(page, "light")

        # 1. Empty Files check (/files with 0 files shows clear empty state + upload button).
        page.goto(f"{live_server_url}/files")
        page.locator("#files-empty").wait_for(state="visible", timeout=10000)
        assert "Здесь пока нет файлов" in page.locator("#files-empty-title").inner_text()
        assert page.locator("#files-empty-upload-btn").is_visible()
        assert not _has_horizontal_scroll(page)

        # 2. Empty Home (0 files): greeting with user's name, 3 steps, upload btn, FAB hidden.
        page.goto(f"{live_server_url}/")
        page.locator("#home-empty-onboarding").wait_for(state="visible", timeout=10000)
        assert "Здравствуйте, Маруф" in page.locator("#home-greeting").inner_text()
        assert page.locator(".home-step").count() == 3
        assert page.locator("#home-empty-upload-btn").is_visible()
        assert "до 9 МБ" in page.locator("#home-onboarding-hint").inner_text()
        assert "до 100 файлов" in page.locator("#home-onboarding-hint").inner_text()
        assert not page.locator("#home-chat-fab").is_visible()
        assert not _has_horizontal_scroll(page)

        # Screenshots: empty Home (light & dark).
        _set_theme(page, "light")
        page.screenshot(path=str(SCREENSHOTS_DIR / f"home-empty-{width}-light.png"))
        _set_theme(page, "dark")
        page.screenshot(path=str(SCREENSHOTS_DIR / f"home-empty-{width}-dark.png"))
        _set_theme(page, "light")

        # 3. Upload directly from Home -> transitions to Recent files + "No chats" prompt.
        page.locator("#home-upload-input").set_input_files(str(FILES_DIR / "sample_utf8.txt"))
        page.locator("#home-recent-section").wait_for(state="visible", timeout=20000)
        assert "sample_utf8.txt" in page.locator("#home-recent-list").inner_text()
        assert "Загружен" in page.locator("#home-recent-list").inner_text()

        # Section link "Все файлы →" points to /files.
        all_files_link = page.locator("#home-recent-all-link")
        assert all_files_link.is_visible()
        assert all_files_link.get_attribute("href") == "/files"

        # With 1 recent file, desktop shows dashed upload card in column 2; mobile hides it.
        upload_card = page.locator("#home-recent-upload-card")
        if width >= 900:
            assert upload_card.is_visible()
            assert "Загрузить файл" in upload_card.inner_text()
            assert "PDF, Word, Excel, CSV, TXT" in upload_card.inner_text()
        else:
            assert not upload_card.is_visible()

        # Files exist, 0 chats: "Новый чат" card + italic example + visible FAB.
        page.locator("#home-no-chats").wait_for(state="visible", timeout=10000)
        assert "Задайте первый вопрос" in page.locator("#home-no-chats").inner_text()
        assert "Саламова" in page.locator("#home-no-chats").inner_text()
        assert page.locator("#home-chat-fab").is_visible()
        assert not _has_horizontal_scroll(page)

        # Screenshots: Home with files & no chats (light & dark).
        _set_theme(page, "light")
        page.screenshot(path=str(SCREENSHOTS_DIR / f"home-no-chats-{width}-light.png"))
        _set_theme(page, "dark")
        page.screenshot(path=str(SCREENSHOTS_DIR / f"home-no-chats-{width}-dark.png"))
        _set_theme(page, "light")

        # 4. Prepare full Home: second collection "Договоры" + PDF, empty collection "Архив",
        #    open files so last_opened_at is populated, and create 5 chats ("5 из 14").
        contracts_id = _create_collection(page, "Договоры")
        empty_col_id = _create_collection(page, "Архив")

        page.goto(f"{live_server_url}/files")
        page.locator(f'#files-chips button[data-collection-id="{contracts_id}"]').click()
        page.locator("#files-upload-input").set_input_files(
            str(FILES_DIR / "sample_3pages_with_image.pdf")
        )
        pdf_row = page.locator(".file-row[data-file-id]").filter(
            has_text="sample_3pages_with_image.pdf"
        )
        pdf_row.locator(".st.ok", has_text="Готов").wait_for(state="visible", timeout=20000)
        pdf_file_id = pdf_row.get_attribute("data-file-id")
        assert pdf_file_id is not None

        # Open PDF from files so last_opened_from="files".
        page.goto(f"{live_server_url}/files/{pdf_file_id}?from=files")
        page.locator("#viewer-doc").wait_for(state="visible", timeout=10000)

        # Create 5 chats (2 matching sample_3pages_with_image.pdf / sample_utf8.txt + 3 others).
        _send_chat_via_api(page, "Контакты поддержки в памятке")
        _send_chat_via_api(page, "Что на странице 2 документа?")
        _send_chat_via_api(page, "Условия договора поставки")
        _send_chat_via_api(page, "Платежи за октябрь")
        _send_chat_via_api(page, "Штраф за просрочку")

        # 5. Full Home checks.
        page.goto(f"{live_server_url}/")
        page.locator("#home-chats-list .ch-row").first.wait_for(state="visible", timeout=10000)
        assert page.locator("#home-chats-counter").inner_text().strip() == "5 из 14"
        assert page.locator("#home-chats-list .ch-row").count() == 5
        # 1 opened file + 1 uploaded file fill both recent slots with their own labels.
        assert page.locator("#home-recent-list .rf-item").count() == 2
        recent_text = page.locator("#home-recent-list").inner_text()
        assert "sample_3pages_with_image.pdf" in recent_text
        assert "Открыт из файлов" in recent_text
        assert "sample_utf8.txt" in recent_text
        assert "Загружен" in recent_text
        assert not _has_horizontal_scroll(page)

        if width >= 900:
            assert page.locator("#home-chats-list .cc.new").is_visible()
            # Chats counter aligns to the right edge of the unified Home grid.
            grid_align = page.evaluate(
                """() => {
                    const recent = document.querySelector("#home-recent-list")
                        .getBoundingClientRect();
                    const chats = document.querySelector("#home-chats-list")
                        .getBoundingClientRect();
                    const counter = document.querySelector("#home-chats-counter")
                        .getBoundingClientRect();
                    return {
                        recentRight: recent.right,
                        chatsRight: chats.right,
                        counterRight: counter.right,
                    };
                }"""
            )
            assert abs(grid_align["counterRight"] - grid_align["chatsRight"]) <= 2.5
            assert abs(grid_align["recentRight"] - grid_align["chatsRight"]) <= 2.5

            # Desktop: ⋯ menu button is hidden (opacity 0) until hovering the chat card.
            first_row = page.locator("#home-chats-list .ch-row").first
            menu_btn = first_row.locator(".chat-menu-btn")
            page.mouse.move(0, 0)
            page.wait_for_timeout(180)
            opacity_idle = float(
                menu_btn.evaluate("el => parseFloat(getComputedStyle(el).opacity)")
            )
            assert opacity_idle == 0.0
            first_row.hover()
            page.wait_for_timeout(200)
            opacity_hover = float(
                menu_btn.evaluate("el => parseFloat(getComputedStyle(el).opacity)")
            )
            assert opacity_hover == 1.0
            page.mouse.move(0, 0)
            page.wait_for_timeout(180)
        else:
            # Mobile: ⋯ menu button is always visible (opacity 1).
            first_menu_btn = page.locator("#home-chats-list .ch-row .chat-menu-btn").first
            opacity_mobile = float(
                first_menu_btn.evaluate("el => parseFloat(getComputedStyle(el).opacity)")
            )
            assert opacity_mobile == 1.0
            # Mobile FAB should sit above the bottom nav bar without overlapping it.
            fab_box = page.locator("#home-chat-fab").bounding_box()
            nav_box = page.locator("nav.nav").bounding_box()
            assert fab_box is not None and nav_box is not None
            assert fab_box["y"] + fab_box["height"] <= nav_box["y"]

        # Chat cards display clean plain-text preview (no [n] markers or Markdown).
        preview_texts = page.locator("#home-chats-list .ch-preview").all_inner_texts()
        assert len(preview_texts) >= 1
        assert all("[1]" not in text and "**" not in text for text in preview_texts)

        # Screenshots: full Home (light & dark).
        _set_theme(page, "light")
        page.screenshot(path=str(SCREENSHOTS_DIR / f"home-full-{width}-light.png"))
        _set_theme(page, "dark")
        page.screenshot(path=str(SCREENSHOTS_DIR / f"home-full-{width}-dark.png"))
        _set_theme(page, "light")

        # 6. Collection chip filtering + URL ?c=id + empty collection state.
        page.locator(f'#home-chips button[data-collection-id="{contracts_id}"]').click()
        page.wait_for_url(re.compile(rf"\?c={re.escape(contracts_id)}"), timeout=5000)
        page.wait_for_function(
            "() => document.querySelectorAll('#home-recent-list .rf-item').length === 1",
            timeout=10000,
        )
        assert "sample_3pages_with_image.pdf" in page.locator("#home-recent-list").inner_text()

        # Empty collection ("Архив") -> shows "В этой коллекции пока пусто" + "Все" link.
        page.locator(f'#home-chips button[data-collection-id="{empty_col_id}"]').click()
        page.locator("#home-collection-empty").wait_for(state="visible", timeout=10000)
        assert "В этой коллекции пока пусто" in page.locator("#home-collection-empty").inner_text()
        page.locator("#home-collection-all-btn").click()
        page.locator("#home-chats-list .ch-row").first.wait_for(state="visible", timeout=10000)
        assert "?c=" not in page.url

        # 7. Rename chat via ⋯ menu (Esc cancels, Enter saves without reload).
        first_chat_row = page.locator("#home-chats-list .ch-row").first
        original_title = first_chat_row.locator(".ch-title").inner_text().strip()
        first_chat_row.locator(".chat-menu-btn").click()
        menu_items = page.locator("#home-chat-menu .action-menu-item")
        assert "Переименовать" in menu_items.nth(0).inner_text()
        assert "Удалить" in menu_items.nth(1).inner_text()
        menu_items.nth(0).click()

        rename_dialog = page.locator("#home-rename-dialog")
        rename_dialog.wait_for(state="visible", timeout=5000)
        rename_input = page.locator("#home-rename-input")
        assert rename_input.input_value() == original_title
        rename_input.fill("Отменённое имя")
        page.keyboard.press("Escape")
        rename_dialog.wait_for(state="hidden", timeout=5000)
        assert first_chat_row.locator(".ch-title").inner_text().strip() == original_title

        first_chat_row.locator(".chat-menu-btn").click()
        page.locator("#home-chat-menu .action-menu-item").nth(0).click()
        rename_dialog.wait_for(state="visible", timeout=5000)
        rename_input.fill("Итоги по договору")
        rename_input.press("Enter")
        rename_dialog.wait_for(state="hidden", timeout=5000)
        page.wait_for_function(
            "() => (document.querySelector('#home-chats-list .ch-row .ch-title')"
            "?.textContent || '').trim() === 'Итоги по договору'",
            timeout=5000,
        )

        # Open that renamed chat and test inline rename in header (Esc cancels, Enter saves).
        first_chat_row.locator(".ch-link").click()
        page.wait_for_url(re.compile(r"/chat/"), timeout=10000)
        page.locator("#chat-full-root [data-chat-title-trigger]").wait_for(
            state="visible", timeout=10000
        )
        assert page.locator("#chat-full-root [data-chat-title]").inner_text().strip() == (
            "Итоги по договору"
        )
        page.locator("#chat-full-root [data-chat-title-trigger]").click()
        header_input = page.locator("#chat-full-root [data-chat-title-input]")
        header_input.wait_for(state="visible", timeout=5000)
        header_input.fill("Не сохранять")
        header_input.press("Escape")
        header_input.wait_for(state="hidden", timeout=5000)
        assert page.locator("#chat-full-root [data-chat-title]").inner_text().strip() == (
            "Итоги по договору"
        )

        page.locator("#chat-full-root [data-chat-title-trigger]").click()
        header_input.wait_for(state="visible", timeout=5000)
        header_input.fill("Согласованный договор")
        header_input.press("Enter")
        header_input.wait_for(state="hidden", timeout=5000)
        assert page.locator("#chat-full-root [data-chat-title]").inner_text().strip() == (
            "Согласованный договор"
        )

        # Verify updated title is persisted on Home without needing extra edits.
        page.goto(f"{live_server_url}/")
        page.locator("#home-chats-list .ch-row").first.wait_for(state="visible", timeout=10000)
        assert page.locator("#home-chats-list .ch-row .ch-title").first.inner_text().strip() == (
            "Согласованный договор"
        )

        # 8. Delete chat via ⋯ menu with confirmation dialog.
        first_chat_menu = page.locator("#home-chats-list .ch-row .chat-menu-btn").first
        first_chat_menu.click()
        page.locator("#home-chat-menu .action-menu-item.danger").click()
        page.locator("#home-delete-dialog").wait_for(state="visible", timeout=5000)
        page.locator("#home-delete-confirm").click()
        page.wait_for_function(
            "() => (document.querySelector('#home-chats-counter')?.textContent || '').trim()"
            " === '4 из 14'",
            timeout=10000,
        )
        assert page.locator("#home-chats-list .ch-row").count() == 4

        # 8. Floating chat button opens /chat.
        page.locator("#home-chat-fab").click()
        page.wait_for_url(f"{live_server_url}/chat", timeout=10000)

        # 9. Logout confirmation dialog: Cancel & Escape keep session; Confirm logs out.
        page.goto(f"{live_server_url}/")
        page.locator("#logout-btn").wait_for(state="visible", timeout=5000)

        # Cancel keeps user logged in, focus starts on "Отмена".
        page.locator("#logout-btn").click()
        logout_dialog = page.locator("#logout-confirm-dialog")
        logout_dialog.wait_for(state="visible", timeout=5000)
        assert "Выйти из аккаунта?" in logout_dialog.inner_text()
        active_id = page.evaluate("() => document.activeElement?.id || ''")
        assert active_id == "logout-cancel-btn"
        page.locator("#logout-cancel-btn").click()
        logout_dialog.wait_for(state="hidden", timeout=5000)
        assert page.url == f"{live_server_url}/"

        # Escape closes without logging out.
        page.locator("#logout-btn").click()
        logout_dialog.wait_for(state="visible", timeout=5000)
        page.keyboard.press("Escape")
        logout_dialog.wait_for(state="hidden", timeout=5000)
        assert page.url == f"{live_server_url}/"

        # Confirm logs out -> /login.
        page.locator("#logout-btn").click()
        logout_dialog.wait_for(state="visible", timeout=5000)
        page.locator("#logout-confirm-btn").click()
        page.wait_for_url(f"{live_server_url}/login", timeout=10000)

    run_in_playwright(_scenario)
