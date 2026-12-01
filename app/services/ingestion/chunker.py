import math
import re
from dataclasses import dataclass
from typing import Any

from app.services.ingestion.parsers import _col_index_to_letter, extract_markdown_outline
from app.services.ingestion.tables import (
    format_self_contained_row,
    parse_markdown_tables,
)
from app.services.ingestion.types import (
    IMAGE_MARKER,
    ChunkDraft,
    OutlineItem,
    ParsedDocument,
    TableMeta,
    TableRowMeta,
)

MIN_CHUNK_WORDS = 300
MAX_CHUNK_WORDS = 500
MAX_OVERLAP_WORDS = 150

MIN_TABLE_CHUNK_ROWS = 20
TARGET_TABLE_CHUNK_ROWS = 40
MAX_TABLE_CHUNK_ROWS = 50

_PAGE_MARKER_RE = re.compile(r"<!-- page:(\d+) -->")
_EXACT_PAGE_MARKER_RE = re.compile(r"^<!-- page:\d+ -->$")
_HEADING_LINE_RE = re.compile(r"^#{1,3}\s+.+$")
_BLANK_SPLIT_RE = re.compile(r"(?:\n[ \t]*\n)+")
_SENTENCE_END_RE = re.compile(r'(?<=[.!?…])[»"\'\)\]]*(?:\s+|$)')
_WORD_RE = re.compile(r"\S+")


@dataclass(frozen=True, slots=True)
class _SpanUnit:
    start: int
    end: int
    is_heading: bool
    is_marker: bool


def _count_words(text: str) -> int:
    cleaned = _PAGE_MARKER_RE.sub("", text)
    return len(_WORD_RE.findall(cleaned))


def _split_words_exact(text: str, base_offset: int, max_words: int) -> list[_SpanUnit]:
    matches = list(_WORD_RE.finditer(text))
    if not matches:
        return []
    units: list[_SpanUnit] = []
    for idx in range(0, len(matches), max_words):
        group = matches[idx : idx + max_words]
        units.append(
            _SpanUnit(
                start=base_offset + group[0].start(),
                end=base_offset + group[-1].end(),
                is_heading=False,
                is_marker=False,
            )
        )
    return units


def _split_sentences_exact(text: str, base_offset: int) -> list[tuple[int, int]]:
    sentences: list[tuple[int, int]] = []
    pos = 0
    for match in _SENTENCE_END_RE.finditer(text):
        raw = text[pos : match.end()]
        stripped_left = raw.lstrip()
        lead_ws = len(raw) - len(stripped_left)
        trimmed = stripped_left.rstrip()
        if trimmed:
            s_start = base_offset + pos + lead_ws
            s_end = s_start + len(trimmed)
            sentences.append((s_start, s_end))
        pos = match.end()

    if pos < len(text):
        raw = text[pos:]
        stripped_left = raw.lstrip()
        lead_ws = len(raw) - len(stripped_left)
        trimmed = stripped_left.rstrip()
        if trimmed:
            s_start = base_offset + pos + lead_ws
            s_end = s_start + len(trimmed)
            sentences.append((s_start, s_end))

    return sentences


def _split_lines_exact(text: str, base_offset: int) -> list[_SpanUnit]:
    units: list[_SpanUnit] = []
    offset = 0
    for line in text.splitlines(keepends=True):
        stripped = line.rstrip("\r\n")
        if stripped.strip():
            lead = len(stripped) - len(stripped.lstrip())
            trimmed = stripped.strip()
            units.append(
                _SpanUnit(
                    start=base_offset + offset + lead,
                    end=base_offset + offset + lead + len(trimmed),
                    is_heading=False,
                    is_marker=False,
                )
            )
        offset += len(line)
    return units


