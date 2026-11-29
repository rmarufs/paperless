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


def _upload_and_wait_ready(page: Page, live_server_url: str, file_path: Path) -> str:
    page.goto(f"{live_server_url}/files")
    page.locator("#files-upload-input").set_input_files(str(file_path))
    row = page.locator(".file-row[data-file-id]").filter(has_text=file_path.name)
    row.locator(".st.ok", has_text="Готов").wait_for(state="visible", timeout=20000)
    file_id = row.get_attribute("data-file-id")
    assert file_id is not None
    return file_id


def _get_chunk_ids_for_file(file_id: str) -> list[str]:
    """Read ordered chunk UUIDs for a file from the test DB on a clean worker thread."""
    import asyncio
    from concurrent.futures import ThreadPoolExecutor

    from sqlalchemy import text
    from sqlalchemy.ext.asyncio import create_async_engine

    from app.core.config import settings

    async def _fetch() -> list[str]:
        eng = create_async_engine(settings.TEST_MIGRATION_DATABASE_URL)
        try:
            async with eng.connect() as conn:
                res = await conn.execute(
                    text(
                        "SELECT id::text FROM app.chunks "
                        "WHERE file_id = CAST(:fid AS uuid) "
                        "ORDER BY position ASC"
                    ),
                    {"fid": file_id},
                )
                return [str(r[0]) for r in res.all()]
        finally:
            await eng.dispose()

    with ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(asyncio.run, _fetch()).result()


@pytest.mark.parametrize(
    ("width", "height"),
    [
        (1440, 900),
        (390, 844),
    ],
)
def test_viewer_workflow_open_highlights_toc_back_and_long_doc_loading(
    run_in_playwright: PlaywrightRunner,
    live_server_url: str,
    live_fake_auth: FakeAuthProvider,
    tmp_path: Path,
    width: int,
    height: int,
) -> None:
    email = f"viewer_e2e_{width}_{uuid4().hex[:8]}@example.com"

    # Build a multi-section document with >= 3 chunks for testing TOC & 2-fragment navigation
    sec1 = "# 1. Предмет договора\n\n" + ("Поставка оборудования по спецификации. " * 140)
    sec2 = "# 2. Сроки и приёмка\n\n" + ("Ответственный менеджер Иванов Сергей Петрович. " * 140)
    sec3 = "# 3. Оплата и реквизиты\n\n" + ("Оплата в течение десяти банковских дней. " * 140)
    multi_sec_file = tmp_path / "Договор поставки №45.txt"
    multi_sec_file.write_text(f"{sec1}\n\n{sec2}\n\n{sec3}\n", encoding="utf-8")

    # Build a >200,000-character multi-section document for testing lazy part loading
    long_blocks = [
        f"# Глава {i}\n\nУникальный текст главы {i}. " + ("Подробные сведения раздела. " * 360)
        for i in range(1, 25)
    ]
    long_file = tmp_path / "Большой справочник.txt"
    long_file.write_text("\n\n".join(long_blocks), encoding="utf-8")
    assert long_file.stat().st_size > 200_000

    def _scenario(page: Page) -> None:
        page.set_viewport_size({"width": width, "height": height})
        _login_fresh_user(page, live_server_url, live_fake_auth, email)

        # 1. Upload document and open it directly from /files
        doc_id = _upload_and_wait_ready(page, live_server_url, multi_sec_file)
        row = page.locator(f'.file-row[data-file-id="{doc_id}"]')
        row.locator("a.fn-link").click()
        page.wait_for_url(f"{live_server_url}/files/{doc_id}")

        assert page.locator(".vhd .t1").inner_text().strip() == multi_sec_file.name
        assert not _has_horizontal_scroll(page)

        # Verify PT Serif is applied to document text
        font_family = str(
            page.evaluate(
                '() => window.getComputedStyle(document.querySelector(".doc")).fontFamily'
            )
        )
        assert "PT Serif" in font_family

        # Without chunk param: no highlights
        assert page.locator("mark.hl").count() == 0

        # 2. Back arrow returns to /files
        page.click("#viewer-back")
        page.wait_for_url(f"{live_server_url}/files")

        # 3. Open with two chunk IDs -> immediately highlights and scrolls first chunk into view
        chunk_ids = _get_chunk_ids_for_file(doc_id)
        assert len(chunk_ids) >= 2
        c1, c2 = chunk_ids[0], chunk_ids[-1]
        page.goto(f"{live_server_url}/files/{doc_id}?chunk={c1}&chunk={c2}")
        first_mark = page.locator('mark.hl[data-hl-indices~="0"]').first
        first_mark.wait_for(state="visible")

        # First highlight should be visible in viewport
        page.wait_for_timeout(150)
        in_viewport = bool(
            first_mark.evaluate(
                """(el) => {
                    const r = el.getBoundingClientRect();
                    return r.bottom > 0 && r.top < window.innerHeight;
                }"""
            )
        )
        assert in_viewport

        # Check counter says 1 of 2, then switch to fragment 2
        if width >= 900:
            assert "1 из 2" in page.locator("#viewer-desktop-frag").inner_text()
            page.locator('.vhd-frags [data-action="next-fragment"]').click()
            assert "2 из 2" in page.locator("#viewer-desktop-frag").inner_text()
        else:
            assert "1 из 2" in page.locator("#viewer-mobile-frag").inner_text()
            page.locator('#viewer-docbar [data-action="next-fragment"]').first.click()
            assert "2 из 2" in page.locator("#viewer-mobile-frag").inner_text()

        # Fragment 2 mark becomes active and scrolled into view
        second_mark = page.locator('mark.hl[data-hl-indices~="1"].is-active').first
        second_mark.wait_for(state="visible")
        page.wait_for_function(
            """() => {
                const el = document.querySelector('mark.hl[data-hl-indices~="1"].is-active');
                if (!el) return false;
                const r = el.getBoundingClientRect();
                return r.bottom > 0 && r.top < window.innerHeight;
            }""",
            timeout=5000,
        )

        # 4. TOC navigation (left sidebar on desktop, bottom dialog on mobile)
        if width >= 900:
            toc_sec2 = page.locator("#viewer-toc-desktop .toc-item", has_text="2. Сроки")
            toc_sec2.click()
            assert "on" in (toc_sec2.get_attribute("class") or "")
        else:
            page.click("#viewer-toc-open")
            page.locator("#viewer-toc-dialog").wait_for(state="visible")
            toc_sec2 = page.locator("#viewer-toc-mobile .toc-item", has_text="2. Сроки")
            toc_sec2.click()
            page.locator("#viewer-toc-dialog").wait_for(state="hidden")

        page.wait_for_function(
            """() => {
                const el = document.getElementById("outline-1");
                if (!el) return false;
                const r = el.getBoundingClientRect();
                return r.bottom > 0 && r.top < window.innerHeight;
            }""",
            timeout=5000,
        )

        # 5. Long document (> 200,000 chars) loads additional part dynamically
        long_id = _upload_and_wait_ready(page, live_server_url, long_file)
        page.goto(f"{live_server_url}/files/{long_id}")
        assert page.locator('.doc-part-slot[data-loaded="false"]').count() >= 1

        # Jump via TOC to last chapter -> triggers /api/files/{id}/content?part=...
        if width >= 900:
            page.locator("#viewer-toc-desktop .toc-item", has_text="Глава 24").click()
        else:
            page.click("#viewer-toc-open")
            page.locator("#viewer-toc-dialog").wait_for(state="visible")
            page.locator("#viewer-toc-mobile .toc-item", has_text="Глава 24").click()
            page.locator("#viewer-toc-dialog").wait_for(state="hidden")

        page.locator("text=Уникальный текст главы 24.").wait_for(state="visible", timeout=15000)
        assert not _has_horizontal_scroll(page)

    run_in_playwright(_scenario)


