import html
import re
from collections.abc import Sequence
from dataclasses import dataclass
from html.parser import HTMLParser
from typing import Any, Literal
from uuid import UUID

import nh3
from markdown_it import MarkdownIt
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.i18n import DEFAULT_LANG, t
from app.core.text_norm import normalize_identifier
from app.db.models.file import Chunk, File
from app.db.session import set_rls_user
from app.repositories.chunks import ChunkRepository
from app.repositories.file_contents import FileContentRepository
from app.repositories.files import FileRepository

LONG_DOCUMENT_THRESHOLD = 200_000
TARGET_PART_CHARS = 100_000
MAX_HIGHLIGHT_FRAGMENTS = 64

_HL_START_BASE = 0xE000
_HL_END_BASE = 0xE040
_ANCHOR_START = "\ue100"
_ANCHOR_END = "\ue101"

_RESERVED_PUA_RE = re.compile(r"[\uE000-\uE07F\uE100\uE101]")
_HL_MARKER_SPLIT_RE = re.compile(r"([\uE000-\uE07F])")
_ANCHOR_MARKER_RE = re.compile(r"\uE100(\d+)\uE101")
_PAGE_MARKER_RE = re.compile(r"<!-- page:(\d+) -->")
_HEADING_PREFIX_RE = re.compile(r"^(#{1,6}[ \t]+)")
_LIST_PREFIX_RE = re.compile(r"^([ \t]*(?:[-*+]|\d+\.)[ \t]+)")
_BLOCKQUOTE_PREFIX_RE = re.compile(r"^([ \t]*>[ \t]?)")
_TABLE_SEP_LINE_RE = re.compile(r"^\|(?:\s*:?-+:?\s*\|)+\s*$")
_TABLE_ROW_LINE_RE = re.compile(r"^\|.*\|\s*$")
_SHEET_HEADING_PREFIX = "Лист: "
_IMAGE_PARAGRAPH_RE = re.compile(
    r"<p>(?:<mark\b[^>]*>)?<em>(?:<mark\b[^>]*>)?Изображение(?:</mark>)?</em>(?:</mark>)?</p>"
)

_ALLOWED_TAGS: set[str] = {
    "p",
    "br",
    "h1",
    "h2",
    "h3",
    "h4",
    "h5",
    "h6",
    "ul",
    "ol",
    "li",
    "blockquote",
    "pre",
    "code",
    "em",
    "strong",
    "hr",
    "a",
    "table",
    "thead",
    "tbody",
    "tr",
    "th",
    "td",
}
_ALLOWED_ATTRIBUTES: dict[str, set[str]] = {
    "a": {"href", "title"},
}
_ALLOWED_URL_SCHEMES: set[str] = {"http", "https"}
_VOID_TAGS: frozenset[str] = frozenset({"br", "hr"})
_NO_MARK_CONTAINER_TAGS: frozenset[str] = frozenset({"table", "thead", "tbody", "tr", "ul", "ol"})
_OUTLINE_HEADING_TAGS: frozenset[str] = frozenset({"h1", "h2", "h3"})

_file_repo = FileRepository()
_content_repo = FileContentRepository()
_chunk_repo = ChunkRepository()


class ViewerNotFoundError(Exception):
    pass


class ViewerFileNotReadyError(Exception):
    pass


@dataclass(frozen=True, slots=True)
class HighlightSpan:
    index: int
    char_start: int
    char_end: int


@dataclass(frozen=True, slots=True)
class DocumentPart:
    index: int
    char_start: int
    char_end: int
    page_from: int | None
    page_to: int | None
    table_header_prefix: str | None = None


@dataclass(frozen=True, slots=True)
class ViewerOutlineItem:
    index: int
    level: int
    title: str
    anchor_id: str
    part: int
    page_num: int | None = None
    sheet_name: str | None = None


@dataclass(frozen=True, slots=True)
class ViewerFragment:
    index: int
    chunk_id: str
    part: int
    page_from: int | None = None
    page_to: int | None = None
    sheet: str | None = None


@dataclass(frozen=True, slots=True)
class RenderedPart:
    part: int
    total_parts: int
    html: str
    page_from: int | None
    page_to: int | None


@dataclass(frozen=True, slots=True)
class ViewerDocument:
    file: File
    total_pages: int | None
    initial_page: int | None
    initial_sheet: str | None
    total_parts: int
    initial_part: int
    initial_html: str
    outline: list[ViewerOutlineItem]
    fragments: list[ViewerFragment]
    chunk_ids: list[str]
    is_updating: bool


