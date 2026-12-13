from collections import Counter
from collections.abc import Sequence
from typing import Literal

from app.core.text_norm import normalize_identifier
from app.services.ingestion.tables.detect import (
    _detect_header_depth,
    _detect_transposed,
    _strip_leading_banner_rows,
)
from app.services.ingestion.tables.types import (
    MergedRange,
    NormalizedTable,
    col_index_to_letter,
)
from app.services.ingestion.tables.xlsx_merges import (
    _apply_vertical_merges_and_collect_header_merges,
    _propagate_vertical_data_merges,
    _trim_grid,
)


def _build_combined_headers(
    header_rows: list[list[str]],
    col_start: int,
    local_merges: Sequence[tuple[int, int, int, int]],
) -> tuple[str, ...]:
    """Propagate header merges and combine 1-3 header levels into 'Родитель / Столбец'."""
    depth = len(header_rows)
    width = len(header_rows[0])
    grid = [list(r) for r in header_rows]

    # 1. Propagate explicit Excel/XLS merges within header rows.
    has_explicit_merges = False
    for r0, c0, r1, c1 in local_merges:
        if r0 >= depth:
            continue
        has_explicit_merges = True
        top_val = grid[r0][c0].strip()
        if not top_val:
            continue
        for r in range(r0, min(depth, r1 + 1)):
            for c in range(c0, min(width, c1 + 1)):
                if not grid[r][c].strip():
                    grid[r][c] = top_val

    # 2. If multi-row header came without explicit merges (e.g. from Markdown reprocessing),
    # forward-fill horizontal parent header across empty gaps that have sub-headers below,
    # only propagating a parent cell that itself has a sub-header beneath it.
    if depth >= 2 and not has_explicit_merges:
        for r in range(depth - 1):
            last_parent = ""
            for c in range(width):
                val = grid[r][c].strip()
                has_sub = any(grid[sub_r][c].strip() for sub_r in range(r + 1, depth))
                if val:
                    last_parent = val if has_sub else ""
                elif last_parent and has_sub:
                    grid[r][c] = last_parent

    # 3. Join vertical parts per column, removing consecutive duplicates.
    raw_headers: list[str] = []
    for c in range(width):
        parts: list[str] = []
        last_norm = ""
        for r in range(depth):
            val = " ".join(grid[r][c].split()).strip()
            if not val:
                continue
            norm = normalize_identifier(val)
            if norm and norm != last_norm:
                parts.append(val)
                last_norm = norm
        if parts:
            raw_headers.append(" / ".join(parts))
        else:
            raw_headers.append(f"Столбец {col_index_to_letter(col_start + c)}")

    # 4. Disambiguate duplicate final header names so column filtering stays unambiguous.
    counts = Counter(normalize_identifier(h) for h in raw_headers)
    seen: Counter[str] = Counter()
    final_headers: list[str] = []
    for h in raw_headers:
        key = normalize_identifier(h)
        if counts[key] > 1:
            seen[key] += 1
            if seen[key] > 1:
                final_headers.append(f"{h} ({seen[key]})")
            else:
                final_headers.append(h)
        else:
            final_headers.append(h)

    return tuple(final_headers)


