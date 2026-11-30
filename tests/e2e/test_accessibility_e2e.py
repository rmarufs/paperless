from pathlib import Path
from typing import Any
from uuid import uuid4

from playwright.sync_api import Page

from app.integrations.auth.fake import FakeAuthProvider
from tests.fixtures.db import PlaywrightRunner

FILES_DIR = Path(__file__).resolve().parents[1] / "fixtures" / "files"

_A11Y_AUDIT_JS = """() => {
    const isVisible = (el) => {
        if (!el || el.hidden) return false;
        if (el.closest("[hidden], dialog:not([open]), [popover]:not(:popover-open)")) return false;
        const style = window.getComputedStyle(el);
        if (style.display === "none" || style.visibility === "hidden") return false;
        const rect = el.getBoundingClientRect();
        return rect.width > 0 && rect.height > 0;
    };

    const getAccessibleName = (el) => {
        const ariaLabel = (el.getAttribute("aria-label") || "").trim();
        if (ariaLabel) return ariaLabel;
        const labelledBy = (el.getAttribute("aria-labelledby") || "").trim();
        if (labelledBy) {
            const parts = labelledBy
                .split(/\\s+/)
                .map((id) => document.getElementById(id))
                .filter(Boolean)
                .map((node) => (node.textContent || "").trim())
                .filter(Boolean);
            if (parts.length) return parts.join(" ");
        }
        if (el.id) {
            const label = document.querySelector(`label[for="${CSS.escape(el.id)}"]`);
            if (label && (label.textContent || "").trim()) {
                return label.textContent.trim();
            }
        }
        const parentLabel = el.closest("label");
        if (parentLabel && (parentLabel.textContent || "").trim()) {
            return parentLabel.textContent.trim();
        }
        const text = (el.textContent || "").replace(/\\s+/g, " ").trim();
        if (text) return text;
        const title = (el.getAttribute("title") || "").trim();
        if (title) return title;
        return "";
    };

    const unlabeledFields = [];
    for (const field of document.querySelectorAll("input, textarea, select")) {
        if (field.type === "hidden" || field.classList.contains("sr-only")) continue;
        if (!isVisible(field)) continue;
        const hasLabel =
            Boolean((field.getAttribute("aria-label") || "").trim()) ||
            Boolean((field.getAttribute("aria-labelledby") || "").trim()) ||
            Boolean(field.id && document.querySelector(`label[for="${CSS.escape(field.id)}"]`)) ||
            Boolean(field.closest("label"));
        if (!hasLabel) {
            unlabeledFields.push(field.outerHTML.slice(0, 120));
        }
    }

    const unnamedActions = [];
    for (const el of document.querySelectorAll("button, a[href]")) {
        if (!isVisible(el)) continue;
        if (!getAccessibleName(el)) {
            unnamedActions.push(el.outerHTML.slice(0, 120));
        }
    }

    const h1Count = document.querySelectorAll("h1").length;
    const htmlLang = document.documentElement.getAttribute("lang") || "";

    return {
        h1Count,
        htmlLang,
        unlabeledFields,
        unnamedActions,
    };
}"""

_ACTIVE_FOCUS_VISIBLE_JS = """() => {
    const el = document.activeElement;
    if (!el || el === document.body || el === document.documentElement) {
        return { tag: "BODY", id: "", visible: false, innerOutlineOnWrapped: false };
    }
    const style = window.getComputedStyle(el);
    const hasOutline =
        style.outlineStyle !== "none" && parseFloat(style.outlineWidth || "0") > 0;
    const hasShadow = style.boxShadow && style.boxShadow !== "none";
    const wrapper = el.closest(".chat-input-box, .search, .ask-box, .chip-inline-form");
    if (wrapper) {
        const wStyle = window.getComputedStyle(wrapper);
        const wrapperHasRing =
            Boolean(wStyle.boxShadow && wStyle.boxShadow !== "none") ||
            (wStyle.outlineStyle !== "none" && parseFloat(wStyle.outlineWidth || "0") > 0);
        return {
            tag: el.tagName,
            id: el.id || el.className || "",
            visible: wrapperHasRing,
            innerOutlineOnWrapped: hasOutline,
            wrapperRadius: wStyle.borderRadius,
        };
    }
    return {
        tag: el.tagName,
        id: el.id || el.className || "",
        visible: Boolean(hasOutline || hasShadow),
        innerOutlineOnWrapped: false,
        wrapperRadius: style.borderRadius,
    };
}"""


