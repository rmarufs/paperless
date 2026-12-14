import html
import re
from collections.abc import Sequence
from html.parser import HTMLParser
from uuid import UUID

from markdown_it import MarkdownIt

from app.core.i18n import DEFAULT_LANG, t
from app.repositories.chats import CitationWithFile
from app.schemas.search import SearchHit
from app.services.chat.passage import extract_claim_around_marker, select_best_passage
from app.services.chat.types import (
    MAX_CHAT_PREVIEW_LENGTH,
    MAX_CHAT_TITLE_LENGTH,
    VerifiedCitation,
)
from app.services.viewer import MAX_HIGHLIGHT_FRAGMENTS, sanitize_html

_MULTI_CITATION_RE = re.compile(r"\[(\d+(?:\s*,\s*\d+)+)\]")
_SINGLE_CITATION_RE = re.compile(r"\[(\d+)\]")
_SPACE_BEFORE_PUNCT_RE = re.compile(r"[ \t]+([.,;:!?])")
_MULTI_SPACE_RE = re.compile(r"[ \t]{2,}")
_HTML_COMMENT_RE = re.compile(r"<!--.*?-->", re.DOTALL)
_MD_CODE_FENCE_RE = re.compile(r"```[^\n]*")
_MD_IMAGE_RE = re.compile(r"!\[([^\]]*)\]\([^)]*\)")
_MD_LINK_RE = re.compile(r"\[([^\]]+)\]\([^)]*\)")
_MD_TABLE_SEP_RE = re.compile(r"^\s*\|?(?:\s*:?-+:?\s*\|)+\s*:?-+:?\s*\|?\s*$")
_MD_LINE_PREFIX_RE = re.compile(r"^\s*(?:#{1,6}\s+|>\s*|[-*+]\s+|\d+\.\s+)")
_MD_INLINE_HEADING_RE = re.compile(r"(?:^|(?<=\s))#{1,6}\s+")
_MD_UNDERSCORE_EMPH_RE = re.compile(r"(?<!\w)(?:__([^_]+)__|_([^_]+)_)(?!\w)")
_MD_INLINE_MARK_RE = re.compile(r"(\*\*|~~|`|\*)")
_WHITESPACE_RE = re.compile(r"\s+")

_CHAT_VOID_TAGS: frozenset[str] = frozenset({"br", "hr"})
_NO_CITATION_BUTTON_TAGS: frozenset[str] = frozenset({"code", "pre", "a"})


def make_chat_preview(raw_content: str, *, max_chars: int = MAX_CHAT_PREVIEW_LENGTH) -> str:
    """Build a clean plain-text preview (no [n] citations or Markdown), truncated to max_chars."""
    if not raw_content or not raw_content.strip():
        return ""

    text = _HTML_COMMENT_RE.sub(" ", raw_content)
    text = _MD_CODE_FENCE_RE.sub(" ", text)
    text = _MD_IMAGE_RE.sub(r"\1", text)
    text = _MD_LINK_RE.sub(r"\1", text)
    text = _MULTI_CITATION_RE.sub("", text)
    text = _SINGLE_CITATION_RE.sub("", text)

    cleaned_lines: list[str] = []
    for raw_line in text.splitlines():
        if _MD_TABLE_SEP_RE.match(raw_line):
            continue
        line = _MD_LINE_PREFIX_RE.sub("", raw_line)
        line = _MD_INLINE_HEADING_RE.sub("", line)
        line = line.replace("|", " ")
        line = _MD_UNDERSCORE_EMPH_RE.sub(lambda m: m.group(1) or m.group(2) or "", line)
        line = _MD_INLINE_MARK_RE.sub("", line)
        line = line.strip()
        if line:
            cleaned_lines.append(line)

    plain = _WHITESPACE_RE.sub(" ", " ".join(cleaned_lines)).strip()
    plain = _SPACE_BEFORE_PUNCT_RE.sub(r"\1", plain)
    plain = _WHITESPACE_RE.sub(" ", plain).strip()
    if not plain or len(plain) <= max_chars:
        return plain

    limit = max(1, max_chars - 1)
    cut = plain[:limit]
    last_space = cut.rfind(" ")
    if last_space >= limit // 2:
        cut = cut[:last_space]
    cut = cut.rstrip(" ,;:-—")
    if not cut:
        cut = plain[:limit].rstrip()
    return f"{cut}…"


