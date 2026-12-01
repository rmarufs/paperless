import io
import re
import xml.etree.ElementTree as ET
import zipfile
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Literal

from openpyxl.utils.cell import range_boundaries

from app.core.text_norm import normalize_identifier

_MERGE_REF_RE = re.compile(rb'<mergeCell\b[^>]*\bref="([A-Z]+\d+:[A-Z]+\d+)"')
_NUMBER_RE = re.compile(r"^[+-]?\d+(?:[\s\u00a0]\d{3})*(?:[.,]\d+)?%?$")
_DATE_RE = re.compile(
    r"^(?:\d{1,2}[./-]\d{1,2}[./-]\d{2,4}|\d{4}-\d{1,2}-\d{1,2})"
    r"(?:\s+\d{1,2}:\d{2}(?::\d{2})?)?$"
)
_BOOL_VALUES: frozenset[str] = frozenset(
    {"true", "false", "да", "нет", "yes", "no", "ха", "не", "+", "-"}
)
_CODE_RE = re.compile(
    r"^(?:№\s*)?[a-zа-яёӣӯҳҷқғ]{0,6}[-/#]?\d[\w./-]*$", re.IGNORECASE | re.UNICODE
)
_YEAR_RE = re.compile(r"^(?:19|20)\d{2}$")

_GENERIC_KV_KEY_HEADERS: frozenset[str] = frozenset(
    {
        "параметр",
        "показатель",
        "поле",
        "характеристика",
        "атрибут",
        "наименование показателя",
        "реквизит",
        "parameter",
        "metric",
        "field",
        "key",
        "attribute",
        "property",
        "нишондиханда",
    }
)
_GENERIC_KV_VALUE_HEADERS: frozenset[str] = frozenset(
    {
        "значение",
        "данные",
        "содержание",
        "описание",
        "информация",
        "value",
        "data",
        "details",
        "маълумот",
        "кимат",
    }
)

# Common normalized attribute labels found in column 0 of transposed tables (RU / TJ / EN).
_ATTRIBUTE_LABEL_HINTS: frozenset[str] = frozenset(
    {
        "фио",
        "ф.и.о.",
        "ф.и.о",
        "имя",
        "фамилия",
        "студент",
        "сотрудник",
        "клиент",
        "группа",
        "факультет",
        "курс",
        "специальность",
        "договор",
        "договор №",
        "номер договора",
        "номер",
        "дата",
        "дата рождения",
        "дата оплаты",
        "сумма",
        "сумма оплаты",
        "сумма долга",
        "долг",
        "задолженность",
        "оплата",
        "статус",
        "статус оплаты",
        "телефон",
        "email",
        "адрес",
        "должность",
        "отдел",
        "организация",
        "компания",
        "инн",
        "итого",
        "выручка",
        "расходы",
        "прибыль",
        "бюджет",
        "комментарий",
        "примечание",
        "возраст",
        "пол",
        "name",
        "full name",
        "student",
        "employee",
        "group",
        "faculty",
        "contract",
        "contract no",
        "date",
        "amount",
        "payment",
        "payment status",
        "status",
        "debt",
        "phone",
        "address",
        "department",
        "position",
        "total",
        "revenue",
        "expenses",
        "profit",
        "note",
        "comment",
        "ному насаб",
        "ном",
        "насаб",
        "донишчу",
        "гурух",
        "факултет",
        "шартнома",
        "раками шартнома",
        "сана",
        "маблаг",
        "пардохт",
        "холат",
        "карз",
        "сурога",
        "вазифа",
        "шуъба",
        "эзох",
    }
)

_SHEET_HEADING_RE = re.compile(r"^## Лист:\s*(.+)$")
_TABLE_SEP_RE = re.compile(r"^\|(?:\s*:?-+:?\s*\|)+\s*$")

MAX_HEADER_ROWS = 3
MAX_SAMPLE_ROWS = 3
MAX_LOW_CARDINALITY_DISTINCT = 20
MAX_COLUMN_HINT_ITEMS = 15


