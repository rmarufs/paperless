import html
import re
from collections.abc import Sequence
from html.parser import HTMLParser
from typing import Any

import nh3
from markdown_it import MarkdownIt

from app.core.i18n import DEFAULT_LANG, t
from app.services.viewer.highlights import (
    _ANCHOR_MARKER_RE,
    _ANCHOR_START,
    _HL_END_BASE,
    _HL_MARKER_SPLIT_RE,
    _HL_START_BASE,
    _inject_markers,
    _neutralize_reserved_pua,
    _strip_all_markers,
)
from app.services.viewer.parts import _extract_page_segments, _heading_anchors_in_range
from app.services.viewer.types import (
    _SHEET_HEADING_PREFIX,
    MAX_HIGHLIGHT_FRAGMENTS,
    DocumentPart,
    HighlightSpan,
)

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
_BLOCK_BOUNDARY_TAGS: frozenset[str] = frozenset(
    {"p", "li", "td", "th", "h1", "h2", "h3", "h4", "h5", "h6", "blockquote", "pre", "tr", "table"}
)
_HTML_TAG_RE = re.compile(r"<[^>]*>")


def _find_text_end_markers(cleaned_html: str) -> set[int]:
    """Return highlight indices whose end PUA marker survived in HTML text nodes."""
    text_only = _HTML_TAG_RE.sub("", cleaned_html)
    present: set[int] = set()
    for ch in text_only:
        code = ord(ch)
        if _HL_END_BASE <= code < _HL_END_BASE + MAX_HIGHLIGHT_FRAGMENTS:
            present.add(code - _HL_END_BASE)
    return present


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

    def __init__(
        self,
        *,
        table_aria_label: str,
        present_end_indices: set[int] | None = None,
    ) -> None:
        super().__init__(convert_charrefs=True)
        self._table_aria_label = table_aria_label
        self._present_end_indices = present_end_indices
        self._out: list[str] = []
        self._active_hl: list[int] = []
        self._tag_stack: list[str] = []
        self._pending_close_by_depth: dict[int, set[int]] = {}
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

        # Strip any stray PUA markers from HTML attributes and capture leaked end markers.
        cleaned_attrs: list[tuple[str, str | None]] = []
        attr_end_indices: set[int] = set()
        for name, value in attrs:
            if value is not None:
                for ch in value:
                    code = ord(ch)
                    if _HL_END_BASE <= code < _HL_END_BASE + MAX_HIGHLIGHT_FRAGMENTS:
                        attr_end_indices.add(code - _HL_END_BASE)
                value = _strip_all_markers(value)
            cleaned_attrs.append((name, value))
        attrs = cleaned_attrs

        if tag == "a":
            has_href = any(k == "href" and v for k, v in attrs)
            if not has_href:
                self._tag_stack.append("a_unwrapped")
                if attr_end_indices:
                    self._pending_close_by_depth.setdefault(len(self._tag_stack), set()).update(
                        attr_end_indices
                    )
                return

        if tag == "table":
            aria = html.escape(self._table_aria_label, quote=True)
            self._out.append(
                f'<div class="doc-table-wrap" tabindex="0" role="region" aria-label="{aria}">'
            )

        if tag in _OUTLINE_HEADING_TAGS:
            self._tag_stack.append(tag)
            if attr_end_indices:
                self._pending_close_by_depth.setdefault(len(self._tag_stack), set()).update(
                    attr_end_indices
                )
            self._pending_heading = (tag, attrs)
            return

        if tag not in _VOID_TAGS:
            self._tag_stack.append(tag)
            if attr_end_indices:
                self._pending_close_by_depth.setdefault(len(self._tag_stack), set()).update(
                    attr_end_indices
                )
        elif attr_end_indices:
            for idx in attr_end_indices:
                if idx in self._active_hl:
                    self._active_hl.remove(idx)
        self._out.append(f"<{tag}{_format_attrs(attrs)}>")

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._flush_pending_heading()
        self._out.append(f"<{tag}{_format_attrs(attrs)}>")

    def handle_endtag(self, tag: str) -> None:
        self._flush_pending_heading()
        if tag in _VOID_TAGS:
            return
        closing_depth = len(self._tag_stack)
        attr_closes = self._pending_close_by_depth.pop(closing_depth, None)
        if attr_closes:
            for idx in attr_closes:
                if idx in self._active_hl:
                    self._active_hl.remove(idx)
        if self._tag_stack and self._tag_stack[-1] == "a_unwrapped" and tag == "a":
            self._tag_stack.pop()
            return
        if self._tag_stack:
            self._tag_stack.pop()
        if (
            tag in _BLOCK_BOUNDARY_TAGS
            and self._active_hl
            and self._present_end_indices is not None
        ):
            self._active_hl = [idx for idx in self._active_hl if idx in self._present_end_indices]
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

    processor = _ViewerHTMLProcessor(
        table_aria_label=t("viewer.table_aria", lang),
        present_end_indices=_find_text_end_markers(cleaned_html),
    )
    processor.feed(cleaned_html)
    processor.close()
    processed_html = processor.get_html()

    image_label = html.escape(t("viewer.image_placeholder", lang), quote=False)
    return _IMAGE_PARAGRAPH_RE.sub(f'<div class="doc-img">{image_label}</div>', processed_html)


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