def make_chat_title(question: str) -> str:
    collapsed = " ".join(question.split())
    if len(collapsed) <= MAX_CHAT_TITLE_LENGTH:
        return collapsed
    prefix = collapsed[:MAX_CHAT_TITLE_LENGTH]
    if len(collapsed) > MAX_CHAT_TITLE_LENGTH and not collapsed[MAX_CHAT_TITLE_LENGTH].isspace():
        if " " in prefix:
            by_word = prefix.rsplit(" ", 1)[0].rstrip(" ,;:-")
            if by_word:
                return by_word
    return prefix.rstrip()


_TEXT_CITATION_FORMATS: frozenset[str] = frozenset({"pdf", "docx", "doc", "txt"})


def verify_and_clean_citations(
    raw_text: str,
    found_by_number: dict[int, SearchHit],
    *,
    markdown_by_file: dict[UUID, str] | None = None,
) -> tuple[str, list[VerifiedCitation]]:
    """Keep only [n] markers backed by hits from this answer; strip all others."""
    # Expand "[1, 2]" into "[1] [2]" so every index is validated individually.
    expanded = _MULTI_CITATION_RE.sub(
        lambda m: " ".join(f"[{part.strip()}]" for part in m.group(1).split(",")),
        raw_text,
    )

    assigned_position_by_key: dict[tuple[UUID, int | None, int | None], int] = {}
    seen_keys: set[tuple[UUID, int | None, int | None]] = set()
    batch_expansions: list[tuple[int, SearchHit]] = []
    verified: list[VerifiedCitation] = []
    next_position = 1

    def _replace(match: re.Match[str]) -> str:
        nonlocal next_position
        num = int(match.group(1))
        hit = found_by_number.get(num)
        if hit is None:
            return ""

        hl_start = hit.hl_start
        hl_end = hit.hl_end
        if (
            hl_start is None
            and hl_end is None
            and markdown_by_file is not None
            and hit.file_format in _TEXT_CITATION_FORMATS
        ):
            file_md = markdown_by_file.get(hit.file_id)
            c_start = hit.locator.get("char_start")
            c_end = hit.locator.get("char_end")
            if file_md and isinstance(c_start, int) and isinstance(c_end, int):
                claim = extract_claim_around_marker(expanded, match.start(), match.end())
                span = select_best_passage(claim, file_md, c_start, c_end)
                if span is not None:
                    hl_start, hl_end = span

        key = (hit.chunk_id, hl_start, hl_end)
        pos = assigned_position_by_key.get(key)
        if pos is None:
            pos = next_position
            next_position += 1
            assigned_position_by_key[key] = pos
            seen_keys.add(key)
            verified.append(
                VerifiedCitation(
                    position=pos,
                    chunk_id=hit.chunk_id,
                    file_id=hit.file_id,
                    label=hit.label,
                    hl_start=hl_start,
                    hl_end=hl_end,
                )
            )
            if hit.sibling_spans:
                batch_expansions.append((pos, hit))
        return f"[{pos}]"

    replaced = _SINGLE_CITATION_RE.sub(_replace, expanded)

    # Expand multi-row query_table batches so a single [n] marker highlights all matched rows.
    for batch_pos, batch_hit in batch_expansions:
        for sp in batch_hit.sibling_spans[:MAX_HIGHLIGHT_FRAGMENTS]:
            sp_key: tuple[UUID, int | None, int | None] = (sp.chunk_id, sp.hl_start, sp.hl_end)
            if sp_key in seen_keys:
                continue
            seen_keys.add(sp_key)
            verified.append(
                VerifiedCitation(
                    position=batch_pos,
                    chunk_id=sp.chunk_id,
                    file_id=batch_hit.file_id,
                    label=batch_hit.label,
                    hl_start=sp.hl_start,
                    hl_end=sp.hl_end,
                )
            )

    # Clean stray horizontal spacing created by removed citations while preserving line breaks.
    cleaned_lines: list[str] = []
    for line in replaced.splitlines():
        line_clean = _SPACE_BEFORE_PUNCT_RE.sub(r"\1", line)
        line_clean = _MULTI_SPACE_RE.sub(" ", line_clean).strip()
        cleaned_lines.append(line_clean)
    cleaned_text = "\n".join(cleaned_lines).strip()
    return cleaned_text, verified


