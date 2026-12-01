import csv
import io
import logging
import math
import re
import subprocess
import tempfile
from datetime import date, datetime, time
from pathlib import Path
from typing import Any, Literal

import charset_normalizer
import docx
import openpyxl
import pdfplumber
import xlrd
from docx.document import Document as DocxDocument
from docx.table import Table as DocxTable
from docx.text.paragraph import Paragraph as DocxParagraph

from app.services.ingestion.tables import (
    MergedRange,
    NormalizedTable,
    build_document_structure,
    col_index_to_letter,
    extract_xlsx_merged_cells,
    normalize_table_grid,
)
from app.services.ingestion.types import (
    DOC_PARSE_TIMEOUT_SECONDS,
    IMAGE_MARKER,
    MAX_MARKDOWN_CHARS,
    DocumentFormat,
    IngestionError,
    IngestionErrorCode,
    OutlineItem,
    ParsedDocument,
    TableMeta,
    TableRowMeta,
)
from app.services.ingestion.validators import validate_file_before_parse

logger = logging.getLogger(__name__)

_HEADING_STYLE_RE = re.compile(r"^(?:heading|заголовок)\s*(\d+)$", re.IGNORECASE)
_MARKDOWN_HEADING_RE = re.compile(r"^(#{1,3})\s+(.+?)\s*#*$")
_BLANK_LINES_RE = re.compile(r"\n\s*\n+")

_MIN_MEANINGFUL_CHARS_PER_PAGE = 20
_MIN_TOTAL_MEANINGFUL_CHARS = 100


def _count_meaningful_chars(text: str) -> int:
    return sum(1 for ch in text if ch.isalnum())


def _col_index_to_letter(col_idx: int) -> str:
    """Convert 1-based column index to Excel column letters (1 -> A, 27 -> AA)."""
    return col_index_to_letter(col_idx)


def _format_cell_value(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, datetime):
        if value.hour == 0 and value.minute == 0 and value.second == 0:
            return value.strftime("%d.%m.%Y")
        if value.second == 0:
            return value.strftime("%d.%m.%Y %H:%M")
        return value.strftime("%d.%m.%Y %H:%M:%S")
    if isinstance(value, date):
        return value.strftime("%d.%m.%Y")
    if isinstance(value, time):
        if value.second == 0:
            return value.strftime("%H:%M")
        return value.strftime("%H:%M:%S")
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if math.isnan(value) or math.isinf(value):
            return ""
        if value.is_integer():
            return str(int(value))
        rounded = round(value, 10)
        if rounded == 0:
            return "0"
        formatted = f"{rounded:.10f}".rstrip("0").rstrip(".")
        return "0" if formatted == "-0" else formatted
    return str(value)


def _escape_table_cell(text: str) -> str:
    # Replace line breaks with spaces so every Markdown table row stays on one line
    # without introducing raw HTML tags like <br>.
    cleaned = text.replace("\r\n", " ").replace("\r", " ").replace("\n", " ").strip()
    return cleaned.replace("|", r"\|")


def _format_md_row(cells: list[str]) -> str:
    return "| " + " | ".join(cells) + " |"


def _decode_text_bytes(data: bytes) -> str:
    if not data:
        return ""
    if data.startswith(b"\xef\xbb\xbf"):
        try:
            return data.decode("utf-8-sig")
        except UnicodeDecodeError:
            pass
    if data.startswith((b"\xff\xfe\x00\x00", b"\x00\x00\xfe\xff")):
        try:
            return data.decode("utf-32")
        except UnicodeDecodeError:
            pass
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        try:
            return data.decode("utf-16")
        except UnicodeDecodeError:
            pass

    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        pass

    match = charset_normalizer.from_bytes(data).best()
    if match is None:
        raise IngestionError(IngestionErrorCode.CORRUPTED, "Unable to detect text encoding")
    return str(match)


def extract_markdown_outline(markdown: str) -> list[OutlineItem]:
    outline: list[OutlineItem] = []
    offset = 0
    in_code_fence = False

    for line in markdown.splitlines(keepends=True):
        stripped = line.rstrip("\r\n")
        if stripped.startswith("```"):
            in_code_fence = not in_code_fence
        elif not in_code_fence:
            match = _MARKDOWN_HEADING_RE.match(stripped)
            if match:
                level = len(match.group(1))
                title = match.group(2).strip()
                if title:
                    outline.append(
                        OutlineItem(
                            level=level,
                            title=title,
                            char_start=offset,
                        )
                    )
        offset += len(line)

    return outline