def normalize_table_grid(
    indexed_rows: Sequence[tuple[int, list[str]]],
    *,
    kind: Literal["sheet", "csv", "markdown"],
    sheet_name: str | None = None,
    merged_ranges: Sequence[MergedRange] = (),
) -> NormalizedTable | None:
    """Normalize raw table grid: unmerge, detect banners, multi-row headers, and transposition."""
    trimmed = _trim_grid(indexed_rows)
    if trimmed is None:
        return None

    col_start, col_end, raw_rows = trimmed
    width = col_end - col_start + 1
    rows, local_merges = _apply_vertical_merges_and_collect_header_merges(
        raw_rows,
        col_start,
        width,
        merged_ranges,
    )

    banner_lines, rows, local_merges = _strip_leading_banner_rows(rows, local_merges)
    caption = " — ".join(banner_lines) if banner_lines else None
    if not rows:
        return None

    orig_row_start = rows[0][0]
    orig_row_end = rows[-1][0]

    transposed_mode = _detect_transposed(rows, local_merges)
    if transposed_mode != "none":
        if transposed_mode == "kv_with_stub":
            headers = tuple(
                cells[0].strip() or f"Поле {i}" for i, (_, cells) in enumerate(rows[1:], start=1)
            )
            record_vals = tuple(cells[1].strip() for _, cells in rows[1:])
            return NormalizedTable(
                kind=kind,
                sheet_name=sheet_name,
                caption=caption,
                headers=headers,
                rows=((rows[1][0], record_vals),),
                col_start=col_start,
                col_end=col_end,
                header_row_num=orig_row_start,
                header_row_end=orig_row_start,
                transposed=True,
                orig_row_start=orig_row_start,
                orig_row_end=orig_row_end,
            )

        if transposed_mode == "period_stub":
            stub_name = rows[0][1][0].strip() if rows[0][1][0].strip() else "Период"
            row_labels = [
                cells[0].strip() or f"Поле {i}" for i, (_, cells) in enumerate(rows[1:], start=1)
            ]
            headers = _build_combined_headers([[stub_name, *row_labels]], col_start, ())
            records: list[tuple[int, tuple[str, ...]]] = []
            for c in range(1, width):
                rec_cells = [rows[0][1][c].strip()] + [
                    rows[r][1][c].strip() for r in range(1, len(rows))
                ]
                if any(v for v in rec_cells):
                    records.append((c, tuple(rec_cells)))
            return NormalizedTable(
                kind=kind,
                sheet_name=sheet_name,
                caption=caption,
                headers=headers,
                rows=tuple(records),
                col_start=col_start,
                col_end=col_end,
                header_row_num=orig_row_start,
                header_row_end=orig_row_start,
                transposed=True,
                orig_row_start=orig_row_start,
                orig_row_end=orig_row_end,
            )

        # attr_rows: every row in col 0 is a column header, each col 1..width-1 is a record
        raw_labels = [cells[0].strip() or f"Поле {i}" for i, (_, cells) in enumerate(rows, start=1)]
        headers = _build_combined_headers([raw_labels], col_start, ())
        records = []
        for c in range(1, width):
            rec_cells = [rows[r][1][c].strip() for r in range(len(rows))]
            if any(v for v in rec_cells):
                records.append((c, tuple(rec_cells)))
        return NormalizedTable(
            kind=kind,
            sheet_name=sheet_name,
            caption=caption,
            headers=headers,
            rows=tuple(records),
            col_start=col_start,
            col_end=col_end,
            header_row_num=orig_row_start,
            header_row_end=orig_row_start,
            transposed=True,
            orig_row_start=orig_row_start,
            orig_row_end=orig_row_end,
        )

    # Normal row-oriented table: detect 1-3 header rows, combine headers, propagate data merges.
    header_depth = _detect_header_depth(rows, local_merges)
    header_grid = [cells for _, cells in rows[:header_depth]]
    headers = _build_combined_headers(header_grid, col_start, local_merges)
    _propagate_vertical_data_merges(rows, header_depth, local_merges)

    data_rows: list[tuple[int, tuple[str, ...]]] = []
    for row_num, cells in rows[header_depth:]:
        cleaned = tuple(" ".join(c.split()).strip() for c in cells)
        if any(cleaned):
            data_rows.append((row_num, cleaned))

    return NormalizedTable(
        kind=kind,
        sheet_name=sheet_name,
        caption=caption,
        headers=headers,
        rows=tuple(data_rows),
        col_start=col_start,
        col_end=col_end,
        header_row_num=rows[0][0],
        header_row_end=rows[header_depth - 1][0],
        transposed=False,
        orig_row_start=orig_row_start,
        orig_row_end=orig_row_end,
    )
