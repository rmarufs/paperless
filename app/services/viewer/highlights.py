import re
from collections.abc import Sequence

from app.services.viewer.types import MAX_HIGHLIGHT_FRAGMENTS, HighlightSpan

_HL_START_BASE = 0xE000
_HL_END_BASE = 0xE100
_ANCHOR_START = "\ue1e0"
_ANCHOR_END = "\ue1e1"

_RESERVED_PUA_RE = re.compile(r"[\uE000-\uE1FF]")
_HL_MARKER_SPLIT_RE = re.compile(r"([\uE000-\uE0C7\uE100-\uE1C7])")
_ANCHOR_MARKER_RE = re.compile(r"\uE1E0(\d+)\uE1E1")
_HEADING_PREFIX_RE = re.compile(r"^(#{1,6}[ \t]+)")
_LIST_PREFIX_RE = re.compile(r"^([ \t]*(?:[-*+]|\d+\.)[ \t]+)")
_BLOCKQUOTE_PREFIX_RE = re.compile(r"^([ \t]*>[ \t]?)")
_TABLE_SEP_LINE_RE = re.compile(r"^\|(?:\s*:?-+:?\s*\|)+\s*$")
_TABLE_ROW_LINE_RE = re.compile(r"^\|.*\|\s*$")
_MD_LINK_RE = re.compile(r"!?\[[^\]\n]*\]\([^)\n]*\)")
_MD_AUTOLINK_RE = re.compile(r"<https?://[^>\s]+>")


def _adjust_out_of_markdown_links(text: str, pos: int, *, is_start: bool) -> int:
    """Ensure highlight markers are never injected inside Markdown links or autolinks."""
    line_start = text.rfind("\n", 0, pos) + 1
    line_end = text.find("\n", line_start)
    if line_end == -1:
        line_end = len(text)
    line = text[line_start:line_end]
    rel = pos - line_start

    for match in _MD_LINK_RE.finditer(line):
        if match.start() < rel < match.end():
            close_bracket = line.find("](", match.start(), match.end())
            if is_start:
                if close_bracket != -1 and rel < close_bracket:
                    return line_start + match.start()
                return line_start + match.end()
            if rel <= match.start() + 1:
                return line_start + match.start()
            return line_start + match.end()

    for match in _MD_AUTOLINK_RE.finditer(line):
        if match.start() < rel < match.end():
            return line_start + (match.start() if is_start else match.end())

    return pos


def merge_highlight_spans(spans: Sequence[tuple[int, int]]) -> list[tuple[int, int]]:
    """Sort and merge overlapping or adjacent (touching) half-open [start, end) spans."""
    valid = sorted((s, e) for s, e in spans if s < e)
    if not valid:
        return []
    merged: list[tuple[int, int]] = [valid[0]]
    for start, end in valid[1:]:
        prev_start, prev_end = merged[-1]
        if start <= prev_end:
            merged[-1] = (prev_start, max(prev_end, end))
        else:
            merged.append((start, end))
    return merged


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
            return _adjust_out_of_markdown_links(text, min(after_pipe, line_end), is_start=True)
        return _adjust_out_of_markdown_links(text, pos, is_start=True)

    for pattern in (_HEADING_PREFIX_RE, _LIST_PREFIX_RE, _BLOCKQUOTE_PREFIX_RE):
        match = pattern.match(line)
        if match:
            prefix_end = line_start + match.end()
            if pos < prefix_end:
                return _adjust_out_of_markdown_links(text, prefix_end, is_start=True)
            break

    return _adjust_out_of_markdown_links(text, pos, is_start=True)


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
                return _adjust_out_of_markdown_links(text, before_pipe, is_start=False)

    return _adjust_out_of_markdown_links(text, pos, is_start=False)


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