def _normalize_plain_paragraphs(raw_text: str) -> str:
    normalized = raw_text.replace("\r\n", "\n").replace("\r", "\n")
    paragraphs: list[str] = []
    for block in _BLANK_LINES_RE.split(normalized):
        lines = [line.rstrip() for line in block.split("\n")]
        cleaned = "\n".join(lines).strip()
        if cleaned:
            paragraphs.append(cleaned)
    return "\n\n".join(paragraphs)


def render_normalized_tables(
    tables: list[NormalizedTable],
) -> tuple[str, tuple[TableMeta, ...], int]:
    """Render normalized sheet/CSV tables into Markdown and exact TableMeta coordinates."""
    md_parts: list[str] = []
    tables_meta: list[TableMeta] = []
    meaningful_chars = 0
    cursor = 0

    for sec_idx, tbl in enumerate(tables):
        if sec_idx > 0:
            md_parts.append("\n\n")
            cursor += 2

        section_char_start = cursor
        section_heading: str | None = None
        if tbl.sheet_name is not None:
            section_heading = f"## Лист: {tbl.sheet_name}"
            md_parts.append(section_heading)
            cursor += len(section_heading)
            md_parts.append("\n\n")
            cursor += 2

        if tbl.caption:
            caption_line = f"*{tbl.caption}*"
            meaningful_chars += _count_meaningful_chars(tbl.caption)
            md_parts.append(caption_line)
            cursor += len(caption_line)
            md_parts.append("\n\n")
            cursor += 2

        for cell in tbl.headers:
            meaningful_chars += _count_meaningful_chars(cell)
        escaped_header = [_escape_table_cell(cell) for cell in tbl.headers]
        header_line = _format_md_row(escaped_header)
        separator_line = _format_md_row(["---" for _ in escaped_header])

        md_parts.append(header_line)
        cursor += len(header_line)
        md_parts.append("\n")
        cursor += 1
        md_parts.append(separator_line)
        cursor += len(separator_line)
        header_char_end = cursor

        data_row_metas: list[TableRowMeta] = []
        for row_num, raw_cells in tbl.rows:
            for cell in raw_cells:
                meaningful_chars += _count_meaningful_chars(cell)
            escaped_cells = [_escape_table_cell(cell) for cell in raw_cells]
            row_line = _format_md_row(escaped_cells)
            md_parts.append("\n")
            cursor += 1
            row_start = cursor
            md_parts.append(row_line)
            cursor += len(row_line)
            row_end = cursor
            data_row_metas.append(
                TableRowMeta(
                    row_num=row_num,
                    char_start=row_start,
                    char_end=row_end,
                    values=tuple(raw_cells),
                )
            )

        meta_kind: Literal["sheet", "csv"] = "sheet" if tbl.sheet_name is not None else "csv"
        tables_meta.append(
            TableMeta(
                kind=meta_kind,
                sheet_name=tbl.sheet_name,
                section_heading=section_heading,
                header_line=header_line,
                separator_line=separator_line,
                col_start=tbl.col_start,
                col_end=tbl.col_end,
                header_row_num=tbl.header_row_num,
                section_char_start=section_char_start,
                header_char_end=header_char_end,
                data_rows=tuple(data_row_metas),
                headers=tbl.headers,
                caption=tbl.caption,
                transposed=tbl.transposed,
                orig_row_start=tbl.orig_row_start,
                orig_row_end=tbl.orig_row_end,
            )
        )

    return "".join(md_parts), tuple(tables_meta), meaningful_chars