def _tokenize_markdown_units(markdown: str) -> list[_SpanUnit]:
    """Split Markdown into atomic spans (headings, markers, paragraphs, or sentences)."""
    block_spans: list[tuple[int, int]] = []
    pos = 0
    for match in _BLANK_SPLIT_RE.finditer(markdown):
        raw = markdown[pos : match.start()]
        if raw.strip():
            lead = len(raw) - len(raw.lstrip())
            trimmed = raw.strip()
            block_spans.append((pos + lead, pos + lead + len(trimmed)))
        pos = match.end()

    if pos < len(markdown):
        raw = markdown[pos:]
        if raw.strip():
            lead = len(raw) - len(raw.lstrip())
            trimmed = raw.strip()
            block_spans.append((pos + lead, pos + lead + len(trimmed)))

    units: list[_SpanUnit] = []
    for start, end in block_spans:
        block = markdown[start:end]
        if _EXACT_PAGE_MARKER_RE.match(block):
            units.append(_SpanUnit(start=start, end=end, is_heading=False, is_marker=True))
            continue

        if "\n" not in block and _HEADING_LINE_RE.match(block):
            units.append(_SpanUnit(start=start, end=end, is_heading=True, is_marker=False))
            continue

        if _count_words(block) <= MAX_CHUNK_WORDS:
            units.append(_SpanUnit(start=start, end=end, is_heading=False, is_marker=False))
            continue

        # Block exceeds 500 words: split Markdown tables by line, prose by sentence.
        lines = block.splitlines()
        if len(lines) >= 2 and all(line.lstrip().startswith("|") for line in lines):
            for line_unit in _split_lines_exact(block, start):
                line_text = markdown[line_unit.start : line_unit.end]
                if _count_words(line_text) <= MAX_CHUNK_WORDS:
                    units.append(line_unit)
                else:
                    units.extend(_split_words_exact(line_text, line_unit.start, 400))
            continue

        sentences = _split_sentences_exact(block, start)
        if not sentences:
            units.extend(_split_words_exact(block, start, 400))
            continue

        for s_start, s_end in sentences:
            sent_text = markdown[s_start:s_end]
            if _count_words(sent_text) <= MAX_CHUNK_WORDS:
                units.append(_SpanUnit(start=s_start, end=s_end, is_heading=False, is_marker=False))
            else:
                units.extend(_split_words_exact(sent_text, s_start, 400))

    return units


def _find_last_sentence_start(markdown: str, chunk_units: list[_SpanUnit]) -> int | None:
    """Locate the start offset of the last prose sentence in a closed chunk for overlap."""
    for unit in reversed(chunk_units):
        if unit.is_heading or unit.is_marker:
            continue
        text = markdown[unit.start : unit.end]
        if text == IMAGE_MARKER:
            continue
        # Avoid overlapping raw Markdown table lines.
        if text.lstrip().startswith("|"):
            return None
        sentences = _split_sentences_exact(text, unit.start)
        if sentences:
            return sentences[-1][0]
        return unit.start
    return None


def _page_markers_index(markdown: str) -> list[tuple[int, int]]:
    return [(m.start(), int(m.group(1))) for m in _PAGE_MARKER_RE.finditer(markdown)]


def _resolve_pdf_page_range(
    markers: list[tuple[int, int]],
    char_start: int,
    char_end: int,
) -> tuple[int, int]:
    if not markers:
        return 1, 1

    page_from = markers[0][1]
    for pos, page_num in markers:
        if pos <= char_start:
            page_from = page_num
        else:
            break

    page_to = page_from
    for pos, page_num in markers:
        if pos < char_end:
            page_to = page_num
        else:
            break

    return page_from, max(page_from, page_to)


def _resolve_section_heading(outline: list[OutlineItem], body_start: int) -> str:
    heading = ""
    for item in outline:
        if item["char_start"] <= body_start:
            heading = item["title"]
        else:
            break
    return heading