def _create_markdown_renderer() -> MarkdownIt:
    return MarkdownIt("commonmark", {"html": False}).enable("table")


def sanitize_html(raw_html: str) -> str:
    """Clean rendered HTML with strict allowlist and safe external links."""
    return nh3.clean(
        raw_html,
        tags=_ALLOWED_TAGS,
        attributes=_ALLOWED_ATTRIBUTES,
        url_schemes=_ALLOWED_URL_SCHEMES,
        link_rel="noopener noreferrer nofollow",
        set_tag_attribute_values={"a": {"target": "_blank"}},
        strip_comments=True,
    )


def _neutralize_reserved_pua(text: str) -> str:
    """Replace reserved PUA marker chars 1-to-1 with spaces to preserve char offsets."""
    return _RESERVED_PUA_RE.sub(" ", text)


def _strip_all_markers(text: str) -> str:
    return _RESERVED_PUA_RE.sub("", text)


def _adjust_start_offset(text: str, pos: int) -> int:
    """Advance highlight start past Markdown block/table prefixes so syntax stays intact."""
    length = len(text)
    if pos >= length:
        return length

    while pos < length and text[pos] == "\n":
        pos += 1
    if pos >= length:
        return length

    line_start = text.rfind("\n", 0, pos) + 1
    line_end = text.find("\n", line_start)
    if line_end == -1:
        line_end = length
    line = text[line_start:line_end]

    # Skip table separator lines (e.g. "| --- | --- |") entirely.
    if _TABLE_SEP_LINE_RE.match(line):
        next_pos = line_end + 1 if line_end < length else length
        return _adjust_start_offset(text, next_pos)

    if _TABLE_ROW_LINE_RE.match(line):
        offset_in_line = pos - line_start
        if offset_in_line <= 1:
            after_pipe = line_start + 1
            if after_pipe < line_end and text[after_pipe] == " ":
                after_pipe += 1
            return min(after_pipe, line_end)
        return pos

    for pattern in (_HEADING_PREFIX_RE, _LIST_PREFIX_RE, _BLOCKQUOTE_PREFIX_RE):
        match = pattern.match(line)
        if match:
            prefix_end = line_start + match.end()
            if pos < prefix_end:
                return prefix_end
            break

    return pos


def _adjust_end_offset(text: str, pos: int) -> int:
    """Pull highlight end inside trailing Markdown table pipes and before separator lines."""
    if pos <= 0:
        return 0
    length = len(text)
    pos = min(pos, length)

    while pos > 0 and text[pos - 1] == "\n":
        pos -= 1
    if pos <= 0:
        return 0

    line_start = text.rfind("\n", 0, pos - 1) + 1
    line_end = text.find("\n", line_start)
    if line_end == -1:
        line_end = length
    line = text[line_start:line_end]

    if _TABLE_SEP_LINE_RE.match(line):
        return _adjust_end_offset(text, line_start)

    if _TABLE_ROW_LINE_RE.match(line):
        stripped_end = line_end
        while stripped_end > line_start and text[stripped_end - 1] in (" ", "\t"):
            stripped_end -= 1
        if stripped_end > line_start and text[stripped_end - 1] == "|":
            before_pipe = stripped_end - 1
            while before_pipe > line_start and text[before_pipe - 1] in (" ", "\t"):
                before_pipe -= 1
            if pos > before_pipe:
                return before_pipe

    return pos