def _parse_pdf(data: bytes) -> tuple[str, list[OutlineItem], int, int, tuple[TableMeta, ...]]:
    try:
        pdf = pdfplumber.open(io.BytesIO(data))
    except Exception as exc:
        raise IngestionError(IngestionErrorCode.CORRUPTED, f"Failed to open PDF: {exc}") from exc

    page_blocks: list[str] = []
    page_marker_offsets: list[tuple[int, int]] = []
    meaningful_chars = 0
    cursor = 0

    try:
        page_count = len(pdf.pages)
        for page_num, page in enumerate(pdf.pages, start=1):
            raw_text = page.extract_text() or ""
            cleaned_text = _normalize_plain_paragraphs(raw_text)
            meaningful_chars += _count_meaningful_chars(cleaned_text)

            has_images = bool(page.images)
            parts: list[str] = [f"<!-- page:{page_num} -->"]
            if cleaned_text:
                parts.append(cleaned_text)
            if has_images:
                parts.append(IMAGE_MARKER)

            page_block = "\n\n".join(parts)
            if page_blocks:
                cursor += 2  # "\n\n" separator between pages
            page_marker_offsets.append((page_num, cursor))
            page_blocks.append(page_block)
            cursor += len(page_block)
    except IngestionError:
        raise
    except Exception as exc:
        raise IngestionError(IngestionErrorCode.CORRUPTED, f"Failed to parse PDF: {exc}") from exc
    finally:
        pdf.close()

    markdown = "\n\n".join(page_blocks)
    outline = extract_markdown_outline(markdown)
    if not outline:
        outline = [
            OutlineItem(level=1, title=f"Страница {page_num}", char_start=offset)
            for page_num, offset in page_marker_offsets
        ]
    return markdown, outline, page_count, meaningful_chars, ()


def _local_tag(tag: str) -> str:
    if "}" in tag:
        return tag.rsplit("}", 1)[1]
    return tag


def _element_has_image(element: Any) -> bool:
    for node in element.iter():
        local = _local_tag(str(node.tag))
        if local in ("blip", "imagedata"):
            return True
    return False


def _docx_heading_level(paragraph: DocxParagraph) -> int | None:
    style_name = (paragraph.style.name or "").strip() if paragraph.style is not None else ""
    lower = style_name.lower()
    if lower == "title":
        return 1
    if lower == "subtitle":
        return 2
    match = _HEADING_STYLE_RE.match(style_name)
    if match:
        level = int(match.group(1))
        if level >= 1:
            return min(level, 3)

    p_pr = paragraph._p.pPr
    if p_pr is not None:
        for child in p_pr:
            if _local_tag(str(child.tag)) == "outlineLvl":
                val = child.attrib.get(
                    "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}val"
                )
                if val is not None and val.isdigit():
                    return min(int(val) + 1, 3)
    return None


def _docx_list_info(paragraph: DocxParagraph) -> tuple[bool, bool, int]:
    """Return (is_list, is_ordered, indent_level)."""
    style_name = (paragraph.style.name or "").strip() if paragraph.style is not None else ""
    lower = style_name.lower()

    is_list = False
    is_ordered = False
    indent_level = 0

    if lower.startswith(("list", "список")):
        is_list = True
        if "number" in lower or "нумер" in lower:
            is_ordered = True

    p_pr = paragraph._p.pPr
    if p_pr is not None:
        for child in p_pr:
            if _local_tag(str(child.tag)) == "numPr":
                is_list = True
                for sub in child:
                    if _local_tag(str(sub.tag)) == "ilvl":
                        val = sub.attrib.get(
                            "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}val"
                        )
                        if val is not None and val.isdigit():
                            indent_level = min(int(val), 4)

    return is_list, is_ordered, indent_level


def _docx_table_to_markdown(table: DocxTable) -> tuple[str | None, int]:
    raw_rows: list[list[str]] = []
    meaningful_chars = 0

    for row in table.rows:
        cells: list[str] = []
        for cell in row.cells:
            cell_text = cell.text.strip()
            meaningful_chars += _count_meaningful_chars(cell_text)
            if not cell_text and _element_has_image(cell._tc):
                cell_text = IMAGE_MARKER
            cells.append(cell_text)
        if any(c != "" for c in cells):
            raw_rows.append(cells)

    if not raw_rows:
        return None, 0

    width = max(len(r) for r in raw_rows)
    padded_rows = [r + [""] * (width - len(r)) for r in raw_rows]
    escaped_rows = [[_escape_table_cell(c) for c in r] for r in padded_rows]

    header_line = _format_md_row(escaped_rows[0])
    separator_line = _format_md_row(["---" for _ in escaped_rows[0]])
    data_lines = [_format_md_row(r) for r in escaped_rows[1:]]
    table_md = "\n".join([header_line, separator_line, *data_lines])
    return table_md, meaningful_chars


