import re
from collections.abc import Sequence
from typing import Any, Literal

from app.core.text_norm import extract_query_tokens, normalize_identifier
from app.db.models.file import Chunk
from app.repositories.search import FileStructureRow
from app.schemas.search import (
    FileStructureItem,
    TableColumnHint,
    TableFilter,
    TableStructureSummary,
)
from app.services.ingestion.tables import build_document_structure

DEFAULT_TABLE_QUERY_LIMIT = 25
MAX_TABLE_QUERY_LIMIT = 50

_EMPTY_VALUE_SYNONYMS: frozenset[str] = frozenset(
    {"", "-", "—", "–", "n/a", "na", "null", "none", "пусто", "отсутствует", "нет данных"}
)
_NUMERIC_CLEAN_RE = re.compile(r"[\s\u00a0]")
_CELL_RANGE_ROW_RE = re.compile(r"^[A-Z]+(\d+):[A-Z]+(\d+)$", re.IGNORECASE)


def _parse_float(raw: str | int | float | None) -> float | None:
    if raw is None:
        return None
    if isinstance(raw, bool):
        return None
    if isinstance(raw, (int, float)):
        return float(raw)
    cleaned = _NUMERIC_CLEAN_RE.sub("", raw.strip()).rstrip("%").replace(",", ".")
    if not cleaned:
        return None
    try:
        return float(cleaned)
    except ValueError:
        return None


def _is_empty_cell(val: str) -> bool:
    return normalize_identifier(val) in _EMPTY_VALUE_SYNONYMS


def _values_equal(cell_val: str, target_val: str | int | float | None) -> bool:
    if target_val is None:
        return _is_empty_cell(cell_val)
    target_str = str(target_val).strip()
    if target_str == "":
        return _is_empty_cell(cell_val)

    norm_cell = normalize_identifier(cell_val)
    norm_target = normalize_identifier(target_str)
    if norm_cell == norm_target:
        return True

    cell_num = _parse_float(cell_val)
    target_num = _parse_float(target_val)
    if cell_num is not None and target_num is not None:
        return abs(cell_num - target_num) < 1e-9
    return False


def _match_column_index(column_query: str, headers: Sequence[str]) -> int | None:
    norm_q = normalize_identifier(column_query)
    if not norm_q:
        return None

    norm_headers = [normalize_identifier(h) for h in headers]

    # 1. Exact normalized column name match
    for idx, nh in enumerate(norm_headers):
        if nh == norm_q:
            return idx

    # 2. Exact match on leaf segment after " / " (e.g. "статус" -> "оплата / статус")
    for idx, nh in enumerate(norm_headers):
        parts = [p.strip() for p in nh.split("/")]
        if norm_q in parts:
            return idx

    # 3. Substring match (prefer shortest matching header)
    substr_candidates: list[tuple[int, int]] = []
    for idx, nh in enumerate(norm_headers):
        if norm_q in nh or (len(nh) >= 3 and nh in norm_q):
            substr_candidates.append((len(nh), idx))
    if substr_candidates:
        substr_candidates.sort()
        return substr_candidates[0][1]

    # 4. Token overlap match (e.g. "статус оплаты" vs "оплата / статус")
    q_tokens = set(extract_query_tokens(column_query, drop_stopwords=False))
    if q_tokens:
        best_idx: int | None = None
        best_overlap = 0
        for idx, h in enumerate(headers):
            h_tokens = set(extract_query_tokens(h, drop_stopwords=False))
            overlap = len(q_tokens & h_tokens)
            if overlap > best_overlap:
                best_overlap = overlap
                best_idx = idx
        if best_idx is not None and best_overlap > 0:
            return best_idx

    return None


def _evaluate_filter(cell_val: str, flt: TableFilter) -> bool:
    op = flt.op
    if op == "is_empty":
        return _is_empty_cell(cell_val)
    if op == "not_empty":
        return not _is_empty_cell(cell_val)
    if op == "eq":
        return _values_equal(cell_val, flt.value)
    if op == "neq":
        return not _values_equal(cell_val, flt.value)
    if op == "contains":
        if flt.value is None or str(flt.value).strip() == "":
            return _is_empty_cell(cell_val)
        return normalize_identifier(str(flt.value)) in normalize_identifier(cell_val)
    if op == "not_contains":
        if flt.value is None or str(flt.value).strip() == "":
            return not _is_empty_cell(cell_val)
        return normalize_identifier(str(flt.value)) not in normalize_identifier(cell_val)
    if op == "in":
        targets = (
            flt.values if flt.values is not None else ([flt.value] if flt.value is not None else [])
        )
        return any(_values_equal(cell_val, item) for item in targets)

    # Numeric comparisons: gt, gte, lt, lte
    cell_num = _parse_float(cell_val)
    target_num = _parse_float(flt.value)
    if cell_num is None or target_num is None:
        return False
    if op == "gt":
        return cell_num > target_num
    if op == "gte":
        return cell_num >= target_num
    if op == "lt":
        return cell_num < target_num
    if op == "lte":
        return cell_num <= target_num
    return False