def _login_user(
    page: Page,
    live_server_url: str,
    live_fake_auth: FakeAuthProvider,
    email: str,
) -> None:
    live_fake_auth.seed_confirmed_user(
        email=email,
        password="password123",
        first_name="Ольга",
        last_name="Иванова",
        profession="Аналитик",
    )
    page.goto(f"{live_server_url}/login", wait_until="networkidle")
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


def _seed_doc_and_chat(page: Page, live_server_url: str) -> tuple[str, str]:
    page.goto(f"{live_server_url}/files", wait_until="networkidle")
    page.locator("#files-upload-input").set_input_files(str(FILES_DIR / "sample_utf8.txt"))
    row = page.locator(".file-row[data-file-id]").filter(has_text="sample_utf8.txt")
    row.locator(".st.ok", has_text="Готов").wait_for(state="visible", timeout=20000)
    file_id = row.get_attribute("data-file-id")
    assert file_id is not None

    chat_id: str = page.evaluate(
        """async () => {
            const match = document.cookie.match(/(?:^|;\\s*)csrf_token=([^;]+)/);
            const csrf = match ? decodeURIComponent(match[1]) : "";
            const resp = await fetch("/api/chats/messages", {
                method: "POST",
                headers: {
                    "Content-Type": "application/json",
                    "X-CSRF-Token": csrf,
                },
                body: JSON.stringify({ text: "Контакты поддержки" }),
            });
            await resp.text();
            const listResp = await fetch("/api/chats");
            const data = await listResp.json();
            return data.items[0].id;
        }"""
    )
    return file_id, chat_id


def _assert_page_a11y(page: Page, path: str, expected_lang: str) -> None:
    report: dict[str, Any] = page.evaluate(_A11Y_AUDIT_JS)
    assert report["htmlLang"] == expected_lang, f"{path}: expected lang={expected_lang}"
    assert report["h1Count"] == 1, f"{path}: expected exactly 1 <h1>, got {report['h1Count']}"
    assert report["unlabeledFields"] == [], f"{path}: unlabeled fields: {report['unlabeledFields']}"
    assert report["unnamedActions"] == [], f"{path}: unnamed actions: {report['unnamedActions']}"


