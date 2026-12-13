from collections.abc import Sequence
from typing import Literal

from app.core.text_norm import normalize_identifier
from app.services.ingestion.tables.types import (
    _GENERIC_KV_KEY_HEADERS,
    _GENERIC_KV_VALUE_HEADERS,
    _YEAR_RE,
    MAX_HEADER_ROWS,
    _classify_cell,
    _looks_like_attribute_label,
)


def _strip_leading_banner_rows(
    rows: list[tuple[int, list[str]]],
    local_merges: Sequence[tuple[int, int, int, int]],
) -> tuple[list[str], list[tuple[int, list[str]]], list[tuple[int, int, int, int]]]:
    """Separate full-width title/banner rows above the table from actual headers."""
    if len(rows) < 3:
        return [], rows, list(local_merges)

    width = len(rows[0][1])
    banner_lines: list[str] = []
    start_idx = 0
    max_scan = min(6, len(rows) - 2)

    while start_idx < max_scan:
        _, cells = rows[start_idx]
        non_empty = [c for c in cells if c.strip()]
        distinct_non_empty = {normalize_identifier(c) for c in non_empty}

        has_full_width_merge = any(
            r0 <= start_idx <= r1 and (c1 - c0 + 1) >= max(2, width - 1)
            for r0, c0, r1, c1 in local_merges
        )

        # Look ahead 1-2 rows to confirm a denser multi-column row follows.
        next_counts = [
            len([c for c in rows[j][1] if c.strip()])
            for j in range(start_idx + 1, min(len(rows), start_idx + 3))
        ]
        max_next_populated = max(next_counts, default=0)

        is_single_cell_banner = (
            width >= 3
            and len(distinct_non_empty) == 1
            and len(non_empty) == 1
            and max_next_populated >= 2
        )
        is_merged_banner = (
            has_full_width_merge and len(distinct_non_empty) == 1 and max_next_populated >= 2
        )

        if is_single_cell_banner or is_merged_banner:
            banner_lines.append(non_empty[0].strip())
            start_idx += 1
        else:
            break

    if start_idx == 0:
        return [], rows, list(local_merges)

    shifted_rows = rows[start_idx:]
    shifted_merges: list[tuple[int, int, int, int]] = []
    for r0, c0, r1, c1 in local_merges:
        if r1 < start_idx:
            continue
        shifted_merges.append((max(0, r0 - start_idx), c0, r1 - start_idx, c1))
    return banner_lines, shifted_rows, shifted_merges