def _inject_markers(
    text: str,
    base_offset: int,
    highlights: Sequence[HighlightSpan],
    heading_anchors: Sequence[tuple[int, int]] = (),
) -> str:
    """Insert PUA start/end markers and heading anchor markers into a Markdown slice."""
    length = len(text)
    if length == 0:
        return text

    # (local_pos, priority, marker_str)
    # Priority order at identical offsets: 0=anchor, 1=end, 2=start.
    insertions: list[tuple[int, int, str]] = []

    for outline_idx, global_char_start in heading_anchors:
        local_pos = global_char_start - base_offset
        if 0 <= local_pos < length:
            line_end = text.find("\n", local_pos)
            if line_end == -1:
                line_end = length
            line = text[local_pos:line_end]
            match = _HEADING_PREFIX_RE.match(line)
            if match:
                anchor_pos = local_pos + match.end()
                insertions.append((anchor_pos, 0, f"{_ANCHOR_START}{outline_idx}{_ANCHOR_END}"))

    for span in highlights:
        if span.index < 0 or span.index >= MAX_HIGHLIGHT_FRAGMENTS:
            continue
        local_start = max(0, span.char_start - base_offset)
        local_end = min(length, span.char_end - base_offset)
        if local_start >= local_end:
            continue

        adj_start = _adjust_start_offset(text, local_start)
        adj_end = _adjust_end_offset(text, local_end)
        if adj_start >= adj_end:
            continue

        start_char = chr(_HL_START_BASE + span.index)
        end_char = chr(_HL_END_BASE + span.index)
        insertions.append((adj_start, 2, start_char))
        insertions.append((adj_end, 1, end_char))

    if not insertions:
        return text

    insertions.sort(key=lambda item: (item[0], item[1]))

    out: list[str] = []
    cursor = 0
    for pos, _, marker in insertions:
        if pos > cursor:
            out.append(text[cursor:pos])
            cursor = pos
        out.append(marker)
    if cursor < length:
        out.append(text[cursor:])
    return "".join(out)


def _format_attrs(attrs: list[tuple[str, str | None]]) -> str:
    parts: list[str] = []
    for name, value in attrs:
        if value is None:
            parts.append(name)
        else:
            escaped = html.escape(value, quote=True)
            parts.append(f'{name}="{escaped}"')
    return (" " + " ".join(parts)) if parts else ""


class _ViewerHTMLProcessor(HTMLParser):
    """Post-process nh3-cleaned HTML: apply <mark class='hl'>, heading IDs, table wrappers."""

    def __init__(self, *, table_aria_label: str) -> None:
        super().__init__(convert_charrefs=True)
        self._table_aria_label = table_aria_label
        self._out: list[str] = []
        self._active_hl: list[int] = []
        self._tag_stack: list[str] = []
        self._pending_heading: tuple[str, list[tuple[str, str | None]]] | None = None

    def _flush_pending_heading(
        self,
        *,
        anchor_id: str | None = None,
        sheet_name: str | None = None,
    ) -> None:
        if self._pending_heading is None:
            return
        tag, attrs = self._pending_heading
        self._pending_heading = None
        output_tag = "h2" if tag == "h1" else tag
        final_attrs = list(attrs)
        if tag == "h1":
            final_attrs.append(("class", "doc-h1"))
        if anchor_id is not None:
            final_attrs.append(("id", anchor_id))
        if sheet_name is not None:
            final_attrs.append(("data-sheet", sheet_name))
        self._out.append(f"<{output_tag}{_format_attrs(final_attrs)}>")

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._flush_pending_heading()

        if tag == "a":
            has_href = any(k == "href" and v for k, v in attrs)
            if not has_href:
                self._tag_stack.append("a_unwrapped")
                return

        if tag == "table":
            aria = html.escape(self._table_aria_label, quote=True)
            self._out.append(
                f'<div class="doc-table-wrap" tabindex="0" role="region" aria-label="{aria}">'
            )

        if tag in _OUTLINE_HEADING_TAGS:
            self._tag_stack.append(tag)
            self._pending_heading = (tag, attrs)
            return

        if tag not in _VOID_TAGS:
            self._tag_stack.append(tag)
        self._out.append(f"<{tag}{_format_attrs(attrs)}>")

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._flush_pending_heading()
        self._out.append(f"<{tag}{_format_attrs(attrs)}>")

    def handle_endtag(self, tag: str) -> None:
        self._flush_pending_heading()
        if tag in _VOID_TAGS:
            return
        if self._tag_stack and self._tag_stack[-1] == "a_unwrapped" and tag == "a":
            self._tag_stack.pop()
            return
        if self._tag_stack:
            self._tag_stack.pop()
        output_tag = "h2" if tag == "h1" else tag
        self._out.append(f"</{output_tag}>")
        if tag == "table":
            self._out.append("</div>")

    def handle_data(self, data: str) -> None:
        text = data
        if self._pending_heading is not None:
            anchor_id: str | None = None
            match = _ANCHOR_MARKER_RE.search(text)
            if match:
                anchor_id = f"outline-{match.group(1)}"
                text = _ANCHOR_MARKER_RE.sub("", text)
            clean_heading = _strip_all_markers(text).strip()
            sheet_name: str | None = None
            if clean_heading.startswith(_SHEET_HEADING_PREFIX):
                extracted = clean_heading[len(_SHEET_HEADING_PREFIX) :].strip()
                if extracted:
                    sheet_name = extracted
            self._flush_pending_heading(anchor_id=anchor_id, sheet_name=sheet_name)
        elif _ANCHOR_START in text:
            text = _ANCHOR_MARKER_RE.sub("", text)

        parent_tag = self._tag_stack[-1] if self._tag_stack else ""
        can_mark = parent_tag not in _NO_MARK_CONTAINER_TAGS

        for piece in _HL_MARKER_SPLIT_RE.split(text):
            if not piece:
                continue
            if len(piece) == 1:
                code = ord(piece)
                if _HL_START_BASE <= code < _HL_START_BASE + MAX_HIGHLIGHT_FRAGMENTS:
                    idx = code - _HL_START_BASE
                    if idx not in self._active_hl:
                        self._active_hl.append(idx)
                    continue
                if _HL_END_BASE <= code < _HL_END_BASE + MAX_HIGHLIGHT_FRAGMENTS:
                    idx = code - _HL_END_BASE
                    if idx in self._active_hl:
                        self._active_hl.remove(idx)
                    continue

            escaped = html.escape(piece, quote=False)
            if self._active_hl and can_mark and piece.strip() != "":
                primary = self._active_hl[0]
                indices = " ".join(str(i) for i in self._active_hl)
                self._out.append(
                    f'<mark class="hl" data-hl-idx="{primary}" data-hl-indices="{indices}">'
                    f"{escaped}</mark>"
                )
            else:
                self._out.append(escaped)

    def get_html(self) -> str:
        self._flush_pending_heading()
        return _strip_all_markers("".join(self._out))