def test_accessibility_audit_dialogs_and_keyboard_navigation(
    run_in_playwright: PlaywrightRunner,
    live_server_url: str,
    live_fake_auth: FakeAuthProvider,
) -> None:
    email = f"a11y_{uuid4().hex[:8]}@example.com"

    def _scenario(page: Page) -> None:
        page.set_viewport_size({"width": 1440, "height": 900})

        # 1. Guest pages (RU and EN)
        for lang in ("ru", "en"):
            page.context.add_cookies([{"name": "lang", "value": lang, "url": live_server_url}])
            for path in ("/login", "/register", "/forgot-password", "/reset-password"):
                page.goto(f"{live_server_url}{path}", wait_until="networkidle")
                _assert_page_a11y(page, path, lang)

        # Reset back to RU and authenticate
        page.context.add_cookies([{"name": "lang", "value": "ru", "url": live_server_url}])
        _login_user(page, live_server_url, live_fake_auth, email)
        file_id, chat_id = _seed_doc_and_chat(page, live_server_url)

        # 2. Authenticated pages (desktop 1440 and mobile 390)
        authed_paths = ["/", "/files", f"/files/{file_id}", "/chat", f"/chat/{chat_id}"]
        for width, height in ((1440, 900), (390, 844)):
            page.set_viewport_size({"width": width, "height": height})
            for path in authed_paths:
                page.goto(f"{live_server_url}{path}", wait_until="networkidle")
                _assert_page_a11y(page, f"{path}@{width}", "ru")

        # 3. Dialog Esc + focus restoration
        page.set_viewport_size({"width": 1440, "height": 900})
        page.goto(f"{live_server_url}/", wait_until="networkidle")
        page.locator("#home-chats-list .ch-row").first.wait_for(state="visible", timeout=10000)

        # 3a. Logout dialog
        page.locator("#logout-btn").click()
        page.locator("#logout-confirm-dialog").wait_for(state="visible", timeout=5000)
        page.keyboard.press("Escape")
        page.locator("#logout-confirm-dialog").wait_for(state="hidden", timeout=5000)
        assert page.evaluate("() => document.activeElement?.id") == "logout-btn"

        # 3b. Home rename & delete chat dialogs
        chat_menu_btn = page.locator("#home-chats-list .ch-row .chat-menu-btn").first
        chat_menu_btn.click()
        page.locator("#home-chat-menu .action-menu-item").nth(0).click()
        page.locator("#home-rename-dialog").wait_for(state="visible", timeout=5000)
        page.keyboard.press("Escape")
        page.locator("#home-rename-dialog").wait_for(state="hidden", timeout=5000)
        assert page.evaluate(
            "() => document.activeElement?.classList.contains('chat-menu-btn') === true"
        )

        chat_menu_btn.click()
        page.locator("#home-chat-menu .action-menu-item").nth(1).click()
        page.locator("#home-delete-dialog").wait_for(state="visible", timeout=5000)
        page.keyboard.press("Escape")
        page.locator("#home-delete-dialog").wait_for(state="hidden", timeout=5000)
        assert page.evaluate(
            "() => document.activeElement?.classList.contains('chat-menu-btn') === true"
        )

        # 3c. Files move & confirm delete dialogs
        page.goto(f"{live_server_url}/files", wait_until="networkidle")
        file_menu_btn = page.locator('.file-row [data-action="file-menu"]').first
        file_menu_btn.click()
        page.locator('#files-action-menu [data-menu-action="move"]').click()
        page.locator("#files-move-dialog").wait_for(state="visible", timeout=5000)
        page.keyboard.press("Escape")
        page.locator("#files-move-dialog").wait_for(state="hidden", timeout=5000)
        assert page.evaluate("() => document.activeElement?.getAttribute('data-action')") == (
            "file-menu"
        )

        file_menu_btn.click()
        page.locator('#files-action-menu [data-menu-action="delete"]').click()
        page.locator("#files-confirm-dialog").wait_for(state="visible", timeout=5000)
        page.keyboard.press("Escape")
        page.locator("#files-confirm-dialog").wait_for(state="hidden", timeout=5000)
        assert page.evaluate("() => document.activeElement?.getAttribute('data-action')") == (
            "file-menu"
        )

        # 3d. Viewer mobile TOC dialog (390 px)
        page.set_viewport_size({"width": 390, "height": 844})
        page.goto(f"{live_server_url}/files/{file_id}", wait_until="networkidle")
        page.locator("#viewer-toc-open").click()
        page.locator("#viewer-toc-dialog").wait_for(state="visible", timeout=5000)
        page.keyboard.press("Escape")
        page.locator("#viewer-toc-dialog").wait_for(state="hidden", timeout=5000)
        assert page.evaluate("() => document.activeElement?.id") == "viewer-toc-open"

        # 4. Keyboard Tab traversal with visible focus on Home, Files, and Chat
        #    Check light & dark themes on 1440 and 390 px, with no inner outline on wrapped fields
        for theme in ("light", "dark"):
            page.context.add_cookies([{"name": "theme", "value": theme, "url": live_server_url}])
            for width, height in ((1440, 900), (390, 844)):
                page.set_viewport_size({"width": width, "height": height})
                checks = (
                    (
                        "/",
                        {"lang-toggle", "theme-toggle", "logout-btn", "home-chat-fab"},
                    ),
                    ("/files", {"files-search", "files-upload-btn"}),
                    ("/chat", {"chat-back"}),
                )
                for path, expected_targets in checks:
                    page.goto(f"{live_server_url}{path}", wait_until="networkidle")
                    visited_ids: set[str] = set()
                    visited_tags: set[str] = set()
                    for _ in range(35):
                        page.keyboard.press("Tab")
                        info: dict[str, Any] = page.evaluate(_ACTIVE_FOCUS_VISIBLE_JS)
                        if info["tag"] == "BODY":
                            continue
                        assert info["visible"], (
                            f"{path} ({theme} {width}px): focused {info['tag']}#{info['id']} "
                            "has no visible focus ring"
                        )
                        assert not info["innerOutlineOnWrapped"], (
                            f"{path} ({theme} {width}px): wrapped field {info['tag']}#{info['id']} "
                            "must not draw inner outline"
                        )
                        visited_ids.add(info["id"])
                        visited_tags.add(info["tag"])

                    if width >= 900:
                        for target_id in expected_targets:
                            assert target_id in visited_ids, (
                                f"{path} ({theme}): Tab did not reach #{target_id}; "
                                f"visited={visited_ids}"
                            )
                    if path == "/chat":
                        assert "TEXTAREA" in visited_tags

        page.context.add_cookies([{"name": "theme", "value": "system", "url": live_server_url}])

    run_in_playwright(_scenario)