def _detect_transposed(
    rows: Sequence[tuple[int, list[str]]],
    local_merges: Sequence[tuple[int, int, int, int]],
) -> Literal["none", "kv_with_stub", "attr_rows", "period_stub"]:
    """Detect whether a table has headers in column 0 instead of row 0."""
    num_rows = len(rows)
    if num_rows < 3 or num_rows > 60:
        return "none"

    width = len(rows[0][1])
    if width < 2:
        return "none"

    # If explicit merges form a multi-row top header, it is definitely normal row-oriented.
    for r0, c0, r1, c1 in local_merges:
        if r0 == 0 and (r1 > 0 or (c1 > c0 and c1 - c0 + 1 < width)):
            return "none"

    col0 = [cells[0].strip() for _, cells in rows]
    non_empty_col0 = [v for v in col0 if v]
    if len(non_empty_col0) < num_rows * 0.85:
        return "none"

    col0_types = [_classify_cell(v) for v in non_empty_col0]
    text_ratio_col0 = sum(1 for t in col0_types if t == "text") / len(col0_types)
    if text_ratio_col0 < 0.85:
        return "none"

    norm_col0 = [normalize_identifier(v) for v in non_empty_col0]
    if len(set(norm_col0)) < len(norm_col0) * 0.9:
        return "none"

    row0_cells = rows[0][1]
    row0_rest = [c.strip() for c in row0_cells[1:]]
    row0_first = row0_cells[0].strip()
    row0_first_norm = normalize_identifier(row0_first)

    # Case 1: 2-column key-value table (e.g. "Параметр | Значение" or "ФИО | Иванов")
    if width == 2:
        row0_val_norm = normalize_identifier(row0_rest[0]) if row0_rest else ""
        if (
            row0_first_norm in _GENERIC_KV_KEY_HEADERS
            and row0_val_norm in _GENERIC_KV_VALUE_HEADERS
        ):
            return "kv_with_stub"

        col1_types = {_classify_cell(cells[1]) for _, cells in rows if cells[1].strip()}
        hint_hits = sum(1 for v in col0 if _looks_like_attribute_label(v))
        row0_val_type = _classify_cell(row0_rest[0]) if row0_rest else "empty"

        if row0_val_norm not in _GENERIC_KV_VALUE_HEADERS and (
            row0_val_type in {"number", "date", "bool", "code"}
            or (hint_hits >= 2 and len(col1_types) >= 2)
            or (_looks_like_attribute_label(row0_first) and hint_hits >= 3)
        ):
            return "attr_rows"
        return "none"

    # Case 2: Multi-column (width >= 3)
    row0_rest_non_empty = [v for v in row0_rest if v]
    if not row0_rest_non_empty:
        return "none"

    row0_rest_types = [_classify_cell(v) for v in row0_rest_non_empty]
    row0_has_periods = all(
        t in {"number", "date", "code"} or bool(_YEAR_RE.match(v))
        for v, t in zip(row0_rest_non_empty, row0_rest_types, strict=False)
    )
    if row0_has_periods and (row0_first_norm in _GENERIC_KV_KEY_HEADERS or row0_first_norm == ""):
        return "period_stub"

    # Compare type diversity along columns vs along rows (excluding row 0 and col 0)
    col_diversities: list[int] = []
    for c in range(1, width):
        types_in_col = {_classify_cell(rows[r][1][c]) for r in range(num_rows) if rows[r][1][c]}
        if types_in_col:
            col_diversities.append(len(types_in_col))

    row_diversities: list[int] = []
    for r in range(num_rows):
        types_in_row = {_classify_cell(rows[r][1][c]) for c in range(1, width) if rows[r][1][c]}
        if types_in_row:
            row_diversities.append(len(types_in_row))

    avg_col_div = sum(col_diversities) / len(col_diversities) if col_diversities else 0.0
    avg_row_div = sum(row_diversities) / len(row_diversities) if row_diversities else 0.0

    hint_count_col0 = sum(1 for v in col0 if _looks_like_attribute_label(v))
    hint_ratio_col0 = hint_count_col0 / num_rows
    hint_count_row0_rest = sum(1 for v in row0_rest_non_empty if _looks_like_attribute_label(v))

    # Strong structural signal: columns mix types downwards, while each row is uniform across cols.
    if (
        avg_col_div >= 2.0
        and avg_row_div <= 1.35
        and hint_count_row0_rest == 0
        and (hint_count_col0 >= 2 or row0_has_periods or row0_first_norm in _GENERIC_KV_KEY_HEADERS)
    ):
        if row0_first_norm in _GENERIC_KV_KEY_HEADERS or row0_has_periods:
            return "period_stub"
        return "attr_rows"

    # All-text transposed cards (e.g., ФИО / Группа / Факультет / Статус in col 0,
    # while row 0 cols 1..N are values rather than attribute names).
    if (
        hint_ratio_col0 >= 0.45
        and hint_count_col0 >= 3
        and _looks_like_attribute_label(row0_first)
        and hint_count_row0_rest == 0
    ):
        return "attr_rows"

    return "none"