def _render_markdown_block(
    md_renderer: MarkdownIt,
    markdown_slice: str,
    *,
    base_offset: int,
    highlights: Sequence[HighlightSpan],
    heading_anchors: Sequence[tuple[int, int]],
    lang: str,
) -> str:
    safe_src = _neutralize_reserved_pua(markdown_slice)
    marked_md = _inject_markers(safe_src, base_offset, highlights, heading_anchors)
    raw_html = md_renderer.render(marked_md)
    cleaned_html = sanitize_html(raw_html)

    processor = _ViewerHTMLProcessor(table_aria_label=t("viewer.table_aria", lang))
    processor.feed(cleaned_html)
    processor.close()
    processed_html = processor.get_html()

    image_label = html.escape(t("viewer.image_placeholder", lang), quote=False)
    return _IMAGE_PARAGRAPH_RE.sub(f'<div class="doc-img">{image_label}</div>', processed_html)


@dataclass(frozen=True, slots=True)
class _PageSegment:
    page_num: int
    marker_start: int
    body_start: int
    body_end: int


def _extract_page_segments(markdown: str) -> list[_PageSegment]:
    matches = list(_PAGE_MARKER_RE.finditer(markdown))
    if not matches:
        return []
    segments: list[_PageSegment] = []
    for idx, match in enumerate(matches):
        page_num = int(match.group(1))
        body_start = match.end()
        body_end = matches[idx + 1].start() if idx + 1 < len(matches) else len(markdown)
        segments.append(
            _PageSegment(
                page_num=page_num,
                marker_start=match.start(),
                body_start=body_start,
                body_end=body_end,
            )
        )
    return segments


def _split_large_range(
    markdown: str,
    range_start: int,
    range_end: int,
    target_chars: int,
) -> list[tuple[int, int, str | None]]:
    """Sub-split an oversized range along paragraph or line boundaries, preserving table headers."""
    slices: list[tuple[int, int, str | None]] = []
    pos = range_start
    active_table_header: str | None = None

    while pos < range_end:
        if range_end - pos <= target_chars:
            slices.append((pos, range_end, active_table_header))
            break

        ideal_end = pos + target_chars
        # Prefer blank-line boundary first, then single newline.
        split_at = markdown.rfind("\n\n", pos, ideal_end)
        if split_at > pos:
            next_pos = split_at + 2
            slice_end = split_at
        else:
            split_nl = markdown.rfind("\n", pos, ideal_end)
            if split_nl > pos:
                next_pos = split_nl + 1
                slice_end = split_nl
            else:
                next_pos = ideal_end
                slice_end = ideal_end

        slices.append((pos, slice_end, active_table_header))

        # Check if next_pos continues inside a Markdown table.
        next_line_end = markdown.find("\n", next_pos, range_end)
        if next_line_end == -1:
            next_line_end = range_end
        next_line = markdown[next_pos:next_line_end]
        if _TABLE_ROW_LINE_RE.match(next_line) and not _TABLE_SEP_LINE_RE.match(next_line):
            active_table_header = _find_table_header_before(markdown, range_start, next_pos)
        else:
            active_table_header = None

        pos = next_pos

    return slices


