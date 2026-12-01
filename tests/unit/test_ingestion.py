from __future__ import annotations

import io
import logging
import shutil
import subprocess
import zipfile
from datetime import date
from pathlib import Path
from typing import Any

import openpyxl
import pytest
import xlrd

from app.services.ingestion import (
    IMAGE_MARKER,
    MAX_FILE_SIZE_BYTES,
    MAX_MARKDOWN_CHARS,
    MAX_ZIP_UNCOMPRESSED_BYTES,
    IngestionError,
    IngestionErrorCode,
    ParsedDocument,
    get_ingestion_error_message,
    make_chunks,
    parse,
)
from tests.fixtures.make_files import build_minimal_pdf

FILES_DIR = Path(__file__).resolve().parents[1] / "fixtures" / "files"


def _read_fixture(name: str) -> bytes:
    return (FILES_DIR / name).read_bytes()


def _make_xlsx_bytes(setup_fn: Any) -> bytes:
    wb = openpyxl.Workbook()
    setup_fn(wb)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _count_prose_words(text: str) -> int:
    cleaned = text.replace("<!-- page:1 -->", "").replace("<!-- page:2 -->", "")
    cleaned = cleaned.replace("<!-- page:3 -->", "")
    return len(cleaned.split())


def _assert_table_chunk_offsets(
    doc: ParsedDocument, chunk_idx: int, content: str, loc: dict[str, Any]
) -> None:
    snippet = doc.markdown[loc["char_start"] : loc["char_end"]]
    assert snippet
    if chunk_idx == 0:
        assert "| --- |" in snippet
    else:
        assert snippet.startswith("| ")
    # Chunk content uses repeated column header + self-contained row records
    assert "Столбцы:" in content
    record_lines = [line for line in content.splitlines() if line.startswith("Строка ")]
    md_data_rows = [
        line for line in snippet.splitlines() if line.startswith("| ") and "| --- |" not in line
    ]
    if chunk_idx == 0 and md_data_rows:
        md_data_rows = md_data_rows[1:]  # exclude Markdown header line
    assert len(record_lines) == len(md_data_rows)


# --- 5.1 Errors and i18n ---


def test_all_ingestion_error_codes_have_ru_and_en_messages() -> None:
    expected_codes = {
        "unsupported_format",
        "file_too_large",
        "too_much_text",
        "no_text",
        "corrupted",
        "parse_timeout",
    }
    assert {code.value for code in IngestionErrorCode} == expected_codes

    for code in IngestionErrorCode:
        err = IngestionError(code)
        msg_ru = err.user_message("ru")
        msg_en = err.user_message("en")
        assert msg_ru != err.i18n_key and msg_ru.strip() != ""
        assert msg_en != err.i18n_key and msg_en.strip() != ""
        assert msg_ru != msg_en
        assert get_ingestion_error_message(code, "ru") == msg_ru
        assert get_ingestion_error_message(code, "en") == msg_en


# --- 5.2 Pre-parse validation ---


def test_file_too_large_rejected() -> None:
    oversized = b"a" * (MAX_FILE_SIZE_BYTES + 1)
    with pytest.raises(IngestionError) as exc_info:
        parse(oversized, "big.txt")
    assert exc_info.value.code is IngestionErrorCode.FILE_TOO_LARGE


@pytest.mark.parametrize("filename", ["photo.png", "archive.zip", "notes", "script.py"])
def test_unsupported_extension_rejected(filename: str) -> None:
    with pytest.raises(IngestionError) as exc_info:
        parse(b"Some plain content for testing validation.", filename)
    assert exc_info.value.code is IngestionErrorCode.UNSUPPORTED_FORMAT