@dataclass(frozen=True, slots=True)
class MergedRange:
    min_row: int  # 1-based inclusive
    min_col: int  # 1-based inclusive
    max_row: int  # 1-based inclusive
    max_col: int  # 1-based inclusive


@dataclass(frozen=True, slots=True)
class NormalizedTable:
    kind: Literal["sheet", "csv", "markdown"]
    sheet_name: str | None
    caption: str | None
    headers: tuple[str, ...]
    rows: tuple[tuple[int, tuple[str, ...]], ...]  # (1-based original row or record index, cells)
    col_start: int  # 1-based start column
    col_end: int  # 1-based end column
    header_row_num: int  # 1-based start row of header
    header_row_end: int  # 1-based end row of header
    transposed: bool = False
    orig_row_start: int = 1
    orig_row_end: int = 1


def col_index_to_letter(col_idx: int) -> str:
    """Convert 1-based column index to Excel column letters (1 -> A, 27 -> AA)."""
    letters: list[str] = []
    n = col_idx
    while n > 0:
        n, remainder = divmod(n - 1, 26)
        letters.append(chr(ord("A") + remainder))
    return "".join(reversed(letters))


def extract_xlsx_merged_cells(data: bytes) -> dict[str, list[MergedRange]]:
    """Extract merged cell ranges per sheet directly from an XLSX ZIP archive.

    Works alongside openpyxl read_only=True so we keep low memory usage on large files.
    """
    result: dict[str, list[MergedRange]] = {}
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            if "xl/workbook.xml" not in zf.namelist():
                return result

            wb_root = ET.fromstring(zf.read("xl/workbook.xml"))
            rels_map: dict[str, str] = {}
            if "xl/_rels/workbook.xml.rels" in zf.namelist():
                rels_root = ET.fromstring(zf.read("xl/_rels/workbook.xml.rels"))
                for rel in rels_root:
                    rid = rel.attrib.get("Id")
                    target = rel.attrib.get("Target")
                    if rid and target:
                        rels_map[rid] = target

            rel_ns = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"
            sheet_entries: list[tuple[str, str]] = []
            for elem in wb_root.iter():
                if elem.tag.endswith("}sheet") or elem.tag == "sheet":
                    name = elem.attrib.get("name")
                    rid = elem.attrib.get(rel_ns)
                    if name and rid and rid in rels_map:
                        target = rels_map[rid].lstrip("/")
                        if not target.startswith("xl/"):
                            target = f"xl/{target}"
                        sheet_entries.append((name, target))

            archive_names = set(zf.namelist())
            for sheet_name, xml_path in sheet_entries:
                if xml_path not in archive_names:
                    continue
                xml_bytes = zf.read(xml_path)
                if b"mergeCell" not in xml_bytes:
                    continue
                ranges: list[MergedRange] = []
                for match in _MERGE_REF_RE.finditer(xml_bytes):
                    ref = match.group(1).decode("ascii")
                    min_col, min_row, max_col, max_row = range_boundaries(ref)
                    if (
                        isinstance(min_col, int)
                        and isinstance(min_row, int)
                        and isinstance(max_col, int)
                        and isinstance(max_row, int)
                    ):
                        ranges.append(
                            MergedRange(
                                min_row=min_row,
                                min_col=min_col,
                                max_row=max_row,
                                max_col=max_col,
                            )
                        )
                if ranges:
                    result[sheet_name] = ranges
    except Exception:
        return {}
    return result


def _classify_cell(val: str) -> str:
    cleaned = val.strip()
    if not cleaned:
        return "empty"
    if _DATE_RE.match(cleaned):
        return "date"
    if _NUMBER_RE.match(cleaned):
        return "number"
    norm = normalize_identifier(cleaned)
    if norm in _BOOL_VALUES:
        return "bool"
    if any(ch.isdigit() for ch in cleaned) and _CODE_RE.match(cleaned):
        return "code"
    return "text"


def _looks_like_attribute_label(val: str) -> bool:
    norm = normalize_identifier(val).rstrip(":.")
    if not norm:
        return False
    if norm in _ATTRIBUTE_LABEL_HINTS:
        return True
    # Match compound labels like "оплата / статус" or "номер договора"
    for part in re.split(r"[/,:()]+", norm):
        token = part.strip()
        if token in _ATTRIBUTE_LABEL_HINTS:
            return True
    return False