def _find_table_header_before(markdown: str, bound_start: int, pos: int) -> str | None:
    """Locate the header + separator lines of the Markdown table containing `pos`."""
    cursor = pos
    while cursor > bound_start:
        prev_nl = markdown.rfind("\n", bound_start, cursor - 1)
        line_start = prev_nl + 1 if prev_nl != -1 else bound_start
        line_end = markdown.find("\n", line_start, pos)
        if line_end == -1:
            line_end = pos
        line = markdown[line_start:line_end]
        if _TABLE_SEP_LINE_RE.match(line):
            header_prev_nl = markdown.rfind("\n", bound_start, line_start - 1)
            header_start = header_prev_nl + 1 if header_prev_nl != -1 else bound_start
            header_line = markdown[header_start : line_start - 1]
            if _TABLE_ROW_LINE_RE.match(header_line):
                return f"{header_line}\n{line}\n"
            return None
        if not _TABLE_ROW_LINE_RE.match(line):
            return None
        cursor = line_start
    return None


def split_document_into_parts(
    markdown: str,
    outline: Sequence[dict[str, Any]],
    *,
    threshold: int = LONG_DOCUMENT_THRESHOLD,
    target_chars: int = TARGET_PART_CHARS,
) -> list[DocumentPart]:
    """Split a long document (> threshold) into logical parts by pages, sections, or lines."""
    total_len = len(markdown)
    page_segments = _extract_page_segments(markdown)

    if total_len <= threshold:
        page_from = page_segments[0].page_num if page_segments else None
        page_to = page_segments[-1].page_num if page_segments else None
        return [
            DocumentPart(
                index=0,
                char_start=0,
                char_end=total_len,
                page_from=page_from,
                page_to=page_to,
            )
        ]

    parts: list[DocumentPart] = []

    if page_segments:
        cur_start = page_segments[0].marker_start
        cur_page_from = page_segments[0].page_num
        cur_page_to = page_segments[0].page_num
        cur_end = page_segments[0].body_end

        for seg in page_segments[1:]:
            if (cur_end - cur_start) >= target_chars:
                parts.append(
                    DocumentPart(
                        index=len(parts),
                        char_start=cur_start,
                        char_end=cur_end,
                        page_from=cur_page_from,
                        page_to=cur_page_to,
                    )
                )
                cur_start = seg.marker_start
                cur_page_from = seg.page_num
            cur_page_to = seg.page_num
            cur_end = seg.body_end

        parts.append(
            DocumentPart(
                index=len(parts),
                char_start=cur_start,
                char_end=total_len,
                page_from=cur_page_from,
                page_to=cur_page_to,
            )
        )
        return parts

    # Group by outline headings if available.
    heading_starts = sorted(
        {
            int(item["char_start"])
            for item in outline
            if isinstance(item.get("char_start"), int) and 0 <= int(item["char_start"]) < total_len
        }
    )

    raw_ranges: list[tuple[int, int]] = []
    if heading_starts:
        if heading_starts[0] > 0:
            raw_ranges.append((0, heading_starts[0]))
        for idx, start in enumerate(heading_starts):
            end = heading_starts[idx + 1] if idx + 1 < len(heading_starts) else total_len
            if end > start:
                raw_ranges.append((start, end))
    else:
        raw_ranges.append((0, total_len))

    grouped: list[tuple[int, int, str | None]] = []
    cur_s: int | None = None
    cur_e: int = 0

    for sec_s, sec_e in raw_ranges:
        sec_len = sec_e - sec_s
        if sec_len > int(target_chars * 1.5):
            if cur_s is not None:
                grouped.append((cur_s, cur_e, None))
                cur_s = None
            grouped.extend(_split_large_range(markdown, sec_s, sec_e, target_chars))
            continue

        if cur_s is None:
            cur_s = sec_s
            cur_e = sec_e
        elif (cur_e - cur_s) + sec_len > target_chars:
            grouped.append((cur_s, cur_e, None))
            cur_s = sec_s
            cur_e = sec_e
        else:
            cur_e = sec_e

    if cur_s is not None:
        grouped.append((cur_s, cur_e, None))

    for idx, (s, e, tbl_prefix) in enumerate(grouped):
        parts.append(
            DocumentPart(
                index=idx,
                char_start=s,
                char_end=e,
                page_from=None,
                page_to=None,
                table_header_prefix=tbl_prefix,
            )
        )
    return parts