def test_wrong_extension_signature_mismatch_rejected() -> None:
    # Fixture is a valid PDF saved with a .docx extension.
    with pytest.raises(IngestionError) as exc_info:
        parse(_read_fixture("sample_wrong_ext.docx"), "sample_wrong_ext.docx")
    assert exc_info.value.code in {
        IngestionErrorCode.UNSUPPORTED_FORMAT,
        IngestionErrorCode.CORRUPTED,
    }

    # XLSX renamed to DOCX should fail with unsupported_format.
    with pytest.raises(IngestionError) as exc_info_xlsx:
        parse(_read_fixture("sample_workbook.xlsx"), "disguised.docx")
    assert exc_info_xlsx.value.code is IngestionErrorCode.UNSUPPORTED_FORMAT

    # PDF renamed to TXT should fail with unsupported_format.
    with pytest.raises(IngestionError) as exc_info_pdf:
        parse(_read_fixture("sample_3pages_with_image.pdf"), "disguised.txt")
    assert exc_info_pdf.value.code is IngestionErrorCode.UNSUPPORTED_FORMAT

    # Invalid OLE signature for .doc / .xls fails cleanly.
    with pytest.raises(IngestionError) as exc_info_doc:
        parse(b"Not an OLE compound file at all", "broken.doc")
    assert exc_info_doc.value.code is IngestionErrorCode.CORRUPTED

    with pytest.raises(IngestionError) as exc_info_xls:
        parse(b"Not an OLE compound file at all", "broken.xls")
    assert exc_info_xls.value.code is IngestionErrorCode.CORRUPTED


def test_corrupted_pdf_and_broken_zip_rejected() -> None:
    with pytest.raises(IngestionError) as exc_info:
        parse(_read_fixture("sample_corrupted.pdf"), "sample_corrupted.pdf")
    assert exc_info.value.code is IngestionErrorCode.CORRUPTED

    # ZIP without word/document.xml
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("readme.txt", "hello")
    with pytest.raises(IngestionError) as exc_info_zip:
        parse(buf.getvalue(), "missing_parts.docx")
    assert exc_info_zip.value.code is IngestionErrorCode.CORRUPTED


