from playwright.sync_api import ConsoleMessage, Page

from tests.fixtures.db import PlaywrightRunner


def _login_e2e_user(page: Page, live_server_url: str) -> None:
    page.goto(f"{live_server_url}/login")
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


def _seed_file_and_chat(page: Page) -> tuple[str, str]:
    file_id: str = page.evaluate(
        """async () => {
            const match = document.cookie.match(/(?:^|;\\s*)csrf_token=([^;]+)/);
            const csrf = match ? decodeURIComponent(match[1]) : "";
            const form = new FormData();
            form.append(
                "file",
                new Blob(["# Раздел 1\\n\\nПроверка CSP в документе."], { type: "text/plain" }),
                "csp_check.txt"
            );
            const up = await fetch("/api/files", {
                method: "POST",
                headers: { "X-CSRF-Token": csrf },
                body: form,
            });
            if (up.status !== 202) throw new Error("Upload failed: " + up.status);
            const created = await up.json();
            for (let i = 0; i < 60; i += 1) {
                const st = await fetch("/api/files/" + created.id);
                const info = await st.json();
                if (info.status === "ready") return created.id;
                await new Promise((r) => setTimeout(r, 150));
            }
            throw new Error("File did not become ready");
        }"""
    )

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
                body: JSON.stringify({ text: "Проверка CSP" }),
            });
            await resp.text();
            const listResp = await fetch("/api/chats");
            const data = await listResp.json();
            return data.items[0].id;
        }"""
    )
    return file_id, chat_id


def test_all_pages_have_no_csp_or_console_errors_desktop_and_mobile(
    run_in_playwright: PlaywrightRunner,
    live_server_url: str,
) -> None:
    def _scenario(page: Page) -> None:
        console_errors: list[str] = []
        csp_errors: list[str] = []
        page_errors: list[str] = []

        def _on_console(msg: ConsoleMessage) -> None:
            text = msg.text
            if "Content Security Policy" in text or "CSP" in text:
                csp_errors.append(f"[{msg.type}] {text}")
            elif msg.type == "error":
                console_errors.append(f"[{msg.type}] {text}")

        def _on_page_error(exc: Exception) -> None:
            page_errors.append(str(exc))

        page.on("console", _on_console)
        page.on("pageerror", _on_page_error)

        viewports = [
            {"width": 1440, "height": 900},
            {"width": 390, "height": 844},
        ]

        # 1. Guest pages across light & dark themes and both viewports
        guest_paths = [
            "/login",
            "/register",
            "/forgot-password",
            "/reset-password",
        ]
        for theme in ("light", "dark"):
            page.context.add_cookies([{"name": "theme", "value": theme, "url": live_server_url}])
            for vp in viewports:
                page.set_viewport_size(vp)
                for path in guest_paths:
                    resp = page.goto(f"{live_server_url}{path}", wait_until="networkidle")
                    assert resp is not None and resp.status == 200

        # 2. Authenticated pages (home, files, viewer, chat, saved chat, _ui)
        # Reset theme cookie to "system" before login so first-login profile init keeps defaults
        page.context.add_cookies([{"name": "theme", "value": "system", "url": live_server_url}])
        _login_e2e_user(page, live_server_url)
        file_id, chat_id = _seed_file_and_chat(page)

        authed_paths = [
            "/",
            "/files",
            f"/files/{file_id}",
            "/chat",
            f"/chat/{chat_id}",
            "/_ui",
        ]
        for theme in ("light", "dark"):
            page.context.add_cookies([{"name": "theme", "value": theme, "url": live_server_url}])
            for vp in viewports:
                page.set_viewport_size(vp)
                for path in authed_paths:
                    resp = page.goto(f"{live_server_url}{path}", wait_until="networkidle")
                    assert resp is not None and resp.status == 200

        # Open action menu on /files to ensure dynamic popover triggers no CSP error
        page.set_viewport_size({"width": 1440, "height": 900})
        page.goto(f"{live_server_url}/files", wait_until="networkidle")
        action_btn = page.locator(".file-row .file-more").first
        if action_btn.count() > 0:
            action_btn.click()

        assert console_errors == [], f"Console errors detected: {console_errors}"
        assert csp_errors == [], f"CSP errors detected: {csp_errors}"
        assert page_errors == [], f"Page errors detected: {page_errors}"

        # 3. 404 pages also render cleanly with no CSP or page errors
        for nf_path in ("/nonexistent-page-for-404", "/files/00000000-0000-0000-0000-000000000000"):
            resp = page.goto(f"{live_server_url}{nf_path}", wait_until="networkidle")
            assert resp is not None and resp.status == 404
        assert csp_errors == [], f"CSP errors detected on 404 pages: {csp_errors}"
        assert page_errors == [], f"Page errors detected on 404 pages: {page_errors}"

    run_in_playwright(_scenario)


def test_login_and_register_pages_display_rate_limit_message_under_form(
    run_in_playwright: PlaywrightRunner,
    live_server_url: str,
) -> None:
    def _scenario(page: Page) -> None:
        page.set_viewport_size({"width": 1440, "height": 900})
        page.goto(f"{live_server_url}/login", wait_until="networkidle")

        for _ in range(6):
            page.fill("#login-email", "rate-limit-ui@example.com")
            page.fill("#login-password", "wrongpassword123")
            with page.expect_response(lambda r: r.url.endswith("/auth/login")):
                page.click('#login-form button[type="submit"]')

        login_error = page.locator("#login-form #auth-error")
        login_error.wait_for(state="visible", timeout=5000)
        assert "Слишком много" in login_error.inner_text()

        # Registration page: 4th attempt shows 429 message under the form
        page.goto(f"{live_server_url}/register", wait_until="networkidle")
        for idx in range(4):
            page.goto(f"{live_server_url}/register", wait_until="networkidle")
            page.fill("#register-first-name", "Тест")
            page.fill("#register-last-name", "Юзер")
            page.fill("#register-profession", "Инженер")
            page.fill("#register-email", f"rate-reg-{idx}@example.com")
            page.fill("#register-password", "password123")
            with page.expect_response(lambda r: r.url.endswith("/auth/register")):
                page.click('#register-form button[type="submit"]')

        reg_error = page.locator("#register-form #auth-error")
        reg_error.wait_for(state="visible", timeout=5000)
        assert "Слишком много" in reg_error.inner_text()

    run_in_playwright(_scenario)