def _part_index_for_offset(parts: Sequence[DocumentPart], char_offset: int) -> int:
    for part in parts:
        if part.char_start <= char_offset < part.char_end:
            return part.index
    return max(0, len(parts) - 1)


def _heading_anchors_in_range(
    outline: Sequence[dict[str, Any]],
    page_marker_positions: set[int],
    start: int,
    end: int,
) -> list[tuple[int, int]]:
    anchors: list[tuple[int, int]] = []
    for idx, item in enumerate(outline):
        pos = item.get("char_start")
        if isinstance(pos, int) and start <= pos < end and pos not in page_marker_positions:
            anchors.append((idx, pos))
    return anchors


def render_document_html(
    markdown: str,
    *,
    outline: Sequence[dict[str, Any]] = (),
    highlights: Sequence[HighlightSpan] = (),
    lang: str = DEFAULT_LANG,
    part: DocumentPart | None = None,
) -> str:
    """Render Markdown (full doc or single part) to safe HTML with pages and highlights."""
    md_renderer = _create_markdown_renderer()
    active_part = part or DocumentPart(
        index=0,
        char_start=0,
        char_end=len(markdown),
        page_from=None,
        page_to=None,
    )

    all_pages = _extract_page_segments(markdown)
    page_marker_positions = {seg.marker_start for seg in all_pages}
    part_pages = [
        seg
        for seg in all_pages
        if active_part.char_start <= seg.marker_start < active_part.char_end
    ]

    if part_pages:
        page_html_chunks: list[str] = []
        for seg in part_pages:
            body = markdown[seg.body_start : seg.body_end]
            anchors = _heading_anchors_in_range(
                outline,
                page_marker_positions,
                seg.body_start,
                seg.body_end,
            )
            inner_html = _render_markdown_block(
                md_renderer,
                body,
                base_offset=seg.body_start,
                highlights=highlights,
                heading_anchors=anchors,
                lang=lang,
            )
            divider_text = html.escape(
                t("viewer.page_divider", lang).format(page=seg.page_num),
                quote=False,
            )
            page_html_chunks.append(
                f'<section class="doc-page" data-page="{seg.page_num}" id="page-{seg.page_num}">'
                f'<div class="pg">{divider_text}</div>'
                f"{inner_html}"
                f"</section>"
            )
        return "".join(page_html_chunks)

    slice_md = markdown[active_part.char_start : active_part.char_end]
    prefix = active_part.table_header_prefix or ""
    anchors = _heading_anchors_in_range(
        outline,
        page_marker_positions,
        active_part.char_start,
        active_part.char_end,
    )

    if prefix:
        combined = prefix + slice_md
        shifted_base = active_part.char_start - len(prefix)
        return _render_markdown_block(
            md_renderer,
            combined,
            base_offset=shifted_base,
            highlights=highlights,
            heading_anchors=anchors,
            lang=lang,
        )

    return _render_markdown_block(
        md_renderer,
        slice_md,
        base_offset=active_part.char_start,
        highlights=highlights,
        heading_anchors=anchors,
        lang=lang,
    )


def _parse_chunk_uuids(raw_chunk_ids: Sequence[str]) -> list[UUID]:
    seen: set[UUID] = set()
    parsed: list[UUID] = []
    for raw in raw_chunk_ids:
        try:
            cid = UUID(raw)
        except ValueError:
            continue
        if cid in seen:
            continue
        seen.add(cid)
        parsed.append(cid)
        if len(parsed) >= MAX_HIGHLIGHT_FRAGMENTS:
            break
    return parsed


def _build_outline_items(
    markdown: str,
    outline: Sequence[dict[str, Any]],
    parts: Sequence[DocumentPart],
) -> list[ViewerOutlineItem]:
    pages_by_marker = {seg.marker_start: seg.page_num for seg in _extract_page_segments(markdown)}
    items: list[ViewerOutlineItem] = []

    for idx, raw in enumerate(outline):
        title = str(raw.get("title") or "").strip()
        if not title:
            continue
        level = int(raw.get("level") or 1)
        char_start = int(raw.get("char_start") or 0)
        part_idx = _part_index_for_offset(parts, char_start)

        page_num = pages_by_marker.get(char_start)
        sheet_name: str | None = None
        display_title = title
        if page_num is not None:
            anchor_id = f"page-{page_num}"
        else:
            anchor_id = f"outline-{idx}"
            if title.startswith(_SHEET_HEADING_PREFIX):
                extracted = title[len(_SHEET_HEADING_PREFIX) :].strip()
                if extracted:
                    sheet_name = extracted
                    display_title = extracted

        items.append(
            ViewerOutlineItem(
                index=idx,
                level=level,
                title=display_title,
                anchor_id=anchor_id,
                part=part_idx,
                page_num=page_num,
                sheet_name=sheet_name,
            )
        )
    return items