def test_save_viewer_screenshots_for_pdf_highlighted_and_xlsx(
    run_in_playwright: PlaywrightRunner,
    live_server_url: str,
    live_fake_auth: FakeAuthProvider,
    tmp_path: Path,
) -> None:
    SCREENSHOTS_DIR.mkdir(parents=True, exist_ok=True)
    email = f"viewer_shots_{uuid4().hex[:8]}@example.com"

    pdf_copy = tmp_path / "Договор поставки №45.pdf"
    pdf_copy.write_bytes((FILES_DIR / "sample_3pages_with_image.pdf").read_bytes())
    xlsx_copy = tmp_path / "Сотрудники.xlsx"
    xlsx_copy.write_bytes((FILES_DIR / "sample_workbook.xlsx").read_bytes())

    def _scenario(page: Page) -> None:
        page.set_viewport_size({"width": 1440, "height": 900})
        _login_fresh_user(page, live_server_url, live_fake_auth, email)

        pdf_id = _upload_and_wait_ready(page, live_server_url, pdf_copy)
        xlsx_id = _upload_and_wait_ready(page, live_server_url, xlsx_copy)

        pdf_chunks = _get_chunk_ids_for_file(pdf_id)
        assert len(pdf_chunks) >= 1

        targets = [
            ("viewer-pdf", f"/files/{pdf_id}?chunk={pdf_chunks[0]}"),
            ("viewer-xlsx", f"/files/{xlsx_id}"),
        ]
        viewports = [
            ("1440", 1440, 900),
            ("390", 390, 844),
        ]
        themes = ["light", "dark"]

        for slug, path in targets:
            for width_label, width, height in viewports:
                page.set_viewport_size({"width": width, "height": height})
                for theme in themes:
                    page.context.add_cookies(
                        [
                            {"name": "theme", "value": theme, "url": live_server_url},
                            {"name": "lang", "value": "ru", "url": live_server_url},
                        ]
                    )
                    page.goto(f"{live_server_url}{path}")
                    page.locator("#viewer-doc").wait_for(state="visible")
                    page.wait_for_load_state("networkidle")
                    page.wait_for_timeout(150)
                    assert not _has_horizontal_scroll(page), (
                        f"Horizontal overflow on {slug} at {width}px"
                    )
                    shot_path = SCREENSHOTS_DIR / f"{slug}-{width_label}-{theme}.png"
                    page.screenshot(path=str(shot_path), full_page=False)
                    assert shot_path.is_file()
                    assert shot_path.stat().st_size > 0

    run_in_playwright(_scenario)
