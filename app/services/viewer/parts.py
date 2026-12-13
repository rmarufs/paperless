import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from app.services.viewer.highlights import _TABLE_ROW_LINE_RE, _TABLE_SEP_LINE_RE
from app.services.viewer.types import (
    LONG_DOCUMENT_THRESHOLD,
    TARGET_PART_CHARS,
    DocumentPart,
)

_PAGE_MARKER_RE = re.compile(r"<!-- page:(\d+) -->")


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