def _find_fallback_chunk_by_location(
    all_chunks: Sequence[Chunk],
    *,
    sheet: str | None = None,
    row: int | None = None,
) -> Chunk | None:
    if not all_chunks or (not sheet and row is None):
        return None
    norm_sheet = normalize_identifier(sheet) if sheet else None
    candidates: list[Chunk] = []
    for ch in all_chunks:
        loc = ch.locator if isinstance(ch.locator, dict) else {}
        loc_sheet = str(loc.get("sheet") or "").strip()
        if norm_sheet is not None:
            if loc_sheet and normalize_identifier(loc_sheet) == norm_sheet:
                candidates.append(ch)
        else:
            candidates.append(ch)
    pool = candidates or (list(all_chunks) if row is not None else [])
    if not pool:
        return None
    if row is None:
        return pool[0]

    best: Chunk | None = None
    best_dist: int | None = None
    for ch in pool:
        loc = ch.locator if isinstance(ch.locator, dict) else {}
        r_from = loc.get("data_row_from", loc.get("row_from"))
        r_to = loc.get("data_row_to", loc.get("row_to"))
        if isinstance(r_from, int) and isinstance(r_to, int):
            if r_from <= row <= r_to:
                return ch
            dist = min(abs(row - r_from), abs(row - r_to))
            if best_dist is None or dist < best_dist:
                best_dist = dist
                best = ch
    return best or pool[0]