@pytest.mark.parametrize(
    ("filename", "required_part"),
    [
        ("bomb.docx", "word/document.xml"),
        ("bomb.xlsx", "xl/workbook.xml"),
    ],
)
def test_zip_bomb_rejected(filename: str, required_part: str) -> None:
    # 102 MB of zeros compresses to ~100 KB (well under 9 MB file limit)
    # but exceeds the 100 MB uncompressed ZIP-bomb guard.
    chunk_1mb = b"\x00" * (1024 * 1024)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(required_part, "<root/>")
        with zf.open("payload.bin", "w") as out:
            for _ in range((MAX_ZIP_UNCOMPRESSED_BYTES // (1024 * 1024)) + 2):
                out.write(chunk_1mb)

    bomb_bytes = buf.getvalue()
    assert len(bomb_bytes) < MAX_FILE_SIZE_BYTES

    with pytest.raises(IngestionError) as exc_info:
        parse(bomb_bytes, filename)
    assert exc_info.value.code is IngestionErrorCode.CORRUPTED


# --- 5.3 Format parsing ---


def test_parse_pdf_3pages_with_image() -> None:
    doc = parse(_read_fixture("sample_3pages_with_image.pdf"), "sample_3pages_with_image.pdf")

    assert doc.format == "pdf"
    assert doc.page_count == 3
    assert "<!-- page:1 -->" in doc.markdown
    assert "<!-- page:2 -->" in doc.markdown
    assert "<!-- page:3 -->" in doc.markdown
    assert "Договор поставки №45" in doc.markdown
    assert "Supply Agreement No. 45" in doc.markdown
    assert IMAGE_MARKER in doc.markdown

    # Image marker should be at the end of page 2 (before page 3 marker).
    page2_pos = doc.markdown.index("<!-- page:2 -->")
    page3_pos = doc.markdown.index("<!-- page:3 -->")
    img_pos = doc.markdown.index(IMAGE_MARKER)
    assert page2_pos < img_pos < page3_pos

    # Outline falls back to pages when no Markdown headings exist.
    assert [item["title"] for item in doc.outline] == ["Страница 1", "Страница 2", "Страница 3"]
    for idx, item in enumerate(doc.outline, start=1):
        assert item["level"] == 1
        assert doc.markdown[item["char_start"] :].startswith(f"<!-- page:{idx} -->")


def test_parse_pdf_scan_rejected_with_no_text() -> None:
    with pytest.raises(IngestionError) as exc_info:
        parse(_read_fixture("sample_scan.pdf"), "sample_scan.pdf")
    assert exc_info.value.code is IngestionErrorCode.NO_TEXT


def test_parse_sparse_pdf_rejected_with_no_text() -> None:
    # 3 pages with 2 chars each (avg = 2 < 20 and total = 6 < 100) -> scan/no_text.
    sparse_pdf = build_minimal_pdf([(["1a"], True), (["2b"], True), (["3c"], True)])
    with pytest.raises(IngestionError) as exc_info:
        parse(sparse_pdf, "sparse.pdf")
    assert exc_info.value.code is IngestionErrorCode.NO_TEXT


def test_parse_docx_headings_lists_table_image_in_order() -> None:
    doc = parse(_read_fixture("sample_doc.docx"), "sample_doc.docx")

    assert doc.format == "docx"
    assert doc.page_count == 1
    md = doc.markdown

    assert "# Регламент работы с документами" in md
    assert "## Требования к загрузке" in md
    assert "### Сводная таблица лимитов" in md
    assert "- Максимальный размер файла — 5 МБ." in md
    assert "1. Первый шаг проверки — сигнатура." in md
    assert "2. Второй шаг проверки — объём текста." in md
    assert "| Параметр | Значение | Примечание |" in md
    assert r"Лимит \| на аккаунт" in md
    assert "Первая строка Вторая строка" in md
    assert IMAGE_MARKER in md

    # Original order preserved: H1 -> H2 -> list -> H3 -> table -> image.
    assert (
        md.index("# Регламент")
        < md.index("## Требования")
        < md.index("- Максимальный")
        < md.index("### Сводная")
        < md.index("| Параметр |")
        < md.index(IMAGE_MARKER)
    )

    assert [(item["level"], item["title"]) for item in doc.outline] == [
        (1, "Регламент работы с документами"),
        (2, "Требования к загрузке"),
        (3, "Сводная таблица лимитов"),
    ]
    for item in doc.outline:
        assert doc.markdown[item["char_start"] :].startswith("#" * item["level"] + " ")


def test_parse_xlsx_sheets_dates_numbers_escaping_and_empty_sheet_skipped() -> None:
    doc = parse(_read_fixture("sample_workbook.xlsx"), "sample_workbook.xlsx")

    assert doc.format == "xlsx"
    assert doc.page_count == 1  # Empty sheet "Пустой" is skipped
    assert "## Лист: Продажи" in doc.markdown
    assert "Пустой" not in doc.markdown
    assert "| Дата | Товар | Регион | Сумма | Комментарий |" in doc.markdown
    assert "02.02.2026 14:30" in doc.markdown
    assert "03.03.2026" in doc.markdown
    assert "| 200 |" in doc.markdown  # Integer-valued float formatted cleanly without .0
    assert "| 123.45 |" in doc.markdown
    assert r"Оплата \| срочно проверить" in doc.markdown
    assert len(doc.outline) == 1
    assert doc.outline[0]["level"] == 2
    assert doc.outline[0]["title"] == "Лист: Продажи"
    assert doc.outline[0]["char_start"] == 0


def test_parse_csv_cp1251_semicolon_and_escaping() -> None:
    doc = parse(_read_fixture("sample_cp1251.csv"), "sample_cp1251.csv")

    assert doc.format == "csv"
    assert doc.page_count == 1
    assert "| Код | Наименование | Отдел | Заметка |" in doc.markdown
    assert "Бухгалтерия" in doc.markdown
    assert "Report 1" in doc.markdown
    assert r"Важно \| проверить строку" in doc.markdown


def test_parse_csv_comma_and_tab_delimiters() -> None:
    comma_csv = b"Name,Role,Department\nAlice,Engineer,Platform\nBob,Analyst,Finance\n"
    doc_comma = parse(comma_csv, "team.csv")
    assert "| Name | Role | Department |" in doc_comma.markdown
    assert "| Alice | Engineer | Platform |" in doc_comma.markdown

    tab_csv = "Имя\tГород\tСтатус\nИван\tМосква\tАктивен\nАнна\tКазань\tАктивен\n".encode()
    doc_tab = parse(tab_csv, "team.csv")
    assert "| Имя | Город | Статус |" in doc_tab.markdown
    assert "| Иван | Москва | Активен |" in doc_tab.markdown


def test_parse_txt_utf8_and_cp1251() -> None:
    doc_utf8 = parse(_read_fixture("sample_utf8.txt"), "sample_utf8.txt")
    assert doc_utf8.format == "txt"
    assert doc_utf8.page_count == 1
    assert "# Внутренняя памятка" in doc_utf8.markdown
    assert "bilingual search" in doc_utf8.markdown
    assert [item["title"] for item in doc_utf8.outline] == [
        "Внутренняя памятка",
        "Контакты поддержки",
    ]

    doc_cp1251 = parse(_read_fixture("sample_cp1251.txt"), "sample_cp1251.txt")
    assert doc_cp1251.format == "txt"
    assert "Архивная записка в кодировке Windows-1251." in doc_cp1251.markdown
    assert "автоматическое определение кодировки" in doc_cp1251.markdown
    assert "\n\n" in doc_cp1251.markdown


def test_too_much_text_rejected() -> None:
    # 2,000,100 ASCII bytes is < 9 MB file limit, but exceeds 2,000,000 chars Markdown limit.
    huge_txt = ("word " * ((MAX_MARKDOWN_CHARS // 5) + 50)).encode("utf-8")
    assert len(huge_txt) < MAX_FILE_SIZE_BYTES

    with pytest.raises(IngestionError) as exc_info:
        parse(huge_txt, "huge.txt")
    assert exc_info.value.code is IngestionErrorCode.TOO_MUCH_TEXT


# --- DOC & XLS tests (fixture skipif + mocked parser tests) ---


@pytest.mark.skipif(
    not (FILES_DIR / "sample_doc.doc").exists() or shutil.which("antiword") is None,
    reason="нет образца",
)
def test_parse_doc_fixture() -> None:
    doc = parse(_read_fixture("sample_doc.doc"), "sample_doc.doc")
    assert doc.format == "doc"
    assert "Регламент" in doc.markdown


@pytest.mark.skipif(
    not (FILES_DIR / "sample_workbook.xls").exists(),
    reason="нет образца",
)
def test_parse_xls_fixture() -> None:
    doc = parse(_read_fixture("sample_workbook.xls"), "sample_workbook.xls")
    assert doc.format == "xls"
    assert "## Лист: Продажи" in doc.markdown


def test_parse_doc_via_mocked_antiword_success_and_errors(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    fake_ole = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 64

    # 1. Success path with UTF-8 Russian & English text
    def fake_run_ok(*args: Any, **kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        assert kwargs["timeout"] == 30
        return subprocess.CompletedProcess(
            args=args[0],
            returncode=0,
            stdout=(
                "Договор аренды помещения в Москве.\n\n"
                "Lease agreement terms and payment schedule for 2026.\n"
            ).encode(),
            stderr=b"",
        )

    monkeypatch.setattr(subprocess, "run", fake_run_ok)
    doc = parse(fake_ole, "lease.doc")
    assert doc.format == "doc"
    assert "Договор аренды" in doc.markdown
    assert "Lease agreement" in doc.markdown

    # 2. Missing antiword binary -> logs clear error and raises corrupted
    def fake_run_missing(*args: Any, **kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        raise FileNotFoundError("No such file or directory: 'antiword'")

    parsers_logger = logging.getLogger("app.services.ingestion.parsers")
    monkeypatch.setattr(parsers_logger, "disabled", False)
    monkeypatch.setattr(subprocess, "run", fake_run_missing)
    with (
        caplog.at_level(logging.ERROR, logger="app.services.ingestion.parsers"),
        pytest.raises(IngestionError) as exc_missing,
    ):
        parse(fake_ole, "lease.doc")
    assert exc_missing.value.code is IngestionErrorCode.CORRUPTED
    assert "antiword" in caplog.text.lower()

    # 3. Timeout -> parse_timeout
    def fake_run_timeout(*args: Any, **kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        raise subprocess.TimeoutExpired(cmd="antiword", timeout=30)

    monkeypatch.setattr(subprocess, "run", fake_run_timeout)
    with pytest.raises(IngestionError) as exc_timeout:
        parse(fake_ole, "lease.doc")
    assert exc_timeout.value.code is IngestionErrorCode.PARSE_TIMEOUT

    # 4. Non-zero exit code -> corrupted
    def fake_run_fail(*args: Any, **kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        return subprocess.CompletedProcess(
            args=args[0],
            returncode=1,
            stdout=b"",
            stderr=b"Not a Word Document",
        )

    monkeypatch.setattr(subprocess, "run", fake_run_fail)
    with pytest.raises(IngestionError) as exc_fail:
        parse(fake_ole, "lease.doc")
    assert exc_fail.value.code is IngestionErrorCode.CORRUPTED


def test_parse_xls_via_mocked_xlrd(monkeypatch: pytest.MonkeyPatch) -> None:
    class _Cell:
        def __init__(self, ctype: int, value: Any) -> None:
            self.ctype = ctype
            self.value = value

    class _Sheet:
        def __init__(self, name: str, grid: list[list[_Cell]]) -> None:
            self.name = name
            self._grid = grid
            self.nrows = len(grid)
            self.ncols = len(grid[0]) if grid else 0

        def cell(self, r: int, c: int) -> _Cell:
            return self._grid[r][c]

    class _Book:
        datemode = 0

        def sheets(self) -> list[_Sheet]:
            e = _Cell(xlrd.XL_CELL_EMPTY, "")
            # Sheet with empty top row and empty left column -> data lives at B2:E4
            data_sheet = _Sheet(
                "Бюджет",
                [
                    [e, e, e, e, e],
                    [
                        e,
                        _Cell(xlrd.XL_CELL_TEXT, "Дата"),
                        _Cell(xlrd.XL_CELL_TEXT, "Статья"),
                        _Cell(xlrd.XL_CELL_TEXT, "Сумма"),
                        _Cell(xlrd.XL_CELL_TEXT, "Оплачено"),
                    ],
                    [
                        e,
                        _Cell(xlrd.XL_CELL_DATE, 46037.0),  # 15.01.2026 in Excel 1900 system
                        _Cell(xlrd.XL_CELL_TEXT, "Аренда | офис"),
                        _Cell(xlrd.XL_CELL_NUMBER, 150000.0),
                        _Cell(xlrd.XL_CELL_BOOLEAN, 1),
                    ],
                    [
                        e,
                        _Cell(xlrd.XL_CELL_DATE, 46068.0),  # 15.02.2026
                        _Cell(xlrd.XL_CELL_TEXT, "Интернет"),
                        _Cell(xlrd.XL_CELL_NUMBER, 4950.5),
                        _Cell(xlrd.XL_CELL_BOOLEAN, 0),
                    ],
                ],
            )
            empty_sheet = _Sheet("Пустой", [[e, e]])
            return [data_sheet, empty_sheet]

    monkeypatch.setattr(xlrd, "open_workbook", lambda **kwargs: _Book())

    fake_ole = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 64
    doc = parse(fake_ole, "budget.xls")

    assert doc.format == "xls"
    assert doc.page_count == 1
    assert "## Лист: Бюджет" in doc.markdown
    assert "Пустой" not in doc.markdown
    assert r"Аренда \| офис" in doc.markdown
    assert "| 150000 |" in doc.markdown
    assert "| 4950.5 |" in doc.markdown
    assert "| TRUE |" in doc.markdown
    assert "| FALSE |" in doc.markdown
    assert "15.01.2026" in doc.markdown

    chunks = make_chunks(doc)
    assert len(chunks) == 1
    assert chunks[0].locator["kind"] == "sheet"
    assert chunks[0].locator["sheet"] == "Бюджет"
    assert chunks[0].locator["range"] == "B2:E4"
    _assert_table_chunk_offsets(doc, 0, chunks[0].content, chunks[0].locator)


# --- 5.4 Chunking and locators ---


def test_chunk_text_word_lengths_headings_overlap_and_exact_offsets() -> None:
    sec1_paras = [
        " ".join(f"Первый_{i}_{w}" for w in range(45)) + f". Конец абзаца {i} первого раздела."
        for i in range(7)
    ]
    sec2_paras = [
        " ".join(f"Второй_{i}_{w}" for w in range(45)) + f". Итог абзаца {i} второго раздела."
        for i in range(7)
    ]
    sec3_paras = [
        " ".join(f"Third_{i}_{w}" for w in range(45)) + f". End of paragraph {i} in section three."
        for i in range(7)
    ]

    txt = (
        "# Введение\n\n"
        + "\n\n".join(sec1_paras)
        + "\n\n## Основная часть\n\n"
        + "\n\n".join(sec2_paras)
        + "\n\n### Заключение\n\n"
        + "\n\n".join(sec3_paras)
    )
    doc = parse(txt.encode("utf-8"), "long_report.txt")
    chunks = make_chunks(doc)

    assert len(chunks) >= 3
    for idx, chunk in enumerate(chunks):
        assert chunk.position == idx
        loc = chunk.locator
        assert loc["kind"] == "section"
        assert "heading" in loc
        # Exact char_start/char_end match in Markdown!
        assert doc.markdown[loc["char_start"] : loc["char_end"]] == chunk.content

        words = _count_prose_words(chunk.content)
        assert words <= 500
        if idx < len(chunks) - 1:
            assert words >= 300

    # Headings resolved properly across sections
    headings = [c.locator["heading"] for c in chunks]
    assert "Введение" in headings
    assert "Основная часть" in headings
    assert "Заключение" in headings

    # Overlap: chunk N+1 starts with the last sentence of chunk N
    for prev_chunk, next_chunk in zip(chunks, chunks[1:], strict=False):
        prev_last_sentence = prev_chunk.content.rsplit(". ", 1)[-1].strip()
        assert next_chunk.content.startswith(prev_last_sentence)


def test_chunk_long_single_paragraph_splits_by_sentences() -> None:
    # Single paragraph of ~750 words (50 sentences * 15 words)
    sentences = [
        f"Предложение номер {i} содержит подробное описание условий выполнения работ по проекту."
        for i in range(1, 65)
    ]
    txt = "# Длинный абзац\n\n" + " ".join(sentences)
    doc = parse(txt.encode("utf-8"), "long_para.txt")
    chunks = make_chunks(doc)

    assert len(chunks) >= 2
    for idx, chunk in enumerate(chunks):
        loc = chunk.locator
        assert doc.markdown[loc["char_start"] : loc["char_end"]] == chunk.content
        words = _count_prose_words(chunk.content)
        assert words <= 500
        if idx < len(chunks) - 1:
            assert words >= 300
            # Ends cleanly at sentence punctuation
            assert chunk.content.endswith(".")

    # Overlap preserved between split sentence chunks
    prev_tail = chunks[0].content.rsplit(". ", 1)[-1]
    assert chunks[1].content.startswith(prev_tail)


def test_chunk_pdf_multipage_locators_and_offsets() -> None:
    def _page_lines(page_label: str, line_count: int) -> list[str]:
        return [
            f"{page_label} строка {i} содержит сведения о поставке оборудования и сроках оплаты."
            for i in range(1, line_count + 1)
        ]

    # ~350 words per page across 3 pages -> multiple chunks spanning pages 1..3
    pdf_bytes = build_minimal_pdf(
        [
            (_page_lines("Первая", 36), False),
            (_page_lines("Вторая", 36), True),
            (_page_lines("Третья", 36), False),
        ]
    )
    doc = parse(pdf_bytes, "multipage.pdf")
    chunks = make_chunks(doc)

    assert len(chunks) >= 3
    for chunk in chunks:
        loc = chunk.locator
        assert loc["kind"] == "pdf"
        assert 1 <= loc["page_from"] <= loc["page_to"] <= 3
        assert doc.markdown[loc["char_start"] : loc["char_end"]] == chunk.content
        assert _count_prose_words(chunk.content) <= 500

    assert chunks[0].locator["page_from"] == 1
    assert chunks[-1].locator["page_to"] == 3


def test_chunk_xlsx_repeats_headers_and_tracks_real_cell_ranges() -> None:
    doc = parse(_read_fixture("sample_workbook.xlsx"), "sample_workbook.xlsx")
    chunks = make_chunks(doc)

    # 60 data rows -> 2 balanced chunks of 30 rows each (within 20-50)
    assert len(chunks) == 2

    for idx, chunk in enumerate(chunks):
        assert chunk.position == idx
        assert chunk.content.startswith(
            "## Лист: Продажи\nСтолбцы: Дата | Товар | Регион | Сумма | Комментарий"
        )
        data_lines = [line for line in chunk.content.splitlines() if line.startswith("Строка ")]
        assert 20 <= len(data_lines) <= 50
        assert all("Лист: Продажи;" in line and "Товар:" in line for line in data_lines)
        _assert_table_chunk_offsets(doc, idx, chunk.content, chunk.locator)

    assert chunks[0].locator["kind"] == "sheet"
    assert chunks[0].locator["sheet"] == "Продажи"
    assert chunks[0].locator["range"] == "A1:E31"

    assert chunks[1].locator["kind"] == "sheet"
    assert chunks[1].locator["sheet"] == "Продажи"
    assert chunks[1].locator["range"] == "A32:E61"


def test_chunk_xlsx_with_offset_origin_reports_true_excel_range() -> None:
    def _populate(wb: Any) -> None:
        ws = wb.active
        ws.title = "Склад"
        # Leave rows 1-2 and columns A-B empty; table starts at C3:F58 (header row 3 + 55 data rows)
        headers = ["Артикул", "Наименование", "Остаток", "Дата"]
        for c_idx, title in enumerate(headers, start=3):
            ws.cell(row=3, column=c_idx, value=title)
        for offset in range(1, 56):
            r = 3 + offset
            ws.cell(row=r, column=3, value=f"SKU-{offset:03d}")
            ws.cell(row=r, column=4, value=f"Деталь {offset}")
            ws.cell(row=r, column=5, value=offset * 10)
            ws.cell(row=r, column=6, value=date(2026, 3, 1 + (offset % 28)))

    raw = _make_xlsx_bytes(_populate)
    doc = parse(raw, "warehouse.xlsx")
    chunks = make_chunks(doc)

    assert len(chunks) == 2
    assert chunks[0].locator["sheet"] == "Склад"
    assert chunks[0].locator["range"] == "C3:F31"  # Header row 3 + 28 data rows (4..31)
    assert chunks[1].locator["sheet"] == "Склад"
    assert chunks[1].locator["range"] == "C32:F58"  # 27 data rows (32..58)
    for idx, chunk in enumerate(chunks):
        _assert_table_chunk_offsets(doc, idx, chunk.content, chunk.locator)


def test_chunk_csv_repeats_header_and_tracks_rows_and_offsets() -> None:
    doc = parse(_read_fixture("sample_cp1251.csv"), "sample_cp1251.csv")
    chunks = make_chunks(doc)

    # 55 data rows -> 2 balanced chunks (28 and 27 data rows, both in 20-50)
    assert len(chunks) == 2
    assert chunks[0].locator["kind"] == "rows"
    assert chunks[0].locator["row_from"] == 1
    assert chunks[0].locator["row_to"] == 29

    assert chunks[1].locator["kind"] == "rows"
    assert chunks[1].locator["row_from"] == 30
    assert chunks[1].locator["row_to"] == 56

    for idx, chunk in enumerate(chunks):
        assert chunk.content.startswith("Столбцы: Код | Наименование | Отдел | Заметка\n\nСтрока ")
        data_lines = [line for line in chunk.content.splitlines() if line.startswith("Строка ")]
        assert 20 <= len(data_lines) <= 50
        assert all("Код:" in line and "Отдел:" in line for line in data_lines)
        _assert_table_chunk_offsets(doc, idx, chunk.content, chunk.locator)


# --- Smart tables: multi-level merged headers, transposed tables, 2000 rows, multilingual ---


def test_parse_xlsx_multilevel_merged_headers_and_vertical_data_merge() -> None:
    doc = parse(_read_fixture("sample_merged_headers.xlsx"), "sample_merged_headers.xlsx")

    assert doc.format == "xlsx"
    assert len(doc.tables) == 1
    tbl = doc.tables[0]
    assert tbl.sheet_name == "Ведомость"
    assert tbl.caption == "Ведомость оплаты студентов за 2025/2026 учебный год"
    assert tbl.headers == (
        "Группа",
        "ФИО",
        "Договор №",
        "Оплата / 1 семестр / Сумма",
        "Оплата / 1 семестр / Статус",
        "Оплата / 2 семестр / Сумма",
        "Оплата / 2 семестр / Статус",
    )

    # Vertical merge in Группа ("ИС-21" across rows 5..7) is propagated to Каримова и Рахимов.
    rows_by_fio = {r.values[1]: r for r in tbl.data_rows}
    assert rows_by_fio["Алиев Фарход"].values[0] == "ИС-21"
    assert rows_by_fio["Каримова Нигора"].values[0] == "ИС-21"
    assert rows_by_fio["Рахимов Далер"].values[0] == "ИС-21"
    assert rows_by_fio["Каримова Нигора"].values[6] == "Не оплачено"
    assert rows_by_fio["Собирова Мадина"].values[0] == "ЭК-102"

    chunks = make_chunks(doc)
    assert len(chunks) == 1
    content = chunks[0].content
    assert "Оплата / 2 семестр / Статус: Не оплачено" in content
    assert "Лист: Ведомость; Группа: ИС-21; ФИО: Каримова Нигора" in content
    _assert_table_chunk_offsets(doc, 0, content, chunks[0].locator)

    assert doc.structure["kind"] == "tabular"
    assert doc.structure["tables"][0]["row_count"] == 4
    assert doc.structure["tables"][0]["header_rows"] == 3


def test_parse_xlsx_transposed_table_converts_to_records() -> None:
    doc = parse(_read_fixture("sample_transposed.xlsx"), "sample_transposed.xlsx")

    assert doc.format == "xlsx"
    assert len(doc.tables) == 1
    tbl = doc.tables[0]
    assert tbl.transposed is True
    assert tbl.headers == ("ФИО", "Группа", "Договор №", "Дата", "Сумма", "Оплата")
    assert len(tbl.data_rows) == 4

    rows_by_fio = {r.values[0]: r for r in tbl.data_rows}
    assert rows_by_fio["Юсупова Зарина"].values[2] == "ТР-102"
    assert rows_by_fio["Юсупова Зарина"].values[4] == "0"
    assert rows_by_fio["Юсупова Зарина"].values[5] == "Не оплачено"

    chunks = make_chunks(doc)
    assert len(chunks) == 1
    assert chunks[0].locator["sheet"] == "Карточки"
    assert chunks[0].locator["transposed"] is True
    assert (
        "Лист: Карточки; ФИО: Юсупова Зарина; Группа: ПИ-31; Договор №: ТР-102" in chunks[0].content
    )
    _assert_table_chunk_offsets(doc, 0, chunks[0].content, chunks[0].locator)
    assert doc.structure["tables"][0]["transposed"] is True


def test_parse_xlsx_2000_students_chunks_structure_and_value_hints() -> None:
    doc = parse(_read_fixture("sample_students_2000.xlsx"), "sample_students_2000.xlsx")

    assert doc.format == "xlsx"
    assert doc.structure["kind"] == "tabular"
    tbl_struct = doc.structure["tables"][0]
    assert tbl_struct["sheet"] == "Студенты"
    assert tbl_struct["row_count"] == 2000
    status_hints = {h["value"]: h["count"] for h in tbl_struct["column_hints"]["Статус оплаты"]}
    assert status_hints["Оплачено"] == 1995
    assert status_hints["Не оплачено"] == 1
    assert status_hints["Қарздор"] == 1
    assert status_hints[""] == 1

    chunks = make_chunks(doc)
    assert 40 <= len(chunks) <= 100
    for idx, ch in enumerate(chunks):
        assert ch.content.startswith("## Лист: Студенты\nСтолбцы: № | ФИО |")
        record_lines = [line for line in ch.content.splitlines() if line.startswith("Строка ")]
        assert 20 <= len(record_lines) <= 50
        _assert_table_chunk_offsets(doc, idx, ch.content, ch.locator)

    # Confirm deep unpaid student row is searchable inside its self-contained chunk
    assert any(
        "Одинаев Фирдавс Бобоевич" in ch.content and "Статус оплаты: нет" in ch.content
        for ch in chunks
    )


def test_parse_tajik_and_mixed_ru_en_fixtures_and_text_normalization() -> None:
    from app.core.text_norm import extract_exact_tokens, normalize_search_text

    tajik_doc = parse(_read_fixture("sample_tajik.txt"), "sample_tajik.txt")
    assert "донишҷӯ" in tajik_doc.markdown
    assert "қарздор" in tajik_doc.markdown

    mixed_doc = parse(_read_fixture("sample_mixed_ru_en.docx"), "sample_mixed_ru_en.docx")
    assert "INV-9021" in mixed_doc.markdown
    assert "Договор №45/2026" in mixed_doc.markdown
    assert len(mixed_doc.structure["tables"]) == 1
    assert mixed_doc.structure["tables"][0]["columns"] == ["Invoice", "Клиент", "Дата", "Status"]

    assert (
        normalize_search_text("Донишҷӯи Қарздор — Ҳуҷҷати Ғайри Расмӣ, Ёжик и Йод, Café")
        == "донишчуи карздор - хуччати гайри расми, ежик и йод, cafe"
    )
    tokens = extract_exact_tokens("Договор №45/2026 от 15.04.2026 по счёту INV-9021")
    assert "15.04.2026" in tokens
    assert "inv-9021" in tokens
    assert "№45/2026" in tokens