def _parse_docx(data: bytes) -> tuple[str, list[OutlineItem], int, int, tuple[TableMeta, ...]]:
    try:
        document: DocxDocument = docx.Document(io.BytesIO(data))
    except Exception as exc:
        raise IngestionError(IngestionErrorCode.CORRUPTED, f"Failed to open DOCX: {exc}") from exc

    # Track blocks as (kind, text) so consecutive list items join with single newline.
    blocks: list[tuple[str, str]] = []
    meaningful_chars = 0
    ordered_counters: dict[int, int] = {}

    try:
        for child in document.element.body:
            tag = _local_tag(str(child.tag))
            if tag == "p":
                paragraph = DocxParagraph(child, document)
                text = paragraph.text.strip()
                has_image = _element_has_image(child)

                if text:
                    meaningful_chars += _count_meaningful_chars(text)
                    heading_level = _docx_heading_level(paragraph)
                    if heading_level is not None:
                        ordered_counters.clear()
                        blocks.append(("block", f"{'#' * heading_level} {text}"))
                    else:
                        is_list, is_ordered, indent_level = _docx_list_info(paragraph)
                        if is_list:
                            indent = "  " * indent_level
                            if is_ordered:
                                next_num = ordered_counters.get(indent_level, 0) + 1
                                ordered_counters[indent_level] = next_num
                                blocks.append(("list", f"{indent}{next_num}. {text}"))
                            else:
                                ordered_counters.pop(indent_level, None)
                                blocks.append(("list", f"{indent}- {text}"))
                        else:
                            ordered_counters.clear()
                            blocks.append(("block", text))

                if has_image:
                    ordered_counters.clear()
                    blocks.append(("block", IMAGE_MARKER))

            elif tag == "tbl":
                ordered_counters.clear()
                table = DocxTable(child, document)
                table_md, table_chars = _docx_table_to_markdown(table)
                meaningful_chars += table_chars
                if table_md:
                    blocks.append(("block", table_md))
    except IngestionError:
        raise
    except Exception as exc:
        raise IngestionError(IngestionErrorCode.CORRUPTED, f"Failed to parse DOCX: {exc}") from exc

    parts: list[str] = []
    prev_kind: str | None = None
    for kind, content in blocks:
        if prev_kind is not None:
            separator = "\n" if (prev_kind == "list" and kind == "list") else "\n\n"
            parts.append(separator)
        parts.append(content)
        prev_kind = kind

    markdown = "".join(parts)
    outline = extract_markdown_outline(markdown)
    return markdown, outline, 1, meaningful_chars, ()


def _parse_doc(
    data: bytes,
    filename: str,
) -> tuple[str, list[OutlineItem], int, int, tuple[TableMeta, ...]]:
    with tempfile.TemporaryDirectory(prefix="paperless_doc_") as tmp_dir:
        tmp_path = Path(tmp_dir) / "input.doc"
        tmp_path.write_bytes(data)

        try:
            completed = subprocess.run(
                ["antiword", "-m", "UTF-8.txt", "-w", "0", str(tmp_path)],
                capture_output=True,
                timeout=DOC_PARSE_TIMEOUT_SECONDS,
                check=False,
            )
        except FileNotFoundError as exc:
            logger.error(
                "antiword binary is not installed; cannot parse DOC file '%s'",
                filename,
            )
            raise IngestionError(
                IngestionErrorCode.CORRUPTED,
                "antiword is not installed",
            ) from exc
        except subprocess.TimeoutExpired as exc:
            logger.warning(
                "antiword timed out after %ds for DOC file '%s'",
                DOC_PARSE_TIMEOUT_SECONDS,
                filename,
            )
            raise IngestionError(
                IngestionErrorCode.PARSE_TIMEOUT,
                f"antiword timed out after {DOC_PARSE_TIMEOUT_SECONDS}s",
            ) from exc
        except OSError as exc:
            logger.error("Failed to run antiword for DOC file '%s': %s", filename, exc)
            raise IngestionError(
                IngestionErrorCode.CORRUPTED,
                f"Failed to execute antiword: {exc}",
            ) from exc

    if completed.returncode != 0:
        stderr_text = completed.stderr.decode("utf-8", errors="replace").strip()
        logger.warning(
            "antiword failed with code %d for DOC file '%s': %s",
            completed.returncode,
            filename,
            stderr_text,
        )
        raise IngestionError(
            IngestionErrorCode.CORRUPTED,
            f"antiword exited with status {completed.returncode}",
        )

    decoded = completed.stdout.decode("utf-8", errors="replace")
    markdown = _normalize_plain_paragraphs(decoded)
    meaningful_chars = _count_meaningful_chars(markdown)
    outline = extract_markdown_outline(markdown)
    return markdown, outline, 1, meaningful_chars, ()