class ViewerService:
    async def open_document(
        self,
        session: AsyncSession,
        user_id: UUID,
        file_id: UUID,
        *,
        raw_chunk_ids: Sequence[str] = (),
        fallback_sheet: str | None = None,
        fallback_row: int | None = None,
        opened_from: Literal["files", "chat"] = "files",
        lang: str = DEFAULT_LANG,
        part_threshold: int = LONG_DOCUMENT_THRESHOLD,
        target_part_chars: int = TARGET_PART_CHARS,
    ) -> ViewerDocument:
        await set_rls_user(session, user_id)
        file_row = await _file_repo.get_by_id(session, user_id, file_id)
        if file_row is None:
            raise ViewerNotFoundError

        if file_row.status != "ready":
            raise ViewerFileNotReadyError

        content = await _content_repo.get_by_file_id(session, user_id, file_id)
        if content is None:
            raise ViewerFileNotReadyError

        requested_uuids = _parse_chunk_uuids(raw_chunk_ids)
        db_chunks = await _chunk_repo.list_by_ids_for_file(
            session,
            user_id,
            file_id,
            requested_uuids,
        )

        # If a requested chunk UUID no longer exists (e.g. after table reprocessing),
        # fall back gracefully to the nearest sheet/row location or open the file cleanly.
        fallback_chunk: Chunk | None = None
        if not db_chunks and (fallback_sheet or fallback_row is not None):
            all_file_chunks = await _chunk_repo.list_by_file_id(session, user_id, file_id)
            fallback_chunk = _find_fallback_chunk_by_location(
                all_file_chunks,
                sheet=fallback_sheet,
                row=fallback_row,
            )

        updated_file = await _file_repo.mark_opened(
            session,
            user_id,
            file_id,
            opened_from=opened_from,
        )
        await session.commit()
        active_file = updated_file or file_row

        markdown = content.markdown
        outline_raw = content.outline if isinstance(content.outline, list) else []
        parts = split_document_into_parts(
            markdown,
            outline_raw,
            threshold=part_threshold,
            target_chars=target_part_chars,
        )

        chunks_by_id = {c.id: c for c in db_chunks}
        ordered_chunks = [chunks_by_id[cid] for cid in requested_uuids if cid in chunks_by_id]
        if not ordered_chunks and fallback_chunk is not None:
            ordered_chunks = [fallback_chunk]

        highlights: list[HighlightSpan] = []
        fragments: list[ViewerFragment] = []
        for chunk in ordered_chunks:
            loc = chunk.locator if isinstance(chunk.locator, dict) else {}
            c_start = loc.get("char_start")
            c_end = loc.get("char_end")
            if not isinstance(c_start, int) or not isinstance(c_end, int) or c_start >= c_end:
                continue
            hl_idx = len(highlights)
            highlights.append(HighlightSpan(index=hl_idx, char_start=c_start, char_end=c_end))
            part_idx = _part_index_for_offset(parts, c_start)
            p_from = loc.get("page_from") if isinstance(loc.get("page_from"), int) else None
            p_to = loc.get("page_to") if isinstance(loc.get("page_to"), int) else p_from
            sheet = str(loc["sheet"]).strip() if loc.get("sheet") else None
            fragments.append(
                ViewerFragment(
                    index=hl_idx,
                    chunk_id=str(chunk.id),
                    part=part_idx,
                    page_from=p_from,
                    page_to=p_to,
                    sheet=sheet,
                )
            )

        initial_part = fragments[0].part if fragments else 0
        initial_html = render_document_html(
            markdown,
            outline=outline_raw,
            highlights=highlights,
            lang=lang,
            part=parts[initial_part],
        )

        all_pages = _extract_page_segments(markdown)
        total_pages = len(all_pages) if all_pages else None
        initial_page: int | None = None
        if total_pages is not None:
            if fragments and fragments[0].page_from is not None:
                initial_page = fragments[0].page_from
            else:
                initial_page = parts[initial_part].page_from or all_pages[0].page_num

        outline_items = _build_outline_items(markdown, outline_raw, parts)
        initial_sheet: str | None = None
        if fragments and fragments[0].sheet:
            initial_sheet = fragments[0].sheet
        else:
            for item in outline_items:
                if item.sheet_name:
                    initial_sheet = item.sheet_name
                    break

        return ViewerDocument(
            file=active_file,
            total_pages=total_pages,
            initial_page=initial_page,
            initial_sheet=initial_sheet,
            total_parts=len(parts),
            initial_part=initial_part,
            initial_html=initial_html,
            outline=outline_items,
            fragments=fragments,
            chunk_ids=[f.chunk_id for f in fragments],
            is_updating=active_file.replace_status == "processing",
        )

    async def get_content_part(
        self,
        session: AsyncSession,
        user_id: UUID,
        file_id: UUID,
        *,
        part_index: int,
        raw_chunk_ids: Sequence[str] = (),
        lang: str = DEFAULT_LANG,
        part_threshold: int = LONG_DOCUMENT_THRESHOLD,
        target_part_chars: int = TARGET_PART_CHARS,
    ) -> RenderedPart:
        await set_rls_user(session, user_id)
        file_row = await _file_repo.get_by_id(session, user_id, file_id)
        if file_row is None or file_row.status != "ready":
            raise ViewerNotFoundError

        content = await _content_repo.get_by_file_id(session, user_id, file_id)
        if content is None:
            raise ViewerNotFoundError

        markdown = content.markdown
        outline_raw = content.outline if isinstance(content.outline, list) else []
        parts = split_document_into_parts(
            markdown,
            outline_raw,
            threshold=part_threshold,
            target_chars=target_part_chars,
        )
        if part_index < 0 or part_index >= len(parts):
            raise ViewerNotFoundError

        requested_uuids = _parse_chunk_uuids(raw_chunk_ids)
        db_chunks = await _chunk_repo.list_by_ids_for_file(
            session,
            user_id,
            file_id,
            requested_uuids,
        )
        chunks_by_id = {c.id: c for c in db_chunks}
        ordered_chunks = [chunks_by_id[cid] for cid in requested_uuids if cid in chunks_by_id]

        highlights: list[HighlightSpan] = []
        for chunk in ordered_chunks:
            loc = chunk.locator if isinstance(chunk.locator, dict) else {}
            c_start = loc.get("char_start")
            c_end = loc.get("char_end")
            if isinstance(c_start, int) and isinstance(c_end, int) and c_start < c_end:
                highlights.append(
                    HighlightSpan(index=len(highlights), char_start=c_start, char_end=c_end)
                )

        target_part = parts[part_index]
        rendered = render_document_html(
            markdown,
            outline=outline_raw,
            highlights=highlights,
            lang=lang,
            part=target_part,
        )
        return RenderedPart(
            part=part_index,
            total_parts=len(parts),
            html=rendered,
            page_from=target_part.page_from,
            page_to=target_part.page_to,
        )