def _row_looks_like_subheader(
    row_cells: Sequence[str],
    next_rows: Sequence[Sequence[str]],
) -> bool:
    """Return True if row_cells looks like header labels rather than table data."""
    non_empty = [c.strip() for c in row_cells if c.strip()]
    if not non_empty:
        return False

    types = [_classify_cell(v) for v in non_empty]
    # Header rows almost never consist of dates, booleans, or pure numbers
    non_text = sum(1 for t in types if t in {"number", "date", "bool", "code"})
    if non_text / len(types) > 0.25:
        return False

    # Sub-headers are short labels, not long prose sentences
    avg_len = sum(len(v) for v in non_empty) / len(non_empty)
    if avg_len > 45:
        return False

    # If following rows exist, check that at least some later cells look data-like or
    # that row_cells has fewer non-text values than following rows.
    if next_rows:
        sample = next_rows[:5]
        data_non_text = 0
        data_total = 0
        for dr in sample:
            for cell in dr:
                if cell.strip():
                    data_total += 1
                    if _classify_cell(cell) in {"number", "date", "bool", "code"}:
                        data_non_text += 1
        # If data has numbers/dates/codes, and this row has none, strongly confirms subheader.
        if data_total > 0 and data_non_text > 0 and non_text == 0:
            return True

    return non_text == 0


def _detect_header_depth(
    rows: Sequence[tuple[int, list[str]]],
    local_merges: Sequence[tuple[int, int, int, int]],
) -> int:
    """Determine how many top rows (1 to 3) form the table header."""
    num_rows = len(rows)
    if num_rows <= 1:
        return 1

    width = len(rows[0][1])
    depth = 1

    for candidate in range(1, min(MAX_HEADER_ROWS, num_rows)):
        # Keep at least 1 data row unless an explicit vertical merge forces inclusion
        has_vertical_merge_into = any(
            r0 < candidate <= r1 and (c1 - c0 + 1) < width for r0, c0, r1, c1 in local_merges
        )
        has_horizontal_parent_above = any(
            0 <= r0 < candidate and r1 < candidate and (c1 - c0 + 1) >= 2 and (c1 - c0 + 1) < width
            for r0, c0, r1, c1 in local_merges
        )

        prev_cells = rows[candidate - 1][1]
        cand_cells = rows[candidate][1]
        next_data_rows = [cells for _, cells in rows[candidate + 1 : candidate + 6]]

        if has_vertical_merge_into:
            if _row_looks_like_subheader(cand_cells, next_data_rows) or all(
                not c.strip() for c in cand_cells
            ):
                depth = candidate + 1
                continue
            # Even if some sub-labels have short codes, vertical merge from header row 0
            # into row 1 unambiguously marks row 1 as header when data follows.
            if (
                num_rows > candidate + 1
                and sum(1 for c in cand_cells if _classify_cell(c) == "date") == 0
            ):
                depth = candidate + 1
                continue
            break

        if has_horizontal_parent_above and num_rows > candidate + 1:
            if _row_looks_like_subheader(cand_cells, next_data_rows):
                depth = candidate + 1
                continue
            break

        # Fallback for tables without explicit merge metadata (e.g. reprocessed Markdown / CSV):
        # Row above has empty gaps (where a merged parent spanned columns) and candidate row
        # fills those columns with text sub-headers while data follows.
        if num_rows > candidate + 1:
            prev_empty_cols = [c for c, v in enumerate(prev_cells) if not v.strip()]
            cand_fills_gaps = any(cand_cells[c].strip() for c in prev_empty_cols)
            if (
                prev_empty_cols
                and cand_fills_gaps
                and _row_looks_like_subheader(cand_cells, next_data_rows)
            ):
                # Ensure candidate row doesn't have the exact same populated structure as data rows
                # when prev_cells only missed 1 trailing empty column.
                cand_non_empty = sum(1 for c in cand_cells if c.strip())
                prev_non_empty = sum(1 for c in prev_cells if c.strip())
                if cand_non_empty >= prev_non_empty and len(prev_empty_cols) >= 1:
                    # Confirm at least one column in prev_cells is non-empty AND its neighbor
                    # to the right is empty (classic unmerged horizontal parent header pattern).
                    has_parent_gap_pair = any(
                        prev_cells[c].strip() and not prev_cells[c + 1].strip()
                        for c in range(width - 1)
                    )
                    if has_parent_gap_pair:
                        depth = candidate + 1
                        continue
        break

    return depth
