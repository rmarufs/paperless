from pathlib import Path
from uuid import uuid4

from playwright.sync_api import Page

from app.integrations.auth.fake import FakeAuthProvider
from app.integrations.llm.fake import FakeLLMProvider
from tests.fixtures.db import PlaywrightRunner

FILES_DIR = Path(__file__).resolve().parents[1] / "fixtures" / "files"
TYPOGRAPHY_DIR = Path(__file__).resolve().parents[2] / "test-results" / "screenshots" / "typography"


def _set_theme(page: Page, theme: str) -> None:
    page.evaluate(
        """(theme) => {
            document.documentElement.setAttribute("data-theme", theme);
            document.cookie = "theme=" + theme + "; Path=/; Max-Age=31536000; SameSite=Lax";
        }""",
        theme,
    )


def _has_horizontal_scroll(page: Page) -> bool:
    return bool(
        page.evaluate(
            "() => document.documentElement.scrollWidth > document.documentElement.clientWidth"
        )
    )


def _capture_page(page: Page, name: str, width: int) -> None:
    for theme in ("light", "dark"):
        _set_theme(page, theme)
        page.wait_for_timeout(80)
        assert not _has_horizontal_scroll(page), (
            f"Horizontal overflow on {name} at {width}px ({theme})"
        )
        body_size = float(
            page.evaluate("() => parseFloat(getComputedStyle(document.body).fontSize)")
        )
        assert body_size == 16.0, f"Expected 16px body font-size on {name}, got {body_size}"
        page.screenshot(path=str(TYPOGRAPHY_DIR / f"{name}-{width}-{theme}.png"))


def test_all_pages_typography_and_screenshots(
    live_server_url: str,
    live_fake_auth: FakeAuthProvider,
    live_fake_llm: FakeLLMProvider,
    run_in_playwright: PlaywrightRunner,
) -> None:
    TYPOGRAPHY_DIR.mkdir(parents=True, exist_ok=True)
    email = f"typography-{uuid4().hex[:8]}@example.com"
    live_fake_llm.reset()
    live_fake_llm.mode = "search"
    live_fake_auth.seed_confirmed_user(
        email=email,
        password="password123",
        first_name="Анна",
        last_name="Смирнова",
        profession="Аналитик",
    )

    def _scenario(page: Page) -> None:
        # 1. Public pages: /login and /register on 1440px and 390px.
        for width, height in ((1440, 900), (390, 844)):
            page.set_viewport_size({"width": width, "height": height})
            page.goto(f"{live_server_url}/login")
            page.locator("form").wait_for(state="visible", timeout=10000)
            _capture_page(page, "login", width)

            page.goto(f"{live_server_url}/register")
            page.locator("form").wait_for(state="visible", timeout=10000)
            _capture_page(page, "register", width)

        # 2. Authenticate and seed realistic files + chat.
        page.set_viewport_size({"width": 1440, "height": 900})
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

        # Upload PDF & TXT via /files.
        page.goto(f"{live_server_url}/files")
        page.locator("#files-upload-input").set_input_files(
            [
                str(FILES_DIR / "sample_3pages_with_image.pdf"),
                str(FILES_DIR / "sample_utf8.txt"),
            ]
        )
        pdf_row = page.locator(".file-row[data-file-id]").filter(
            has_text="sample_3pages_with_image.pdf"
        )
        pdf_row.locator(".st.ok", has_text="Готов").wait_for(state="visible", timeout=20000)
        txt_row = page.locator(".file-row[data-file-id]").filter(has_text="sample_utf8.txt")
        txt_row.locator(".st.ok", has_text="Готов").wait_for(state="visible", timeout=20000)
        pdf_file_id = pdf_row.get_attribute("data-file-id")
        assert pdf_file_id is not None

        # Create a chat with an assistant response & citations via API.
        chat_id = page.evaluate(
            """async () => {
                const match = document.cookie.match(/(?:^|;\\s*)csrf_token=([^;]+)/);
                const csrf = match ? decodeURIComponent(match[1]) : "";
                const resp = await fetch("/api/chats/messages", {
                    method: "POST",
                    headers: {
                        "Content-Type": "application/json",
                        "X-CSRF-Token": csrf,
                    },
                    body: JSON.stringify({
                        chat_id: null,
                        text: "Что на странице 2 документа?",
                    }),
                });
                const raw = await resp.text();
                const m = raw.match(/"chat_id"\\s*:\\s*"([^"]+)"/);
                return m ? m[1] : "";
            }"""
        )
        assert chat_id

        # 3. Authenticated pages: /, /files, /files/{id}, /chat/{id} on 1440px and 390px.
        for width, height in ((1440, 900), (390, 844)):
            page.set_viewport_size({"width": width, "height": height})

            page.goto(f"{live_server_url}/")
            page.locator("#home-chats-list .ch-row").first.wait_for(state="visible", timeout=10000)
            _capture_page(page, "home", width)

            page.goto(f"{live_server_url}/files")
            page.locator(".file-row[data-file-id]").first.wait_for(state="visible", timeout=10000)
            _capture_page(page, "files", width)

            page.goto(f"{live_server_url}/files/{pdf_file_id}")
            page.locator("#viewer-doc").wait_for(state="visible", timeout=10000)
            _capture_page(page, "viewer", width)

            page.goto(f"{live_server_url}/chat/{chat_id}")
            page.locator("#chat-full-root .chat-turn").first.wait_for(
                state="visible", timeout=10000
            )
            _capture_page(page, "chat", width)

    run_in_playwright(_scenario)