def _parse_txt(data: bytes) -> tuple[str, list[OutlineItem], int, int, tuple[TableMeta, ...]]:
    decoded = _decode_text_bytes(data)
    markdown = _normalize_plain_paragraphs(decoded)
    meaningful_chars = _count_meaningful_chars(markdown)
    outline = extract_markdown_outline(markdown)
    return markdown, outline, 1, meaningful_chars, ()


def _detect_csv_delimiter(text: str) -> str:
    sample_lines = [line for line in text.splitlines() if line.strip()][:20]
    sample = "\n".join(sample_lines)
    if sample:
        try:
            dialect = csv.Sniffer().sniff(sample, delimiters=",;\t")
            if dialect.delimiter in (",", ";", "\t"):
                return dialect.delimiter
        except csv.Error:
            pass

        first_line = sample_lines[0]
        counts = {delim: first_line.count(delim) for delim in (",", ";", "\t")}
        best_delim, best_count = max(counts.items(), key=lambda item: item[1])
        if best_count > 0:
            return best_delim

    return ","


def _parse_csv(
    data: bytes,
) -> tuple[str, list[OutlineItem], int, int, tuple[TableMeta, ...], tuple[NormalizedTable, ...]]:
    decoded = _decode_text_bytes(data)
    normalized = decoded.replace("\r\n", "\n").replace("\r", "\n")
    delimiter = _detect_csv_delimiter(normalized)

    indexed_rows: list[tuple[int, list[str]]] = []
    try:
        reader = csv.reader(io.StringIO(normalized), delimiter=delimiter)
        for row_idx, row in enumerate(reader, start=1):
            indexed_rows.append((row_idx, row))
    except csv.Error as exc:
        raise IngestionError(IngestionErrorCode.CORRUPTED, f"Failed to parse CSV: {exc}") from exc

    norm_table = normalize_table_grid(indexed_rows, kind="csv", sheet_name=None)
    if norm_table is None:
        return "", [], 1, 0, (), ()

    markdown, tables_meta, meaningful_chars = render_normalized_tables([norm_table])
    return markdown, [], 1, meaningful_chars, tables_meta, (norm_table,)


def _parse_xlsx(
    data: bytes,
) -> tuple[str, list[OutlineItem], int, int, tuple[TableMeta, ...], tuple[NormalizedTable, ...]]:
    merged_by_sheet = extract_xlsx_merged_cells(data)
    try:
        workbook = openpyxl.load_workbook(
            io.BytesIO(data),
            read_only=True,
            data_only=True,
        )
    except Exception as exc:
        raise IngestionError(IngestionErrorCode.CORRUPTED, f"Failed to open XLSX: {exc}") from exc

    norm_tables: list[NormalizedTable] = []
    try:
        for sheet_name in workbook.sheetnames:
            worksheet = workbook[sheet_name]
            indexed_rows: list[tuple[int, list[str]]] = []
            for row_idx, row in enumerate(worksheet.iter_rows(values_only=True), start=1):
                formatted = [_format_cell_value(cell) for cell in row]
                indexed_rows.append((row_idx, formatted))

            norm_table = normalize_table_grid(
                indexed_rows,
                kind="sheet",
                sheet_name=sheet_name,
                merged_ranges=merged_by_sheet.get(sheet_name, ()),
            )
            if norm_table is None:
                continue
            norm_tables.append(norm_table)
    except IngestionError:
        raise
    except Exception as exc:
        raise IngestionError(IngestionErrorCode.CORRUPTED, f"Failed to parse XLSX: {exc}") from exc
    finally:
        workbook.close()

    if not norm_tables:
        return "", [], 0, 0, (), ()

    markdown, tables_meta, meaningful_chars = render_normalized_tables(norm_tables)
    outline = extract_markdown_outline(markdown)
    return markdown, outline, len(norm_tables), meaningful_chars, tables_meta, tuple(norm_tables)


def _format_xlrd_cell(cell: Any, datemode: Literal[0, 1]) -> str:
    ctype = cell.ctype
    if ctype in (xlrd.XL_CELL_EMPTY, xlrd.XL_CELL_BLANK, xlrd.XL_CELL_ERROR):
        return ""
    if ctype == xlrd.XL_CELL_DATE:
        try:
            dt = xlrd.xldate_as_datetime(cell.value, datemode)
            return _format_cell_value(dt)
        except Exception:
            return _format_cell_value(cell.value)
    if ctype == xlrd.XL_CELL_BOOLEAN:
        return "TRUE" if cell.value else "FALSE"
    if ctype == xlrd.XL_CELL_NUMBER:
        return _format_cell_value(float(cell.value))
    return _format_cell_value(cell.value)