def _chunk_text_document(doc: ParsedDocument) -> list[ChunkDraft]:
    markdown = doc.markdown
    units = _tokenize_markdown_units(markdown)
    if not units:
        return []

    outline = doc.outline if doc.format != "pdf" else extract_markdown_outline(markdown)
    page_markers = _page_markers_index(markdown) if doc.format == "pdf" else []

    raw_chunks: list[tuple[int, int, int]] = []  # (char_start, char_end, body_start)

    cur_units: list[_SpanUnit] = []
    cur_start: int = 0
    pending_overlap_start: int | None = None

    idx = 0
    while idx < len(units):
        unit = units[idx]

        if not cur_units:
            cur_start = unit.start
            if pending_overlap_start is not None and pending_overlap_start < unit.start:
                overlap_slice = markdown[pending_overlap_start : unit.end]
                overlap_only = markdown[pending_overlap_start : unit.start]
                if (
                    _count_words(overlap_only) <= MAX_OVERLAP_WORDS
                    and _count_words(overlap_slice) <= MAX_CHUNK_WORDS
                ):
                    cur_start = pending_overlap_start
            cur_units = [unit]
            pending_overlap_start = None
            idx += 1
            continue

        cur_end = cur_units[-1].end
        cur_words = _count_words(markdown[cur_start:cur_end])
        combined_words = _count_words(markdown[cur_start : unit.end])

        # Prefer breaking cleanly before a new heading once minimum size is met.
        should_break_at_heading = unit.is_heading and cur_words >= MIN_CHUNK_WORDS
        exceeds_max = combined_words > MAX_CHUNK_WORDS

        if not should_break_at_heading and not exceeds_max:
            cur_units.append(unit)
            idx += 1
            continue

        # If current chunk only has markers/headings plus overlap and adding the next unit
        # would exceed MAX_CHUNK_WORDS, drop the overlap instead of emitting an overlap-only chunk.
        if (
            exceeds_max
            and cur_start < cur_units[0].start
            and all(u.is_heading or u.is_marker for u in cur_units)
        ):
            cur_start = cur_units[0].start
            combined_words = _count_words(markdown[cur_start : unit.end])
            exceeds_max = combined_words > MAX_CHUNK_WORDS
            if not should_break_at_heading and not exceeds_max:
                cur_units.append(unit)
                idx += 1
                continue

        # Avoid ending a chunk with orphaned trailing headings or page markers.
        requeued = 0
        while (
            len(cur_units) > 1
            and (cur_units[-1].is_heading or cur_units[-1].is_marker)
            and any(not u.is_heading and not u.is_marker for u in cur_units[:-1])
        ):
            cur_units.pop()
            requeued += 1

        closed_start = cur_start
        closed_end = cur_units[-1].end
        closed_body_start = cur_units[0].start
        raw_chunks.append((closed_start, closed_end, closed_body_start))

        last_sent_start = _find_last_sentence_start(markdown, cur_units)
        if last_sent_start is not None and last_sent_start > closed_start:
            pending_overlap_start = last_sent_start
        else:
            pending_overlap_start = None

        cur_units = []
        idx -= requeued

    if cur_units:
        raw_chunks.append((cur_start, cur_units[-1].end, cur_units[0].start))

    drafts: list[ChunkDraft] = []
    for position, (char_start, char_end, body_start) in enumerate(raw_chunks):
        content = markdown[char_start:char_end]
        locator: dict[str, Any]
        if doc.format == "pdf":
            page_from, page_to = _resolve_pdf_page_range(page_markers, char_start, char_end)
            locator = {
                "kind": "pdf",
                "page_from": page_from,
                "page_to": page_to,
                "char_start": char_start,
                "char_end": char_end,
            }
        else:
            heading = _resolve_section_heading(outline, body_start)
            locator = {
                "kind": "section",
                "heading": heading,
                "char_start": char_start,
                "char_end": char_end,
            }
        drafts.append(ChunkDraft(position=position, content=content, locator=locator))

    return drafts


def _infer_tables_from_markdown(doc: ParsedDocument) -> tuple[TableMeta, ...]:
    """Fallback table extractor if ParsedDocument was constructed manually without TableMeta."""
    parsed = parse_markdown_tables(doc.markdown)
    tables: list[TableMeta] = []
    for mt in parsed:
        is_sheet = doc.format in ("xlsx", "xls")
        sheet_name = mt.sheet_name if is_sheet else None
        section_heading = f"## Лист: {sheet_name}" if sheet_name else None
        header_line = "| " + " | ".join(mt.headers) + " |"
        sep_line = "| " + " | ".join("---" for _ in mt.headers) + " |"
        row_metas = tuple(
            TableRowMeta(
                row_num=row_num,
                char_start=span[0],
                char_end=span[1],
                values=vals,
            )
            for (row_num, vals), span in zip(mt.rows, mt.row_char_spans, strict=False)
        )
        tables.append(
            TableMeta(
                kind="sheet" if is_sheet else "csv",
                sheet_name=sheet_name,
                section_heading=section_heading,
                header_line=header_line,
                separator_line=sep_line,
                col_start=1,
                col_end=max(len(mt.headers), 1),
                header_row_num=1,
                section_char_start=mt.section_char_start,
                header_char_end=mt.header_char_end,
                data_rows=row_metas,
                headers=mt.headers,
                caption=mt.caption,
            )
        )
    return tuple(tables)


def _balanced_table_slices(total_rows: int) -> list[tuple[int, int]]:
    """Split table data rows into balanced slices of 20-50 rows (or 1 slice if <= 50)."""
    if total_rows <= MAX_TABLE_CHUNK_ROWS:
        return [(0, total_rows)]

    num_chunks = math.ceil(total_rows / TARGET_TABLE_CHUNK_ROWS)
    base_size, remainder = divmod(total_rows, num_chunks)
    slices: list[tuple[int, int]] = []
    cursor = 0
    for idx in range(num_chunks):
        size = base_size + (1 if idx < remainder else 0)
        slices.append((cursor, cursor + size))
        cursor += size
    return slices