def _trim_grid(
    indexed_rows: Sequence[tuple[int, list[str]]],
) -> tuple[int, int, list[tuple[int, list[str]]]] | None:
    non_empty_rows: list[tuple[int, list[str]]] = []
    min_col: int | None = None
    max_col: int | None = None

    for row_num, cells in indexed_rows:
        stripped = [cell.strip() for cell in cells]
        non_empty_indices = [idx for idx, val in enumerate(stripped) if val != ""]
        if not non_empty_indices:
            continue
        row_min = non_empty_indices[0]
        row_max = non_empty_indices[-1]
        min_col = row_min if min_col is None else min(min_col, row_min)
        max_col = row_max if max_col is None else max(max_col, row_max)
        non_empty_rows.append((row_num, stripped))

    if not non_empty_rows or min_col is None or max_col is None:
        return None

    width = max_col - min_col + 1
    trimmed: list[tuple[int, list[str]]] = []
    for row_num, cells in non_empty_rows:
        sliced = cells[min_col : max_col + 1]
        if len(sliced) < width:
            sliced.extend([""] * (width - len(sliced)))
        trimmed.append((row_num, sliced))

    return min_col + 1, max_col + 1, trimmed


def _apply_vertical_merges_and_collect_header_merges(
    rows: list[tuple[int, list[str]]],
    col_start: int,
    width: int,
    merged_ranges: Sequence[MergedRange],
) -> tuple[
    list[tuple[int, list[str]]],
    list[tuple[int, int, int, int]],  # local (r_idx_start, c_start, r_idx_end, c_end) merges
]:
    """Map 1-based Excel merged ranges to local grid indices and propagate vertical data merges."""
    if not merged_ranges or not rows:
        return rows, []

    row_num_to_idx = {row_num: idx for idx, (row_num, _) in enumerate(rows)}
    row_nums = [row_num for row_num, _ in rows]
    col_end = col_start + width - 1

    local_merges: list[tuple[int, int, int, int]] = []
    mutable = [(rn, list(cells)) for rn, cells in rows]

    for mr in merged_ranges:
        if mr.max_col < col_start or mr.min_col > col_end:
            continue
        if mr.max_row < row_nums[0] or mr.min_row > row_nums[-1]:
            continue

        # Find covered local row indices
        covered_rows = [
            row_num_to_idx[rn] for rn in range(mr.min_row, mr.max_row + 1) if rn in row_num_to_idx
        ]
        if not covered_rows:
            continue

        r0, r1 = min(covered_rows), max(covered_rows)
        c0 = max(0, mr.min_col - col_start)
        c1 = min(width - 1, mr.max_col - col_start)
        if c0 > c1:
            continue
        local_merges.append((r0, c0, r1, c1))

    return mutable, local_merges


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


def _propagate_vertical_data_merges(
    rows: list[tuple[int, list[str]]],
    header_depth: int,
    local_merges: Sequence[tuple[int, int, int, int]],
) -> None:
    """Propagate vertical single-column merges in data rows downwards so every row is complete."""
    num_rows = len(rows)
    for r0, c0, r1, c1 in local_merges:
        if r1 < header_depth or r0 == r1 or c0 != c1:
            continue
        start_r = max(header_depth, r0)
        end_r = min(num_rows - 1, r1)
        if start_r >= end_r:
            continue
        top_val = rows[start_r][1][c0].strip()
        if not top_val:
            continue
        for r in range(start_r + 1, end_r + 1):
            if not rows[r][1][c0].strip():
                rows[r][1][c0] = top_val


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


@dataclass(frozen=True, slots=True)
class ParsedMarkdownTable:
    sheet_name: str | None
    caption: str | None
    headers: tuple[str, ...]
    rows: tuple[tuple[int, tuple[str, ...]], ...]  # (row_num, cell values)
    section_char_start: int
    header_char_end: int
    row_char_spans: tuple[tuple[int, int], ...]  # (char_start, char_end) per row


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
