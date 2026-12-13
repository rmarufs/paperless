import re
from collections import Counter
from collections.abc import Sequence
from typing import Any

from app.services.ingestion.tables.types import (
    MAX_COLUMN_HINT_ITEMS,
    MAX_LOW_CARDINALITY_DISTINCT,
    MAX_SAMPLE_ROWS,
    NormalizedTable,
    ParsedMarkdownTable,
)

_SHEET_HEADING_RE = re.compile(r"^## Лист:\s*(.+)$")
_TABLE_SEP_RE = re.compile(r"^\|(?:\s*:?-+:?\s*\|)+\s*$")


def format_self_contained_row(
    *,
    row_num: int,
    headers: Sequence[str],
    values: Sequence[str],
    sheet_name: str | None = None,
) -> str:
    """Format a single table row as a self-contained searchable record."""
    parts: list[str] = []
    if sheet_name:
        parts.append(f"Лист: {sheet_name}")
    wide_table = len(headers) > 15
    for header, raw_val in zip(headers, values, strict=False):
        val = raw_val.strip()
        if not val:
            if wide_table:
                continue
            parts.append(f"{header}: —")
        else:
            parts.append(f"{header}: {val}")
    return f"Строка {row_num} | " + "; ".join(parts)


def build_table_structure_entry(table: NormalizedTable) -> dict[str, Any]:
    """Build compact JSON-serializable schema summary for a single table/sheet."""
    row_count = len(table.rows)
    sample_rows: list[dict[str, Any]] = []
    for row_num, vals in table.rows[:MAX_SAMPLE_ROWS]:
        entry: dict[str, Any] = {"_row": row_num}
        for col_name, val in zip(table.headers, vals, strict=False):
            entry[col_name] = val
        sample_rows.append(entry)

    column_hints: dict[str, list[dict[str, Any]]] = {}
    if row_count >= 2:
        for col_idx, col_name in enumerate(table.headers):
            counts: Counter[str] = Counter()
            for _, vals in table.rows:
                val = vals[col_idx].strip() if col_idx < len(vals) else ""
                counts[val] += 1
                if len(counts) > MAX_LOW_CARDINALITY_DISTINCT:
                    break
            if 1 <= len(counts) <= MAX_LOW_CARDINALITY_DISTINCT:
                column_hints[col_name] = [
                    {"value": val, "count": cnt}
                    for val, cnt in counts.most_common(MAX_COLUMN_HINT_ITEMS)
                ]

    return {
        "sheet": table.sheet_name,
        "caption": table.caption,
        "columns": list(table.headers),
        "row_count": row_count,
        "transposed": table.transposed,
        "header_rows": max(1, table.header_row_end - table.header_row_num + 1),
        "col_start": table.col_start,
        "col_end": table.col_end,
        "header_row_num": table.header_row_num,
        "first_data_row": table.rows[0][0] if table.rows else (table.header_row_end + 1),
        "sample_rows": sample_rows,
        "column_hints": column_hints,
    }


def _split_md_table_line(line: str) -> list[str]:
    """Split a Markdown pipe-table row respecting escaped pipes '\\|'."""
    stripped = line.strip()
    if stripped.startswith("|"):
        stripped = stripped[1:]
    if stripped.endswith("|") and not stripped.endswith(r"\|"):
        stripped = stripped[:-1]

    cells: list[str] = []
    cur: list[str] = []
    i = 0
    n = len(stripped)
    while i < n:
        if stripped[i] == "\\" and i + 1 < n and stripped[i + 1] == "|":
            cur.append("|")
            i += 2
        elif stripped[i] == "|":
            cells.append("".join(cur).strip())
            cur = []
            i += 1
        else:
            cur.append(stripped[i])
            i += 1
    cells.append("".join(cur).strip())
    return cells