def _extract_chunk_row_bounds(locator: dict[str, Any]) -> tuple[int | None, int | None]:
    r_from = locator.get("data_row_from", locator.get("row_from"))
    r_to = locator.get("data_row_to", locator.get("row_to"))
    if isinstance(r_from, int) and isinstance(r_to, int):
        return r_from, r_to
    cell_range = locator.get("range")
    if isinstance(cell_range, str):
        m = _CELL_RANGE_ROW_RE.match(cell_range.strip())
        if m:
            return int(m.group(1)), int(m.group(2))
    return None, None


def _find_chunk_for_row(
    chunks: Sequence[Chunk],
    *,
    sheet_name: str | None,
    row_num: int,
    char_start: int | None = None,
) -> Chunk | None:
    if not chunks:
        return None

    norm_sheet = normalize_identifier(sheet_name) if sheet_name else None
    same_sheet: list[Chunk] = []
    for ch in chunks:
        loc = ch.locator if isinstance(ch.locator, dict) else {}
        loc_sheet = str(loc.get("sheet") or "").strip()
        if norm_sheet is None or not loc_sheet or normalize_identifier(loc_sheet) == norm_sheet:
            same_sheet.append(ch)
    pool = same_sheet or list(chunks)

    # 1. Exact char_start containment (works for embedded Markdown tables in DOCX/PDF/TXT too)
    if char_start is not None:
        for ch in pool:
            loc = ch.locator if isinstance(ch.locator, dict) else {}
            cs, ce = loc.get("char_start"), loc.get("char_end")
            if isinstance(cs, int) and isinstance(ce, int) and cs <= char_start < ce:
                return ch

    # 2. Exact row range containment
    nearest: Chunk | None = None
    nearest_dist: int | None = None
    for ch in pool:
        loc = ch.locator if isinstance(ch.locator, dict) else {}
        r_from, r_to = _extract_chunk_row_bounds(loc)
        if r_from is not None and r_to is not None:
            if r_from <= row_num <= r_to:
                return ch
            dist = min(abs(row_num - r_from), abs(row_num - r_to))
            if nearest_dist is None or dist < nearest_dist:
                nearest_dist = dist
                nearest = ch

    return nearest or pool[0]


def _build_structure_item(row: FileStructureRow) -> FileStructureItem:
    raw_struct = row.structure
    if not raw_struct or "tables" not in raw_struct:
        raw_struct = build_document_structure(
            fmt=row.format,
            markdown=row.markdown,
            outline=row.outline,
            page_count=1,
        )

    tables_out: list[TableStructureSummary] = []
    for raw_tbl in raw_struct.get("tables", []):
        if not isinstance(raw_tbl, dict):
            continue
        raw_hints = raw_tbl.get("column_hints", {})
        parsed_hints: dict[str, list[TableColumnHint]] = {}
        if isinstance(raw_hints, dict):
            for col_name, items in raw_hints.items():
                if isinstance(items, list):
                    parsed_hints[str(col_name)] = [
                        TableColumnHint(
                            value=str(item.get("value", "")),
                            count=int(item.get("count", 0)),
                        )
                        for item in items
                        if isinstance(item, dict)
                    ]
        tables_out.append(
            TableStructureSummary(
                sheet=str(raw_tbl["sheet"]) if raw_tbl.get("sheet") else None,
                caption=str(raw_tbl["caption"]) if raw_tbl.get("caption") else None,
                columns=[str(c) for c in raw_tbl.get("columns", [])],
                row_count=int(raw_tbl.get("row_count", 0)),
                transposed=bool(raw_tbl.get("transposed", False)),
                header_rows=int(raw_tbl.get("header_rows", 1)),
                sample_rows=[
                    dict(sr) for sr in raw_tbl.get("sample_rows", []) if isinstance(sr, dict)
                ],
                column_hints=parsed_hints,
            )
        )

    kind_raw = raw_struct.get("kind")
    kind: Literal["tabular", "document"] = "tabular" if kind_raw == "tabular" else "document"
    headings = [str(h) for h in raw_struct.get("headings", []) if h]
    return FileStructureItem(
        file_id=row.file_id,
        title=row.title,
        format=row.format,
        kind=kind,
        page_count=int(raw_struct.get("page_count", 1)),
        headings=headings,
        tables=tables_out,
    )
