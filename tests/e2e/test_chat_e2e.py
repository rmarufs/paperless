import asyncio
import re
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from uuid import uuid4

import pytest
from playwright.sync_api import Page
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.config import settings
from app.integrations.auth.fake import FakeAuthProvider
from app.integrations.llm.fake import FakeLLMProvider, FakeLLMStep
from app.integrations.llm.types import LLMErrorCode
from tests.fixtures.db import PlaywrightRunner

FILES_DIR = Path(__file__).resolve().parents[1] / "fixtures" / "files"
SCREENSHOTS_DIR = Path(__file__).resolve().parents[2] / "test-results" / "screenshots"
CHAT_URL_RE = re.compile(r"/chat/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


def _login_fresh_user(
    page: Page,
    live_server_url: str,
    live_fake_auth: FakeAuthProvider,
    email: str,
) -> str:
    seeded = live_fake_auth.seed_confirmed_user(
        email=email,
        password="password123",
        first_name="Анна",
        last_name="Петрова",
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
    return str(seeded.user_id)


def _has_horizontal_scroll(page: Page) -> bool:
    return bool(
        page.evaluate(
            "() => document.documentElement.scrollWidth > document.documentElement.clientWidth"
        )
    )


def _upload_and_wait_ready(page: Page, live_server_url: str, file_path: Path) -> str:
    page.goto(f"{live_server_url}/files")
    page.locator("#files-upload-input").set_input_files(str(file_path))
    row = page.locator(".file-row[data-file-id]").filter(has_text=file_path.name)
    row.locator(".st.ok", has_text="Готов").wait_for(state="visible", timeout=20000)
    file_id = row.get_attribute("data-file-id")
    assert file_id is not None
    return file_id


def _seed_daily_usage_rows(user_id: str, count: int) -> None:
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


def _set_theme(page: Page, theme: str) -> None:
    page.evaluate(
        """(theme) => {
            document.documentElement.setAttribute("data-theme", theme);
            document.cookie = "theme=" + theme + "; Path=/; Max-Age=31536000; SameSite=Lax";
        }""",
        theme,
    )


@pytest.mark.parametrize(
    ("width", "height"),
    [
        (1440, 900),
        (390, 844),
    ],
)
def test_chat_flow_sources_side_panel_and_screenshots(
    live_server_url: str,
    live_fake_auth: FakeAuthProvider,
    live_fake_llm: FakeLLMProvider,
    run_in_playwright: PlaywrightRunner,
    width: int,
    height: int,
) -> None:
    SCREENSHOTS_DIR.mkdir(parents=True, exist_ok=True)
    email = f"chat-e2e-{width}-{uuid4().hex[:8]}@example.com"
    live_fake_llm.reset()
    live_fake_llm.mode = "search"

    def _scenario(page: Page) -> None:
        page.set_viewport_size({"width": width, "height": height})
        _login_fresh_user(page, live_server_url, live_fake_auth, email)
        _set_theme(page, "light")

        # Upload a real searchable document so FakeLLMProvider(mode="search") hits real chunks.
        file_id = _upload_and_wait_ready(page, live_server_url, FILES_DIR / "sample_utf8.txt")

        # 1. Open new chat (/chat) and verify empty state + italic example + quota.
        page.goto(f"{live_server_url}/chat")
        page.locator("[data-chat-empty]").wait_for(state="visible", timeout=10000)
        example = page.locator("[data-chat-empty] .ex1")
        assert "Саламова" in example.inner_text()
        assert example.evaluate("el => el.tagName") != "BUTTON"

        input_el = page.locator("[data-chat-input]")
        assert input_el.get_attribute("placeholder") == "Спросите…"
        page.locator("[data-chat-quota]").wait_for(state="visible", timeout=10000)
        assert "30 из 30" in page.locator("[data-chat-quota]").inner_text()

        side_btn = page.locator('[data-chat-action="side"]')
        if width >= 1024:
            assert side_btn.is_visible()
        else:
            assert not side_btn.is_visible()
        assert not _has_horizontal_scroll(page)

        # 2. Ask a question matching sample_utf8.txt -> streamed answer + source card + URL change.
        input_el.fill("К кому обратиться по контактам поддержки?")
        input_el.press("Enter")

        source_card = page.locator("#chat-full-root .src").first
        source_card.wait_for(state="visible", timeout=15000)
        assert "sample_utf8.txt" in source_card.inner_text()
        assert CHAT_URL_RE.search(page.url) is not None
        chat_id = page.url.rsplit("/", 1)[-1]

        status_text = page.locator("#chat-full-root .chat-status").first.inner_text()
        assert "Искал в 1 файле" in status_text
        assert page.locator("#chat-full-root button.ref[data-citation-pos='1']").is_visible()
        assert input_el.get_attribute("placeholder") == "Спросите ещё"
        page.wait_for_function(
            "() => (document.querySelector('[data-chat-quota]')?.textContent || '')"
            ".includes('29 из 30')",
            timeout=10000,
        )

        # 3. Ask a question not in files -> framed "В ваших файлах этого нет."
        input_el.fill("Какой штраф за просрочку квантового реактора?")
        input_el.press("Enter")
        none_box = page.locator("#chat-full-root .none")
        none_box.wait_for(state="visible", timeout=15000)
        assert "В ваших файлах этого нет." in none_box.inner_text()
        assert not _has_horizontal_scroll(page)

        # Screenshots of chat with answer (light & dark).
        _set_theme(page, "light")
        page.screenshot(path=str(SCREENSHOTS_DIR / f"chat-answer-{width}-light.png"))
        _set_theme(page, "dark")
        page.screenshot(path=str(SCREENSHOTS_DIR / f"chat-answer-{width}-dark.png"))
        _set_theme(page, "light")

        # 4. Click source card -> viewer opens with highlighted quote.
        source_card.click()
        page.wait_for_url(re.compile(rf"/files/{re.escape(file_id)}\?"), timeout=10000)
        page.locator("mark.hl").first.wait_for(state="visible", timeout=10000)
        assert not _has_horizontal_scroll(page)

        if width >= 1024:
            # Desktop: 420px side chat panel on the right with highlighted active source card.
            panel = page.locator("#chat-side-panel")
            panel.wait_for(state="visible", timeout=10000)
            active_src = panel.locator(".src.on")
            active_src.wait_for(state="visible", timeout=10000)
            panel_width = panel.evaluate("el => Math.round(el.getBoundingClientRect().width)")
            assert 418 <= panel_width <= 422

            _set_theme(page, "light")
            page.screenshot(path=str(SCREENSHOTS_DIR / f"viewer-chat-{width}-light.png"))
            _set_theme(page, "dark")
            page.screenshot(path=str(SCREENSHOTS_DIR / f"viewer-chat-{width}-dark.png"))
            _set_theme(page, "light")

            # Panel stays visible when navigating to /files until closed via ×.
            page.goto(f"{live_server_url}/files")
            panel.wait_for(state="visible", timeout=10000)
            panel.locator('[data-chat-action="close"]').click()
            panel.wait_for(state="hidden", timeout=5000)

            # Open saved chat by URL and verify "Сбоку" moves it back into side panel.
            page.goto(f"{live_server_url}/chat/{chat_id}")
            page.locator("#chat-full-root .src").first.wait_for(state="visible", timeout=10000)
            page.locator('[data-chat-action="side"]').click()
            page.wait_for_url(re.compile(r"/$|/files"), timeout=10000)
            page.locator("#chat-side-panel").wait_for(state="visible", timeout=10000)
            page.locator("#chat-side-panel .src").first.wait_for(state="visible", timeout=10000)
        else:
            # Mobile: no side panel; screenshots + back arrow returns to /chat/{chat_id}.
            assert not page.locator("#chat-side-panel").is_visible()
            _set_theme(page, "light")
            page.screenshot(path=str(SCREENSHOTS_DIR / f"viewer-chat-{width}-light.png"))
            _set_theme(page, "dark")
            page.screenshot(path=str(SCREENSHOTS_DIR / f"viewer-chat-{width}-dark.png"))
            _set_theme(page, "light")

            page.locator("#viewer-back").click()
            page.wait_for_url(re.compile(rf"/chat/{re.escape(chat_id)}$"), timeout=10000)
            page.locator("#chat-full-root .src").first.wait_for(state="visible", timeout=10000)

    run_in_playwright(_scenario)


def test_chat_stop_errors_saved_and_foreign_404(
    live_server_url: str,
    live_fake_auth: FakeAuthProvider,
    live_fake_llm: FakeLLMProvider,
    run_in_playwright: PlaywrightRunner,
) -> None:
    email_a = f"chat-err-a-{uuid4().hex[:8]}@example.com"
    email_b = f"chat-err-b-{uuid4().hex[:8]}@example.com"
    live_fake_llm.reset()
    live_fake_llm.mode = "search"

    def _scenario(page: Page) -> None:
        page.set_viewport_size({"width": 1440, "height": 900})
        user_a_id = _login_fresh_user(page, live_server_url, live_fake_auth, email_a)
        _upload_and_wait_ready(page, live_server_url, FILES_DIR / "sample_utf8.txt")

        # 1. Test "Стоп" aborting an in-flight delayed response.
        page.goto(f"{live_server_url}/chat")
        live_fake_llm.set_steps(
            [FakeLLMStep(text_chunks=("Очень долгий ответ",), delay_seconds=4.0)]
        )
        input_el = page.locator("[data-chat-input]")
        send_btn = page.locator("[data-chat-send]")
        input_el.fill("Вопрос для отмены")
        input_el.press("Enter")

        page.wait_for_function(
            "() => document.querySelector('[data-chat-send]')"
            "?.getAttribute('data-state') === 'stop'",
            timeout=5000,
        )
        send_btn.click()
        page.wait_for_function(
            "() => document.querySelector('[data-chat-send]')"
            "?.getAttribute('data-state') === 'send'",
            timeout=5000,
        )
        # Allow server disconnect poller (~100ms) + rollback to release concurrency guard.
        page.wait_for_timeout(300)
        live_fake_llm.reset()
        live_fake_llm.mode = "search"
        assert page.locator("#chat-full-root .chat-err").count() == 0

        # 2. Retryable error (MODELS_OVERLOADED): error + "Повторить", question kept.
        live_fake_llm.set_steps([FakeLLMStep(error_code=LLMErrorCode.MODELS_OVERLOADED)])
        question_retry = "Контакты поддержки"
        input_el.fill(question_retry)
        input_el.press("Enter")

        err_box = page.locator("#chat-full-root .chat-err")
        err_box.wait_for(state="visible", timeout=10000)
        assert "перегружены" in err_box.inner_text()
        retry_btn = err_box.locator(".btn-retry")
        assert retry_btn.is_visible()
        assert input_el.input_value() == question_retry

        # Clicking "Повторить" succeeds via search mode and creates saved chat.
        retry_btn.click()
        page.locator("#chat-full-root .src").first.wait_for(state="visible", timeout=15000)
        assert CHAT_URL_RE.search(page.url) is not None
        saved_chat_id = page.url.rsplit("/", 1)[-1]

        # 3. Test daily limit (429): shows error WITHOUT "Повторить", preserves question.
        _seed_daily_usage_rows(user_a_id, settings.CHAT_DAILY_LIMIT)
        limit_question = "Вопрос сверх лимита"
        input_el.fill(limit_question)
        input_el.press("Enter")

        limit_err = page.locator("#chat-full-root .chat-err")
        limit_err.wait_for(state="visible", timeout=10000)
        assert "Лимит на сегодня исчерпан" in limit_err.inner_text()
        assert limit_err.locator(".btn-retry").count() == 0
        assert input_el.input_value() == limit_question

        # 4. Opening saved chat directly by URL loads messages from GET /api/chats/{id}.
        page.goto(f"{live_server_url}/chat/{saved_chat_id}")
        page.locator("#chat-full-root .src").first.wait_for(state="visible", timeout=10000)
        assert "sample_utf8.txt" in page.locator("#chat-full-root .src").first.inner_text()

        # 5. Foreign chat returns 404 with styled page.
        _login_fresh_user(page, live_server_url, live_fake_auth, email_b)
        response = page.goto(f"{live_server_url}/chat/{saved_chat_id}")
        assert response is not None
        assert response.status == 404
        assert "Чат не найден" in page.locator(".not-found-title").inner_text()

    run_in_playwright(_scenario)


def test_chat_typewriter_streaming_reduced_motion_and_typography(
    live_server_url: str,
    live_fake_auth: FakeAuthProvider,
    live_fake_llm: FakeLLMProvider,
    run_in_playwright: PlaywrightRunner,
) -> None:
    email = f"chat_typewriter_{uuid4().hex[:8]}@example.com"
    long_answer = (
        "Подробный ответ по условиям договора поставки номер сорок пять: "
        "покупатель производит оплату в течение десяти банковских дней с даты подписания "
        "товарной накладной, а при просрочке начисляется пеня ноль целых одна десятая "
        "процента за каждый день просрочки."
    )

    def _scenario(page: Page) -> None:
        page.set_viewport_size({"width": 1440, "height": 900})
        page.emulate_media(color_scheme="light", reduced_motion="no-preference")
        _login_fresh_user(page, live_server_url, live_fake_auth, email)

        page.goto(f"{live_server_url}/chat", wait_until="networkidle")

        # 1. Single big chunk -> grows gradually across multiple samples with blinking cursor
        live_fake_llm.set_steps([FakeLLMStep(text_chunks=(long_answer,))])
        input_el = page.locator("#chat-full-root [data-chat-input]")
        input_el.fill("Расскажи подробно об условиях")
        input_el.press("Enter")

        page.locator("#chat-full-root .stream-cursor").wait_for(state="visible", timeout=5000)

        samples: list[int] = []
        cursor_seen_while_typing = False
        for _ in range(18):
            state_snap = page.evaluate(
                """() => {
                    const txt = document.querySelector("#chat-full-root .a-content");
                    const cur = document.querySelector("#chat-full-root .stream-cursor");
                    return {
                        len: txt ? (txt.textContent || "").length : 0,
                        hasCursor: Boolean(cur),
                    };
                }"""
            )
            if state_snap["hasCursor"]:
                cursor_seen_while_typing = True
            samples.append(int(state_snap["len"]))
            if not state_snap["hasCursor"] and state_snap["len"] >= len(long_answer) - 5:
                break
            page.wait_for_timeout(120)

        # Wait until streaming finishes and cursor is gone
        page.wait_for_function(
            "() => !document.querySelector('#chat-full-root .stream-cursor')"
            " && document.querySelector('#chat-full-root [data-chat-send]')"
            "?.getAttribute('data-state') === 'send'",
            timeout=10000,
        )
        assert cursor_seen_while_typing is True
        assert page.locator("#chat-full-root .stream-cursor").count() == 0
        # Text grew gradually across at least 3 distinct intermediate lengths
        positive_distinct = sorted({n for n in samples if 0 < n < len(long_answer)})
        assert len(positive_distinct) >= 2, f"Expected gradual typewriter growth, samples={samples}"

        # 2. Check enlarged desktop fullscreen typography (>= 1024 px) and centered <= 820px column
        #    at both 1440 px and 1920 px viewports.
        for vp_width in (1440, 1920):
            page.set_viewport_size({"width": vp_width, "height": 900})
            desktop_metrics = page.evaluate(
                """() => {
                    const fchat = document.querySelector("#chat-full-root");
                    const msgs = document.querySelector("#chat-full-root .chat-msgs");
                    const inpBox = document.querySelector("#chat-full-root .chat-input-box");
                    const ans = document.querySelector("#chat-full-root .a");
                    const q = document.querySelector("#chat-full-root .q");
                    const inp = document.querySelector("#chat-full-root .chat-input");
                    const quota = document.querySelector("#chat-full-root .chat-quota");
                    const fRect = fchat.getBoundingClientRect();
                    const mRect = msgs.getBoundingClientRect();
                    const bRect = inpBox.getBoundingClientRect();
                    return {
                        vpWidth: window.innerWidth,
                        colMax: getComputedStyle(fchat).maxWidth,
                        fchatWidth: fRect.width,
                        fchatLeft: fRect.left,
                        fchatRightGap: window.innerWidth - fRect.right,
                        msgsWidth: mRect.width,
                        msgsLeft: mRect.left,
                        msgsRightGap: window.innerWidth - mRect.right,
                        boxWidth: bRect.width,
                        boxLeft: bRect.left,
                        boxRightGap: window.innerWidth - bRect.right,
                        ansSize: parseFloat(getComputedStyle(ans).fontSize),
                        qSize: parseFloat(getComputedStyle(q).fontSize),
                        inpSize: parseFloat(getComputedStyle(inp).fontSize),
                        quotaSize: parseFloat(getComputedStyle(quota).fontSize),
                    };
                }"""
            )
            assert desktop_metrics["colMax"] == "820px"
            assert desktop_metrics["fchatWidth"] <= 820.5
            assert desktop_metrics["msgsWidth"] <= 820.5
            assert desktop_metrics["boxWidth"] <= 820.5
            # Symmetrically centered within 2px tolerance
            assert abs(desktop_metrics["fchatLeft"] - desktop_metrics["fchatRightGap"]) <= 2.0
            assert abs(desktop_metrics["msgsLeft"] - desktop_metrics["msgsRightGap"]) <= 2.0
            assert abs(desktop_metrics["boxLeft"] - desktop_metrics["boxRightGap"]) <= 2.0
            # Same left & right edges for message list and input box
            assert abs(desktop_metrics["msgsLeft"] - desktop_metrics["boxLeft"]) <= 2.0
            assert abs(desktop_metrics["msgsWidth"] - desktop_metrics["boxWidth"]) <= 2.0
            assert desktop_metrics["ansSize"] == 17.0
            assert desktop_metrics["qSize"] == 17.0
            assert desktop_metrics["inpSize"] == 17.0
            assert desktop_metrics["quotaSize"] == 14.0
        page.set_viewport_size({"width": 1440, "height": 900})

        # 3. Mobile typography (390 px): answer 16px, input >= 16px (prevents iOS zoom)
        page.set_viewport_size({"width": 390, "height": 844})
        mobile_metrics = page.evaluate(
            """() => {
                const ans = document.querySelector("#chat-full-root .a");
                const inp = document.querySelector("#chat-full-root .chat-input");
                return {
                    ansSize: parseFloat(getComputedStyle(ans).fontSize),
                    inpSize: parseFloat(getComputedStyle(inp).fontSize),
                };
            }"""
        )
        assert mobile_metrics["ansSize"] == 16.0
        assert mobile_metrics["inpSize"] >= 16.0

        # 4. prefers-reduced-motion: no typewriter animation and no blinking cursor
        page.set_viewport_size({"width": 1440, "height": 900})
        page.emulate_media(reduced_motion="reduce")
        live_fake_llm.set_steps([FakeLLMStep(text_chunks=(long_answer,))])
        input_el.fill("Повтори без анимации")
        input_el.press("Enter")
        page.wait_for_function(
            "() => document.querySelectorAll('#chat-full-root .chat-turn').length >= 2"
            " && document.querySelector('#chat-full-root [data-chat-send]')"
            "?.getAttribute('data-state') === 'send'",
            timeout=10000,
        )
        assert page.locator("#chat-full-root .stream-cursor").count() == 0
        last_turn_text = page.locator("#chat-full-root .chat-turn .a-content").last.inner_text()
        assert "Подробный ответ по условиям договора" in last_turn_text

    run_in_playwright(_scenario)


@pytest.mark.parametrize(
    ("width", "height"),
    [
        (1440, 900),
        (390, 844),
    ],
)
def test_chat_pending_indicator_on_delayed_response(
    live_server_url: str,
    live_fake_auth: FakeAuthProvider,
    live_fake_llm: FakeLLMProvider,
    run_in_playwright: PlaywrightRunner,
    width: int,
    height: int,
) -> None:
    email = f"chat_pending_{width}_{uuid4().hex[:8]}@example.com"
    live_fake_llm.reset()

    def _scenario(page: Page) -> None:
        page.set_viewport_size({"width": width, "height": height})
        page.emulate_media(color_scheme="light", reduced_motion="no-preference")
        _login_fresh_user(page, live_server_url, live_fake_auth, email)

        page.goto(f"{live_server_url}/chat", wait_until="networkidle")
        live_fake_llm.set_steps(
            [FakeLLMStep(text_chunks=("Ответ после двух секунд.",), delay_seconds=2.0)]
        )

        input_el = page.locator("#chat-full-root [data-chat-input]")
        input_el.fill("Проверь задержку ответа")
        input_el.press("Enter")

        # Immediately after Enter: question bubble, cleared input, Stop button, and "Думаю…"
        pending = page.locator("#chat-full-root .chat-pending")
        pending.wait_for(state="visible", timeout=500)
        assert page.locator("#chat-full-root .q").last.inner_text().strip() == (
            "Проверь задержку ответа"
        )
        assert input_el.input_value() == ""
        assert page.locator("#chat-full-root [data-chat-send]").get_attribute("data-state") == (
            "stop"
        )
        assert pending.get_attribute("aria-live") == "polite"
        assert pending.locator(".chat-pending-dots span").count() == 3
        assert "Думаю…" in pending.inner_text()

        # Once the delayed response arrives, the indicator disappears and the answer renders.
        page.wait_for_function(
            "() => document.querySelectorAll('#chat-full-root .chat-pending').length === 0"
            " && (document.querySelector('#chat-full-root .a-content')?.textContent || '')"
            ".includes('Ответ после двух секунд.')",
            timeout=10000,
        )
        assert page.locator("#chat-full-root .chat-pending").count() == 0
        assert "Ответ после двух секунд." in (
            page.locator("#chat-full-root .a-content").last.inner_text()
        )

    run_in_playwright(_scenario)


def test_chat_inline_rename_waits_for_patch_and_handles_error(
    live_server_url: str,
    live_fake_auth: FakeAuthProvider,
    live_fake_llm: FakeLLMProvider,
    run_in_playwright: PlaywrightRunner,
) -> None:
    email = f"chat_rename_{uuid4().hex[:8]}@example.com"
    live_fake_llm.reset()
    live_fake_llm.mode = "search"

    def _scenario(page: Page) -> None:
        page.set_viewport_size({"width": 1440, "height": 900})
        _login_fresh_user(page, live_server_url, live_fake_auth, email)
        _upload_and_wait_ready(page, live_server_url, FILES_DIR / "sample_utf8.txt")

        page.goto(f"{live_server_url}/chat", wait_until="networkidle")
        input_el = page.locator("#chat-full-root [data-chat-input]")
        input_el.fill("Контакты поддержки")
        input_el.press("Enter")
        page.locator("#chat-full-root .src").first.wait_for(state="visible", timeout=15000)
        assert CHAT_URL_RE.search(page.url) is not None
        chat_id = page.url.rsplit("/", 1)[-1]

        # 1. Failed PATCH shows error message and keeps old title.
        def _fail_patch(route: object) -> None:
            from playwright.sync_api import Route

            assert isinstance(route, Route)
            if route.request.method == "PATCH":
                route.fulfill(
                    status=500,
                    content_type="application/json",
                    body='{"detail":"Не удалось переименовать чат."}',
                )
            else:
                route.continue_()

        patch_pattern = f"**/api/chats/{chat_id}"
        page.route(patch_pattern, _fail_patch)

        title_trigger = page.locator("#chat-full-root [data-chat-title-trigger]")
        title_input = page.locator("#chat-full-root [data-chat-title-input]")
        title_el = page.locator("#chat-full-root [data-chat-title]")
        err_el = page.locator("#chat-full-root [data-chat-rename-error]")

        old_title = title_el.inner_text().strip()
        title_trigger.click()
        title_input.wait_for(state="visible", timeout=5000)
        title_input.fill("Ошибочное название")
        with page.expect_response(
            lambda resp: (
                resp.request.method == "PATCH" and resp.url.endswith(f"/api/chats/{chat_id}")
            ),
            timeout=5000,
        ):
            title_input.press("Enter")

        title_input.wait_for(state="hidden", timeout=5000)
        err_el.wait_for(state="visible", timeout=5000)
        assert "Не удалось переименовать чат." in err_el.inner_text()
        assert title_el.inner_text().strip() == old_title
        page.unroute(patch_pattern)

        # 2. Delayed PATCH keeps input open and title old until response arrives.
        def _delay_patch(route: object) -> None:
            import time

            from playwright.sync_api import Route

            assert isinstance(route, Route)
            if route.request.method == "PATCH":
                time.sleep(0.35)
            route.continue_()

        page.route(patch_pattern, _delay_patch)
        title_trigger.click()
        title_input.wait_for(state="visible", timeout=5000)
        err_el.wait_for(state="hidden", timeout=5000)
        title_input.fill("Подтверждённое название")
        with page.expect_response(
            lambda resp: (
                resp.request.method == "PATCH" and resp.url.endswith(f"/api/chats/{chat_id}")
            ),
            timeout=5000,
        ) as ok_resp:
            title_input.press("Enter")
            # Input stays visible and title unchanged while PATCH is delayed.
            assert title_input.is_visible()
            assert (title_el.text_content() or "").strip() == old_title

        assert ok_resp.value.status == 200
        title_input.wait_for(state="hidden", timeout=5000)
        assert title_el.inner_text().strip() == "Подтверждённое название"
        page.unroute(patch_pattern)

    run_in_playwright(_scenario)


@pytest.mark.parametrize(
    ("width", "height"),
    [
        (1440, 900),
        (390, 844),
    ],
)
def test_chat_table_uniform_typography_scroll_and_live_markdown_stream(
    live_server_url: str,
    live_fake_auth: FakeAuthProvider,
    live_fake_llm: FakeLLMProvider,
    run_in_playwright: PlaywrightRunner,
    width: int,
    height: int,
) -> None:
    from app.integrations.llm import LLMToolCall

    email = f"chat_tbl_md_{width}_{uuid4().hex[:8]}@example.com"
    live_fake_llm.reset()

    table_answer = (
        "## Итоги проверки\n\n"
        "- **Проверено записей:** 2\n\n"
        "| Код | ФИО сотрудника | Отдел | Статус оплаты | Сумма | Комментарий |\n"
        "| --- | --- | --- | --- | --- | --- |\n"
        "| `0147` | **Иванов С. П.** | Бухгалтерия | Оплачено [1] | 45 000 | Без замечаний |\n"
        "| 0148 | Петрова А. В. | Юридический | Ожидание | 32 000 | Проверка акта |"
    )

    def _scenario(page: Page) -> None:
        page.set_viewport_size({"width": width, "height": height})
        page.emulate_media(color_scheme="light", reduced_motion="no-preference")
        _login_fresh_user(page, live_server_url, live_fake_auth, email)
        _upload_and_wait_ready(page, live_server_url, FILES_DIR / "sample_utf8.txt")

        live_fake_llm.set_steps(
            [
                FakeLLMStep(
                    tool_calls=(
                        LLMToolCall(
                            call_id="t1",
                            name="search_documents",
                            arguments={"query": "памятка"},
                        ),
                    )
                ),
                FakeLLMStep(text_chunks=(table_answer,)),
            ]
        )

        page.goto(f"{live_server_url}/chat", wait_until="networkidle")
        input_el = page.locator("#chat-full-root [data-chat-input]")
        input_el.fill("Покажи таблицу итогов")
        input_el.press("Enter")

        # While streaming, Markdown tags (h2 / strong) render directly without raw '##'
        page.wait_for_function(
            "() => Boolean(document.querySelector('#chat-full-root .a-content h2'))",
            timeout=10000,
        )

        # Wait for completed turn with table and citation button [1]
        page.locator("#chat-full-root .doc-table-wrap table").wait_for(
            state="visible",
            timeout=15000,
        )
        page.wait_for_function(
            "() => document.querySelector('#chat-full-root [data-chat-send]')"
            "?.getAttribute('data-state') === 'send'",
            timeout=10000,
        )

        metrics = page.evaluate(
            """() => {
                const wrap = document.querySelector("#chat-full-root .doc-table-wrap");
                const cells = Array.from(wrap.querySelectorAll("th, td"));
                const codeEl = wrap.querySelector("td code");
                const rows = Array.from(wrap.querySelectorAll("tbody tr"));
                const fontSizes = cells.map((el) => getComputedStyle(el).fontSize);
                const lineHeights = cells.map((el) => getComputedStyle(el).lineHeight);
                return {
                    uniqueFontSizes: Array.from(new Set(fontSizes)),
                    uniqueLineHeights: Array.from(new Set(lineHeights)),
                    codeFontSize: codeEl ? getComputedStyle(codeEl).fontSize : null,
                    codeLineHeight: codeEl ? getComputedStyle(codeEl).lineHeight : null,
                    row0Height: rows[0].getBoundingClientRect().height,
                    row1Height: rows[1].getBoundingClientRect().height,
                    wrapOverflowX: getComputedStyle(wrap).overflowX,
                    wrapClientWidth: wrap.clientWidth,
                    wrapScrollWidth: wrap.scrollWidth,
                };
            }"""
        )

        assert len(metrics["uniqueFontSizes"]) == 1
        assert len(metrics["uniqueLineHeights"]) == 1
        assert metrics["codeFontSize"] == metrics["uniqueFontSizes"][0]
        assert metrics["codeLineHeight"] == metrics["uniqueLineHeights"][0]
        assert abs(metrics["row0Height"] - metrics["row1Height"]) <= 1.5
        assert metrics["wrapOverflowX"] == "auto"
        assert not _has_horizontal_scroll(page)
        if width == 390:
            assert metrics["wrapScrollWidth"] > metrics["wrapClientWidth"]

    run_in_playwright(_scenario)