def _chunk_tabular_document(doc: ParsedDocument) -> list[ChunkDraft]:
    """Chunk XLSX/XLS/CSV tables into 20-50 row groups with headers and self-contained rows.

    Each chunk starts with the sheet/table header (column list + optional caption), followed by
    self-contained row records:
        ``Строка N | Лист: …; Столбец1: значение; Столбец2: значение …``
    Meanwhile, ``locator["char_start"]`` and ``locator["char_end"]`` point to the exact matching
    rows in ``doc.markdown`` so opening a citation highlights the source table in the Viewer.
    """
    tables = doc.tables if doc.tables else _infer_tables_from_markdown(doc)
    if not tables:
        return _chunk_text_document(doc)

    drafts: list[ChunkDraft] = []
    position = 0

    for table in tables:
        headers = table.headers
        if not headers:
            raw_cells = [c.strip() for c in table.header_line.strip().strip("|").split("|")]
            headers = tuple(raw_cells)

        prefix_lines: list[str] = []
        if table.section_heading is not None:
            prefix_lines.append(table.section_heading)
        if table.caption:
            prefix_lines.append(table.caption)
        prefix_lines.append("Столбцы: " + " | ".join(headers))
        prefix = "\n".join(prefix_lines)

        col_start_letter = _col_index_to_letter(table.col_start)
        col_end_letter = _col_index_to_letter(table.col_end)

        if not table.data_rows:
            char_start = table.section_char_start
            char_end = table.header_char_end
            locator: dict[str, Any]
            if table.kind == "sheet":
                cell_range = (
                    f"{col_start_letter}{table.header_row_num}"
                    f":{col_end_letter}{table.header_row_num}"
                )
                locator = {
                    "kind": "sheet",
                    "sheet": table.sheet_name or "",
                    "range": cell_range,
                    "row_from": table.header_row_num,
                    "row_to": table.header_row_num,
                    "char_start": char_start,
                    "char_end": char_end,
                }
            else:
                locator = {
                    "kind": "rows",
                    "row_from": table.header_row_num,
                    "row_to": table.header_row_num,
                    "char_start": char_start,
                    "char_end": char_end,
                }
            drafts.append(ChunkDraft(position=position, content=prefix, locator=locator))
            position += 1
            continue

        for slice_idx, (start_i, end_i) in enumerate(_balanced_table_slices(len(table.data_rows))):
            rows_slice = table.data_rows[start_i:end_i]
            rows_char_start = rows_slice[0].char_start
            rows_char_end = rows_slice[-1].char_end

            record_lines = [
                format_self_contained_row(
                    row_num=r.row_num,
                    headers=headers,
                    values=r.values,
                    sheet_name=table.sheet_name,
                )
                for r in rows_slice
            ]
            content = f"{prefix}\n\n" + "\n".join(record_lines)

            char_start = table.section_char_start if slice_idx == 0 else rows_char_start
            char_end = rows_char_end

            first_row_num = table.header_row_num if slice_idx == 0 else rows_slice[0].row_num
            last_row_num = rows_slice[-1].row_num

            if table.kind == "sheet":
                if table.transposed:
                    cell_range = (
                        f"{col_start_letter}{table.orig_row_start}"
                        f":{col_end_letter}{table.orig_row_end}"
                    )
                else:
                    cell_range = f"{col_start_letter}{first_row_num}:{col_end_letter}{last_row_num}"
                locator = {
                    "kind": "sheet",
                    "sheet": table.sheet_name or "",
                    "range": cell_range,
                    "row_from": rows_slice[0].row_num,
                    "row_to": rows_slice[-1].row_num,
                    "char_start": char_start,
                    "char_end": char_end,
                }
                if table.transposed:
                    locator["transposed"] = True
            else:
                locator = {
                    "kind": "rows",
                    "row_from": first_row_num,
                    "row_to": last_row_num,
                    "data_row_from": rows_slice[0].row_num,
                    "data_row_to": rows_slice[-1].row_num,
                    "char_start": char_start,
                    "char_end": char_end,
                }

            drafts.append(ChunkDraft(position=position, content=content, locator=locator))
            position += 1

    return drafts


def make_chunks(doc: ParsedDocument) -> list[ChunkDraft]:
    """Split a ParsedDocument into searchable ChunkDraft objects with exact locators."""
    if not doc.markdown.strip():
        return []
    if doc.format in ("xlsx", "xls", "csv"):
        return _chunk_tabular_document(doc)
    return _chunk_text_document(doc)
