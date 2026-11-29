import math
import re
from dataclasses import dataclass
from typing import Any

from app.services.ingestion.parsers import _col_index_to_letter, extract_markdown_outline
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
TARGET_TABLE_CHUNK_ROWS = 45
MAX_TABLE_CHUNK_ROWS = 50

_PAGE_MARKER_RE = re.compile(r"<!-- page:(\d+) -->")
_EXACT_PAGE_MARKER_RE = re.compile(r"^<!-- page:\d+ -->$")
_HEADING_LINE_RE = re.compile(r"^#{1,3}\s+.+$")
_BLANK_SPLIT_RE = re.compile(r"(?:\n[ \t]*\n)+")
_SENTENCE_END_RE = re.compile(r'(?<=[.!?…])[»"\'\)\]]*(?:\s+|$)')
_WORD_RE = re.compile(r"\S+")
_SHEET_HEADING_RE = re.compile(r"^## Лист:\s*(.+)$")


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
    markdown = doc.markdown
    lines_with_offsets: list[tuple[int, int, str]] = []
    offset = 0
    for raw_line in markdown.splitlines(keepends=True):
        stripped = raw_line.rstrip("\r\n")
        lines_with_offsets.append((offset, offset + len(stripped), stripped))
        offset += len(raw_line)

    tables: list[TableMeta] = []
    i = 0
    n = len(lines_with_offsets)

    while i < n:
        line_start, _, line_text = lines_with_offsets[i]
        sheet_name: str | None = None
        section_heading: str | None = None
        section_char_start = line_start

        sheet_match = _SHEET_HEADING_RE.match(line_text)
        if sheet_match and doc.format in ("xlsx", "xls"):
            sheet_name = sheet_match.group(1).strip()
            section_heading = line_text
            i += 1
            while i < n and not lines_with_offsets[i][2].strip():
                i += 1
            if i >= n:
                break

        if i + 1 < n and lines_with_offsets[i][2].startswith("|"):
            header_start, _, header_line = lines_with_offsets[i]
            _, sep_end, sep_line = lines_with_offsets[i + 1]
            if not sep_line.startswith("|"):
                i += 1
                continue
            if section_heading is None:
                section_char_start = header_start

            col_count = max(header_line.count("|") - 1, 1)
            data_rows: list[TableRowMeta] = []
            j = i + 2
            row_num = 2
            while j < n and lines_with_offsets[j][2].startswith("|"):
                r_start, r_end, _ = lines_with_offsets[j]
                data_rows.append(TableRowMeta(row_num=row_num, char_start=r_start, char_end=r_end))
                row_num += 1
                j += 1

            tables.append(
                TableMeta(
                    kind="sheet" if doc.format in ("xlsx", "xls") else "csv",
                    sheet_name=sheet_name,
                    section_heading=section_heading,
                    header_line=header_line,
                    separator_line=sep_line,
                    col_start=1,
                    col_end=col_count,
                    header_row_num=1,
                    section_char_start=section_char_start,
                    header_char_end=sep_end,
                    data_rows=tuple(data_rows),
                )
            )
            i = j
        else:
            i += 1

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
    """Chunk XLSX/XLS/CSV tables into 20-50 row slices with repeated headers.

    char_start / char_end rule for Markdown highlighting:
    - For the first chunk of each table (slice_idx == 0), ``doc.markdown[char_start:char_end]``
      matches ``chunk.content`` verbatim (from section/table header through the slice's last row).
    - For subsequent chunks (slice_idx > 0), ``chunk.content`` prepends the repeated sheet heading
      (if any) and Markdown table header/separator lines so the chunk is self-contained, while
      ``char_start`` and ``char_end`` point strictly to that chunk's data rows in ``doc.markdown``.
      Thus ``doc.markdown[char_start:char_end]`` matches ``chunk.content`` after removing the
      repeated table header prefix.
    """
    tables = doc.tables if doc.tables else _infer_tables_from_markdown(doc)
    if not tables:
        return _chunk_text_document(doc)

    drafts: list[ChunkDraft] = []
    position = 0

    for table in tables:
        if table.section_heading is not None:
            prefix = f"{table.section_heading}\n\n{table.header_line}\n{table.separator_line}"
        else:
            prefix = f"{table.header_line}\n{table.separator_line}"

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
            rows_md = doc.markdown[rows_char_start:rows_char_end]

            content = f"{prefix}\n{rows_md}"
            char_start = table.section_char_start if slice_idx == 0 else rows_char_start
            char_end = rows_char_end

            first_row_num = table.header_row_num if slice_idx == 0 else rows_slice[0].row_num
            last_row_num = rows_slice[-1].row_num

            if table.kind == "sheet":
                cell_range = f"{col_start_letter}{first_row_num}:{col_end_letter}{last_row_num}"
                locator = {
                    "kind": "sheet",
                    "sheet": table.sheet_name or "",
                    "range": cell_range,
                    "char_start": char_start,
                    "char_end": char_end,
                }
            else:
                locator = {
                    "kind": "rows",
                    "row_from": first_row_num,
                    "row_to": last_row_num,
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