def _parse_xls(
    data: bytes,
) -> tuple[str, list[OutlineItem], int, int, tuple[TableMeta, ...], tuple[NormalizedTable, ...]]:
    try:
        try:
            workbook = xlrd.open_workbook(file_contents=data, formatting_info=True)
        except NotImplementedError:
            workbook = xlrd.open_workbook(file_contents=data)
    except Exception as exc:
        raise IngestionError(IngestionErrorCode.CORRUPTED, f"Failed to open XLS: {exc}") from exc

    datemode: Literal[0, 1] = 1 if workbook.datemode == 1 else 0
    norm_tables: list[NormalizedTable] = []
    try:
        for sheet in workbook.sheets():
            indexed_rows: list[tuple[int, list[str]]] = []
            for r in range(sheet.nrows):
                formatted = [
                    _format_xlrd_cell(sheet.cell(r, c), datemode) for c in range(sheet.ncols)
                ]
                indexed_rows.append((r + 1, formatted))

            raw_merges = getattr(sheet, "merged_cells", ())
            sheet_merges = [
                MergedRange(min_row=rlo + 1, min_col=clo + 1, max_row=rhi, max_col=chi)
                for rlo, rhi, clo, chi in raw_merges
            ]

            norm_table = normalize_table_grid(
                indexed_rows,
                kind="sheet",
                sheet_name=str(sheet.name),
                merged_ranges=sheet_merges,
            )
            if norm_table is None:
                continue
            norm_tables.append(norm_table)
    except IngestionError:
        raise
    except Exception as exc:
        raise IngestionError(IngestionErrorCode.CORRUPTED, f"Failed to parse XLS: {exc}") from exc

    if not norm_tables:
        return "", [], 0, 0, (), ()

    markdown, tables_meta, meaningful_chars = render_normalized_tables(norm_tables)
    outline = extract_markdown_outline(markdown)
    return markdown, outline, len(norm_tables), meaningful_chars, tables_meta, tuple(norm_tables)


def _validate_extracted_text(markdown: str, page_count: int, meaningful_chars: int) -> None:
    if len(markdown) > MAX_MARKDOWN_CHARS:
        raise IngestionError(
            IngestionErrorCode.TOO_MUCH_TEXT,
            f"Extracted Markdown length {len(markdown)} exceeds limit {MAX_MARKDOWN_CHARS}",
        )

    divisor = max(page_count, 1)
    avg_chars_per_page = meaningful_chars / divisor
    if meaningful_chars == 0 or (
        avg_chars_per_page < _MIN_MEANINGFUL_CHARS_PER_PAGE
        and meaningful_chars < _MIN_TOTAL_MEANINGFUL_CHARS
    ):
        raise IngestionError(
            IngestionErrorCode.NO_TEXT,
            f"Too little meaningful text ({meaningful_chars} chars across {divisor} pages)",
        )


def parse(data: bytes, filename: str) -> ParsedDocument:
    """Parse raw file bytes into Markdown, outline, format, structure, and page/sheet count."""
    fmt: DocumentFormat = validate_file_before_parse(data, filename)
    norm_tables: tuple[NormalizedTable, ...] = ()

    if fmt == "pdf":
        markdown, outline, page_count, meaningful_chars, tables = _parse_pdf(data)
    elif fmt == "docx":
        markdown, outline, page_count, meaningful_chars, tables = _parse_docx(data)
    elif fmt == "doc":
        markdown, outline, page_count, meaningful_chars, tables = _parse_doc(data, filename)
    elif fmt == "txt":
        markdown, outline, page_count, meaningful_chars, tables = _parse_txt(data)
    elif fmt == "csv":
        markdown, outline, page_count, meaningful_chars, tables, norm_tables = _parse_csv(data)
    elif fmt == "xlsx":
        markdown, outline, page_count, meaningful_chars, tables, norm_tables = _parse_xlsx(data)
    else:  # xls
        markdown, outline, page_count, meaningful_chars, tables, norm_tables = _parse_xls(data)

    _validate_extracted_text(markdown, page_count, meaningful_chars)

    structure = build_document_structure(
        fmt=fmt,
        markdown=markdown,
        outline=[dict(item) for item in outline],
        page_count=page_count,
        normalized_tables=norm_tables,
    )

    return ParsedDocument(
        markdown=markdown,
        outline=outline,
        format=fmt,
        page_count=page_count,
        tables=tables,
        structure=structure,
    )
