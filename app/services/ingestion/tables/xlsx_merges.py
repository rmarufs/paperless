import io
import re
import xml.etree.ElementTree as ET
import zipfile
from collections.abc import Sequence

from openpyxl.utils.cell import range_boundaries

from app.services.ingestion.tables.types import MergedRange

_MERGE_REF_RE = re.compile(rb'<mergeCell\b[^>]*\bref="([A-Z]+\d+:[A-Z]+\d+)"')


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