def parse_markdown_tables(
    markdown: str,
    *,
    default_header_row_num: int = 1,
    table_header_row_nums: Sequence[int] | None = None,
) -> list[ParsedMarkdownTable]:
    """Extract all Markdown pipe-tables from stored file_contents.markdown with exact offsets."""
    lines_with_offsets: list[tuple[int, int, str]] = []
    offset = 0
    for raw_line in markdown.splitlines(keepends=True):
        stripped = raw_line.rstrip("\r\n")
        lines_with_offsets.append((offset, offset + len(stripped), stripped))
        offset += len(raw_line)

    tables: list[ParsedMarkdownTable] = []
    n = len(lines_with_offsets)
    i = 0
    current_heading: str | None = None
    current_sheet: str | None = None
    pending_caption: str | None = None
    section_start_override: int | None = None

    while i < n:
        l_start, _, line = lines_with_offsets[i]
        stripped = line.strip()

        sheet_m = _SHEET_HEADING_RE.match(stripped)
        if sheet_m:
            current_sheet = sheet_m.group(1).strip()
            current_heading = current_sheet
            pending_caption = None
            section_start_override = l_start
            i += 1
            continue

        if stripped.startswith("#") and " " in stripped:
            current_heading = stripped.lstrip("#").strip()
            current_sheet = None
            pending_caption = None
            section_start_override = None
            i += 1
            continue

        if (
            i + 1 < n
            and stripped.startswith("|")
            and _TABLE_SEP_RE.match(lines_with_offsets[i + 1][2].strip())
        ):
            headers = tuple(_split_md_table_line(stripped))
            width = len(headers)
            _, sep_end, _ = lines_with_offsets[i + 1]
            sec_start = section_start_override if section_start_override is not None else l_start

            table_idx = len(tables)
            base_hdr_row = (
                table_header_row_nums[table_idx]
                if table_header_row_nums is not None and table_idx < len(table_header_row_nums)
                else default_header_row_num
            )

            rows: list[tuple[int, tuple[str, ...]]] = []
            spans: list[tuple[int, int]] = []
            j = i + 2
            row_num = base_hdr_row + 1
            while j < n and lines_with_offsets[j][2].strip().startswith("|"):
                r_start, r_end, r_line = lines_with_offsets[j]
                parsed_cells = _split_md_table_line(r_line)
                if len(parsed_cells) < width:
                    parsed_cells.extend([""] * (width - len(parsed_cells)))
                elif len(parsed_cells) > width:
                    parsed_cells = parsed_cells[:width]
                rows.append((row_num, tuple(parsed_cells)))
                spans.append((r_start, r_end))
                row_num += 1
                j += 1

            tables.append(
                ParsedMarkdownTable(
                    sheet_name=current_sheet or current_heading,
                    caption=pending_caption,
                    headers=headers,
                    rows=tuple(rows),
                    section_char_start=sec_start,
                    header_char_end=sep_end,
                    row_char_spans=tuple(spans),
                )
            )
            pending_caption = None
            section_start_override = None
            i = j
            continue

        if stripped and current_sheet is not None and not stripped.startswith("|"):
            pending_caption = stripped.strip("*")
        i += 1

    return tables


def build_document_structure(
    *,
    fmt: str,
    markdown: str,
    outline: Sequence[dict[str, Any]],
    page_count: int,
    normalized_tables: Sequence[NormalizedTable] = (),
) -> dict[str, Any]:
    """Build compact document structure JSON stored in file_contents.structure."""
    headings = [str(item.get("title") or "").strip() for item in outline if item.get("title")][:40]

    if normalized_tables:
        table_entries = [build_table_structure_entry(tbl) for tbl in normalized_tables]
        return {
            "kind": "tabular",
            "format": fmt,
            "page_count": page_count,
            "tables": table_entries,
            "headings": headings,
        }

    # For non-tabular files (e.g. DOCX/PDF/TXT), still capture embedded Markdown tables if any.
    md_tables = parse_markdown_tables(markdown)
    embedded_entries: list[dict[str, Any]] = []
    for mt in md_tables:
        norm_tbl = NormalizedTable(
            kind="markdown",
            sheet_name=mt.sheet_name,
            caption=mt.caption,
            headers=mt.headers,
            rows=mt.rows,
            col_start=1,
            col_end=len(mt.headers),
            header_row_num=1,
            header_row_end=1,
        )
        embedded_entries.append(build_table_structure_entry(norm_tbl))

    return {
        "kind": "document",
        "format": fmt,
        "page_count": page_count,
        "tables": embedded_entries,
        "headings": headings,
    }
