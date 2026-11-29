from pathlib import Path
from uuid import uuid4

import pytest
from playwright.sync_api import Page

from app.integrations.auth.fake import FakeAuthProvider
from tests.fixtures.db import PlaywrightRunner

FILES_DIR = Path(__file__).resolve().parents[1] / "fixtures" / "files"
SCREENSHOTS_DIR = Path(__file__).resolve().parents[2] / "test-results" / "screenshots"


def _login_fresh_user(
    page: Page,
    live_server_url: str,
    live_fake_auth: FakeAuthProvider,
    email: str,
) -> None:
    live_fake_auth.seed_confirmed_user(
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


def _has_horizontal_scroll(page: Page) -> bool:
    return bool(
        page.evaluate(
            "() => document.documentElement.scrollWidth > document.documentElement.clientWidth"
        )
    )


@pytest.mark.parametrize(
    ("width", "height"),
    [
        (1440, 900),
        (390, 844),
    ],
)
def test_files_page_full_workflow_desktop_and_mobile(
    run_in_playwright: PlaywrightRunner,
    live_server_url: str,
    live_fake_auth: FakeAuthProvider,
    tmp_path: Path,
    width: int,
    height: int,
) -> None:
    email = f"files_e2e_{width}_{uuid4().hex[:8]}@example.com"
    contract_file = tmp_path / "Договор поставки №45.txt"
    contract_file.write_text(
        "Договор поставки №45.\nПокупатель оплачивает товар в течение 10 банковских дней.\n",
        encoding="utf-8",
    )
    scan_file = FILES_DIR / "sample_scan.pdf"
    docx_file = FILES_DIR / "sample_doc.docx"
    oversized_file = tmp_path / "too_large.txt"
    oversized_file.write_bytes(b"a" * (9 * 1024 * 1024 + 1))

    def _scenario(page: Page) -> None:
        page.set_viewport_size({"width": width, "height": height})
        _login_fresh_user(page, live_server_url, live_fake_auth, email)

        page.goto(f"{live_server_url}/files")
        page.locator("#files-empty").wait_for(state="visible")
        assert "0 из 100 файлов" in page.locator("#files-counter").inner_text()
        assert not _has_horizontal_scroll(page)

        # 1. Upload valid file -> appears as "Обработка" -> transitions to "Готов" without reload
        page.locator("#files-upload-input").set_input_files(str(contract_file))
        row_contract = page.locator(".file-row[data-file-id]").filter(
            has_text="Договор поставки №45.txt"
        )
        row_contract.wait_for(state="visible")
        row_contract.locator(".st.wait", has_text="Обработка").wait_for(state="visible")
        # Immediately counter increments to 1
        assert "1 из 100 файлов" in page.locator("#files-counter").inner_text()
        # Wait for polling to transition status to "Готов" without page reload
        row_contract.locator(".st.ok", has_text="Готов").wait_for(state="visible", timeout=15000)

        # Ready file link points to /files/{id}
        ready_href = row_contract.locator("a.fn-link").get_attribute("href")
        assert ready_href is not None and ready_href.startswith("/files/")

        # 2. Upload scan PDF -> transitions to "Ошибка" with "В файле нет текста"
        page.locator("#files-upload-input").set_input_files(str(scan_file))
        row_scan = page.locator(".file-row").filter(has_text="sample_scan.pdf")
        row_scan.wait_for(state="visible")
        row_scan.locator(".st.err", has_text="Ошибка").wait_for(state="visible", timeout=15000)
        assert "В файле нет текста" in row_scan.inner_text()
        assert "2 из 100 файлов" in page.locator("#files-counter").inner_text()

        # Clicking error file does not navigate away
        row_scan.locator(".fn").click()
        assert page.url.endswith("/files")

        # 3. Oversized file (> 9 MB) -> clear rejection message, counter unchanged
        if width < 900:
            assert "9 МБ" in page.locator(".upl .hint").inner_text()
        page.locator("#files-upload-input").set_input_files(str(oversized_file))
        page.locator("#files-alert").wait_for(state="visible")
        assert "9 МБ" in page.locator("#files-alert-text").inner_text()
        assert "2 из 100 файлов" in page.locator("#files-counter").inner_text()

        # 4. Search by title with typo -> finds "Договор поставки №45.txt"
        page.fill("#files-search", "догавор")
        page.wait_for_timeout(500)
        assert row_contract.is_visible()
        assert not row_scan.is_visible()

        # Non-matching search -> "Ничего не найдено"
        page.fill("#files-search", "несуществующийфайлxyz")
        page.locator("#files-empty").wait_for(state="visible")
        assert "Ничего не найдено" in page.locator("#files-empty-title").inner_text()

        # Clear search
        page.click("#files-search-clear")
        row_scan.wait_for(state="visible")
        assert row_contract.is_visible()

        # Mobile-only sort toggle check at 390 px
        if width < 900:
            sort_btn = page.locator("#files-sort-toggle")
            assert sort_btn.is_visible()
            assert sort_btn.inner_text().strip() == "По дате"
            sort_btn.click()
            assert sort_btn.inner_text().strip() == "По названию"
            sort_btn.click()
            assert sort_btn.inner_text().strip() == "По дате"

        # 5. Create collection via "+" chip
        page.click("#add-collection-btn")
        inline_input = page.locator(".chip-inline-input")
        inline_input.wait_for(state="visible")
        inline_input.fill("Договоры")
        inline_input.press("Enter")
        contracts_chip = page.locator("#files-chips button", has_text="Договоры")
        contracts_chip.wait_for(state="visible")

        # 6. Move contract file to "Договоры" via row "⋯" menu
        row_contract.locator('[data-action="file-menu"]').click()
        page.locator('#files-action-menu [data-menu-action="move"]').wait_for(state="visible")
        page.locator('#files-action-menu [data-menu-action="move"]').click()
        page.locator("#files-move-dialog").wait_for(state="visible")
        page.locator("#move-dialog-list button", has_text="Договоры").click()
        page.locator("#files-move-dialog").wait_for(state="hidden")

        # Filter by "Договоры" chip -> shows only contract file
        contracts_chip.click()
        page.wait_for_timeout(200)
        assert row_contract.is_visible()
        assert not row_scan.is_visible()

        # 7. Rename active collection "Договоры" -> "Контракты" via active chip "⋯" menu
        page.locator('#files-chips [data-action="collection-menu"]').click()
        page.locator('#files-action-menu [data-menu-action="rename-collection"]').click()
        rename_input = page.locator(".chip-inline-input")
        rename_input.wait_for(state="visible")
        rename_input.fill("Контракты")
        rename_input.press("Enter")
        page.locator("#files-chips .chip-label-btn", has_text="Контракты").wait_for(state="visible")

        # 8. Replace contract file with sample_doc.docx
        row_contract.locator('[data-action="file-menu"]').click()
        with page.expect_file_chooser() as fc_info:
            page.locator('#files-action-menu [data-menu-action="replace"]').click()
        fc_info.value.set_files(str(docx_file))

        row_replaced = page.locator(".file-row").filter(has_text="sample_doc.docx")
        row_replaced.locator(".st.ok", has_text="Готов").wait_for(state="visible", timeout=15000)

        # 9. Delete collection "Контракты" via confirmation dialog -> file moves to "Личное"
        page.locator('#files-chips [data-action="collection-menu"]').click()
        page.locator('#files-action-menu [data-menu-action="delete-collection"]').click()
        page.locator("#files-confirm-dialog").wait_for(state="visible")
        assert "Личное" in page.locator("#confirm-dialog-body").inner_text()
        page.click("#confirm-dialog-submit")
        page.locator("#files-confirm-dialog").wait_for(state="hidden")

        # Collection chip gone, both files visible under "Все" (replaced file moved to "Личное")
        page.locator("#files-chips .chip-label-btn", has_text="Контракты").wait_for(
            state="hidden", timeout=10000
        )
        assert page.locator("#files-chips", has_text="Контракты").count() == 0
        row_replaced.wait_for(state="visible")
        row_scan.wait_for(state="visible")

        # 10. Delete scan file via confirmation dialog -> counter drops from 2 to 1
        row_scan.locator('[data-action="file-menu"]').click()
        page.locator('#files-action-menu [data-menu-action="delete"]').click()
        page.locator("#files-confirm-dialog").wait_for(state="visible")
        page.click("#confirm-dialog-submit")
        page.locator("#files-confirm-dialog").wait_for(state="hidden")
        row_scan.wait_for(state="hidden")
        assert "1 из 100 файлов" in page.locator("#files-counter").inner_text()

        # Verify keyboard Escape closes menu
        row_replaced.locator('[data-action="file-menu"]').click()
        page.locator("#files-action-menu").wait_for(state="visible")
        page.keyboard.press("Escape")
        page.locator("#files-action-menu").wait_for(state="hidden")

        # Clicking ready file navigates to /files/{id}
        row_replaced.locator("a.fn-link").click()
        page.wait_for_url(f"{live_server_url}/files/*")

        assert not _has_horizontal_scroll(page)

    run_in_playwright(_scenario)


def test_save_files_page_screenshots_in_both_themes_and_widths(
    run_in_playwright: PlaywrightRunner,
    live_server_url: str,
    live_fake_auth: FakeAuthProvider,
    tmp_path: Path,
) -> None:
    SCREENSHOTS_DIR.mkdir(parents=True, exist_ok=True)
    email = f"files_shots_{uuid4().hex[:8]}@example.com"

    sample_files = [
        ("Договор поставки №45.pdf", FILES_DIR / "sample_3pages_with_image.pdf"),
        ("Сотрудники.xlsx", FILES_DIR / "sample_workbook.xlsx"),
        ("Акт приёмки октябрь.docx", FILES_DIR / "sample_doc.docx"),
        ("Скан паспорта.pdf", FILES_DIR / "sample_scan.pdf"),
        ("Платежи 2026.csv", FILES_DIR / "sample_cp1251.csv"),
    ]
    staged_paths: list[Path] = []
    for target_name, source_path in sample_files:
        dest = tmp_path / target_name
        dest.write_bytes(source_path.read_bytes())
        staged_paths.append(dest)

    def _scenario(page: Page) -> None:
        page.set_viewport_size({"width": 1440, "height": 900})
        _login_fresh_user(page, live_server_url, live_fake_auth, email)
        page.goto(f"{live_server_url}/files")
        page.locator("#files-empty").wait_for(state="visible")

        # Create collections matching mockups
        for col_name in ("Договоры", "Сотрудники"):
            page.click("#add-collection-btn")
            inp = page.locator(".chip-inline-input")
            inp.wait_for(state="visible")
            inp.fill(col_name)
            inp.press("Enter")
            page.locator("#files-chips button", has_text=col_name).wait_for(state="visible")

        # Upload sample files into respective collections
        page.locator("#files-chips button", has_text="Договоры").click()
        page.locator("#files-upload-input").set_input_files(
            [str(staged_paths[0]), str(staged_paths[2])]
        )
        page.locator("#files-counter", has_text="2 из 100 файлов").wait_for(
            state="visible", timeout=15000
        )

        page.locator("#files-chips button", has_text="Сотрудники").click()
        page.locator("#files-upload-input").set_input_files(str(staged_paths[1]))
        page.locator("#files-counter", has_text="3 из 100 файлов").wait_for(
            state="visible", timeout=15000
        )

        page.locator("#files-chips button", has_text="Личное").click()
        page.locator("#files-upload-input").set_input_files(
            [str(staged_paths[3]), str(staged_paths[4])]
        )
        page.locator("#files-counter", has_text="5 из 100 файлов").wait_for(
            state="visible", timeout=15000
        )

        # Show all files and wait until none are processing
        page.locator("#files-chips button", has_text="Все").click()
        page.locator(".file-row").nth(4).wait_for(state="visible", timeout=15000)
        page.wait_for_function(
            "() => document.querySelectorAll('.file-row .st.wait').length === 0",
            timeout=20000,
        )

        viewports = [
            ("1440", 1440, 900),
            ("390", 390, 844),
        ]
        themes = ["light", "dark"]

        for width_label, width, height in viewports:
            page.set_viewport_size({"width": width, "height": height})
            for theme in themes:
                page.context.add_cookies(
                    [
                        {"name": "theme", "value": theme, "url": live_server_url},
                        {"name": "lang", "value": "ru", "url": live_server_url},
                    ]
                )
                page.goto(f"{live_server_url}/files")
                page.locator(".file-row").nth(4).wait_for(state="visible", timeout=15000)
                page.wait_for_load_state("networkidle")
                assert not _has_horizontal_scroll(page)
                shot_path = SCREENSHOTS_DIR / f"files-{width_label}-{theme}.png"
                page.screenshot(path=str(shot_path), full_page=False)
                assert shot_path.is_file()
                assert shot_path.stat().st_size > 0

    run_in_playwright(_scenario)