class _ChatAnswerHTMLParser(HTMLParser):
    def __init__(
        self,
        citations_by_pos: dict[int, bool],
        *,
        lang: str,
    ) -> None:
        super().__init__(convert_charrefs=True)
        self._citations_by_pos = citations_by_pos
        self._lang = lang
        self._out: list[str] = []
        self._skip_a_stack: list[bool] = []
        self._no_btn_depth = 0

    def _format_attrs(self, attrs: list[tuple[str, str | None]]) -> str:
        parts: list[str] = []
        for name, value in attrs:
            if value is None:
                parts.append(f" {name}")
            else:
                parts.append(f' {name}="{html.escape(value, quote=True)}"')
        return "".join(parts)

    def _render_text_with_citations(self, text: str) -> str:
        if self._no_btn_depth > 0 or not self._citations_by_pos or "[" not in text:
            return html.escape(text, quote=False)

        out: list[str] = []
        last = 0
        for match in _SINGLE_CITATION_RE.finditer(text):
            pos = int(match.group(1))
            if pos not in self._citations_by_pos:
                continue
            if match.start() > last:
                out.append(html.escape(text[last : match.start()], quote=False))
            unavailable = self._citations_by_pos[pos]
            aria_label = t("chat.citation.aria", self._lang).format(position=pos)
            escaped_aria = html.escape(aria_label, quote=True)
            if unavailable:
                out.append(
                    f'<button type="button" class="ref is-unavailable" '
                    f'data-citation-pos="{pos}" data-unavailable="true" '
                    f'aria-label="{escaped_aria}" disabled>{pos}</button>'
                )
            else:
                out.append(
                    f'<button type="button" class="ref" '
                    f'data-citation-pos="{pos}" aria-label="{escaped_aria}">{pos}</button>'
                )
            last = match.end()
        if last < len(text):
            out.append(html.escape(text[last:], quote=False))
        return "".join(out)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "a":
            has_href = any(name == "href" and bool(val) for name, val in attrs)
            self._skip_a_stack.append(not has_href)
            if not has_href:
                return

        if tag in _NO_CITATION_BUTTON_TAGS:
            self._no_btn_depth += 1

        if tag == "table":
            table_aria = html.escape(t("viewer.table_aria", self._lang), quote=True)
            self._out.append(
                f'<div class="doc-table-wrap" tabindex="0" role="region" aria-label="{table_aria}">'
            )

        self._out.append(f"<{tag}{self._format_attrs(attrs)}>")

    def handle_endtag(self, tag: str) -> None:
        if tag in _CHAT_VOID_TAGS:
            return
        if tag == "a":
            skipped = self._skip_a_stack.pop() if self._skip_a_stack else False
            if skipped:
                return
        if tag in _NO_CITATION_BUTTON_TAGS and self._no_btn_depth > 0:
            self._no_btn_depth -= 1

        self._out.append(f"</{tag}>")
        if tag == "table":
            self._out.append("</div>")

    def handle_data(self, data: str) -> None:
        self._out.append(self._render_text_with_citations(data))

    def get_html(self) -> str:
        return "".join(self._out).strip()


def render_chat_answer_html(
    content: str,
    citations: Sequence[VerifiedCitation | CitationWithFile],
    *,
    lang: str = DEFAULT_LANG,
) -> str:
    """Render Markdown chat answer to sanitized HTML with citation buttons only for real links."""
    if not content:
        return ""
    renderer = MarkdownIt("commonmark", {"html": False}).enable("table")
    raw_html = renderer.render(content)
    cleaned = sanitize_html(raw_html)
    citations_by_pos: dict[int, bool] = {}
    for cit in citations:
        unavailable = isinstance(cit, CitationWithFile) and cit.unavailable
        prev_unavail = citations_by_pos.get(cit.position, True)
        citations_by_pos[cit.position] = prev_unavail and unavailable

    parser = _ChatAnswerHTMLParser(citations_by_pos, lang=lang)
    parser.feed(cleaned)
    parser.close()
    return parser.get_html()
