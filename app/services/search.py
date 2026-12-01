import re
from collections import Counter
from collections.abc import Sequence
from typing import Any, Literal
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.i18n import DEFAULT_LANG, t
from app.core.text_norm import (
    extract_exact_tokens,
    extract_query_tokens,
    is_stopword_or_punctuation_only,
    normalize_identifier,
    normalize_search_text,
)
from app.db.models.file import Chunk, File
from app.db.session import set_rls_user
from app.repositories.search import (
    MAX_CHUNKS_PER_FILE,
    ChunkSearchRow,
    FileStructureRow,
    SearchRepository,
)
from app.schemas.search import (
    FileStructureItem,
    FileStructureResponse,
    SearchHit,
    SearchResult,
    TableColumnHint,
    TableFilter,
    TableQueryResult,
    TableQueryRow,
    TableStructureSummary,
)
from app.services.ingestion.tables import (
    ParsedMarkdownTable,
    build_document_structure,
    parse_markdown_tables,
)

MAX_SEARCH_QUERY_LENGTH = 500
MIN_STRICT_HITS_BEFORE_OR = 3
RRF_K = 60.0
PRIMARY_TRIGRAM_THRESHOLD = 0.55
RELAXED_TRIGRAM_THRESHOLD = 0.42
DEFAULT_TABLE_QUERY_LIMIT = 25
MAX_TABLE_QUERY_LIMIT = 50

_EMPTY_VALUE_SYNONYMS: frozenset[str] = frozenset(
    {"", "-", "—", "–", "n/a", "na", "null", "none", "пусто", "отсутствует", "нет данных"}
)
_NUMERIC_CLEAN_RE = re.compile(r"[\s\u00a0]")
_CELL_RANGE_ROW_RE = re.compile(r"^[A-Z]+(\d+):[A-Z]+(\d+)$", re.IGNORECASE)

_search_repo = SearchRepository()


def _normalize_query(query: str) -> str:
    return query.strip()[:MAX_SEARCH_QUERY_LENGTH].strip()


def _is_alphabetic_word(token: str) -> bool:
    return any(ch.isalpha() for ch in token) and not any(ch.isdigit() for ch in token)


def format_hit_label(
    file_title: str,
    locator: dict[str, Any],
    *,
    lang: str = DEFAULT_LANG,
) -> str:
    """Format localized human-readable citation label from file title and chunk locator."""
    kind = locator.get("kind")

    if kind == "pdf":
        page_from = locator.get("page_from")
        page_to = locator.get("page_to", page_from)
        if isinstance(page_from, int):
            if isinstance(page_to, int) and page_to != page_from:
                return t("search.label.pdf_pages", lang).format(
                    title=file_title,
                    page_from=page_from,
                    page_to=page_to,
                )
            return t("search.label.pdf_page", lang).format(
                title=file_title,
                page=page_from,
            )

    if kind == "sheet":
        sheet = str(locator.get("sheet") or "").strip()
        cell_range = str(locator.get("range") or "").strip()
        if sheet and cell_range:
            return t("search.label.sheet_range", lang).format(
                title=file_title,
                sheet=sheet,
                range=cell_range,
            )
        if sheet:
            return t("search.label.sheet_only", lang).format(
                title=file_title,
                sheet=sheet,
            )

    if kind == "rows":
        row_from = locator.get("row_from")
        row_to = locator.get("row_to", row_from)
        if isinstance(row_from, int):
            if isinstance(row_to, int) and row_to != row_from:
                return t("search.label.csv_rows", lang).format(
                    title=file_title,
                    row_from=row_from,
                    row_to=row_to,
                )
            return t("search.label.csv_row", lang).format(
                title=file_title,
                row=row_from,
            )

    if kind == "section":
        heading = str(locator.get("heading") or "").strip()
        if heading:
            return t("search.label.section", lang).format(
                title=file_title,
                heading=heading,
            )

    return file_title


def _to_search_hit(
    row: ChunkSearchRow, *, rank_override: float | None = None, lang: str
) -> SearchHit:
    return SearchHit(
        chunk_id=row.chunk_id,
        file_id=row.file_id,
        file_title=row.file_title,
        file_format=row.file_format,
        content=row.content,
        locator=row.locator,
        rank=rank_override if rank_override is not None else row.rank,
        label=format_hit_label(row.file_title, row.locator, lang=lang),
    )


def _fuse_rrf(
    ranked_lists: Sequence[tuple[Sequence[ChunkSearchRow], float]],
) -> list[tuple[ChunkSearchRow, float]]:
    """Combine multiple ranked candidate lists using weighted Reciprocal Rank Fusion."""
    scores: dict[UUID, float] = {}
    rows_by_id: dict[UUID, ChunkSearchRow] = {}
    first_seen_order: dict[UUID, int] = {}

    for rows, weight in ranked_lists:
        if weight <= 0:
            continue
        for idx, row in enumerate(rows, start=1):
            cid = row.chunk_id
            if cid not in rows_by_id:
                rows_by_id[cid] = row
                first_seen_order[cid] = len(first_seen_order)
            scores[cid] = scores.get(cid, 0.0) + weight / (RRF_K + idx)

    ordered_ids = sorted(
        scores.keys(),
        key=lambda cid: (-scores[cid], first_seen_order[cid]),
    )
    return [(rows_by_id[cid], scores[cid]) for cid in ordered_ids]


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


class SearchService:
    async def resolve_file_ids(
        self,
        session: AsyncSession,
        user_id: UUID,
        file_query: str,
    ) -> list[File]:
        cleaned = _normalize_query(file_query)
        if not cleaned:
            return []
        await set_rls_user(session, user_id)

        try:
            parsed_uuid = UUID(cleaned)
        except ValueError:
            parsed_uuid = None

        if parsed_uuid is not None:
            rows = await _search_repo.list_ready_files_with_structure(
                session,
                user_id,
                file_ids=[parsed_uuid],
                limit=1,
            )
            if rows:
                found = await _search_repo.search_files_by_title(
                    session,
                    user_id,
                    rows[0].title,
                    ready_only=True,
                )
                return [f for f in found if f.id == parsed_uuid]

        return await _search_repo.search_files_by_title(
            session,
            user_id,
            cleaned,
            ready_only=True,
        )

    async def search_chunks_detailed(
        self,
        session: AsyncSession,
        user_id: UUID,
        query: str,
        *,
        limit: int = 8,
        collection_id: UUID | None = None,
        file_ids: Sequence[UUID] | None = None,
        lang: str = DEFAULT_LANG,
    ) -> SearchResult:
        normalized = _normalize_query(query)
        if not normalized or limit <= 0:
            return SearchResult(hits=[], total_found=0, shown=0, mode="none")
        if file_ids is not None and len(file_ids) == 0:
            return SearchResult(hits=[], total_found=0, shown=0, mode="none")
        if is_stopword_or_punctuation_only(normalized):
            return SearchResult(hits=[], total_found=0, shown=0, mode="none")

        await set_rls_user(session, user_id)

        norm_query = normalize_search_text(normalized)
        exact_tokens = extract_exact_tokens(normalized)
        query_tokens = extract_query_tokens(normalized, drop_stopwords=True)
        if not query_tokens:
            query_tokens = extract_query_tokens(normalized, drop_stopwords=False)
        alpha_tokens = [tok for tok in query_tokens if _is_alphabetic_word(tok) and len(tok) >= 4]

        cand_limit = max(limit * 4, 32)
        max_per_file = (
            limit if (file_ids is not None and len(file_ids) == 1) else MAX_CHUNKS_PER_FILE
        )

        # Pass 1: Hybrid retrieval (Strict FTS + Exact Numbers/Dates/Codes + Primary Trigram)
        fts_strict_rows = await _search_repo.search_chunks_strict(
            session,
            user_id,
            normalized,
            norm_query=norm_query,
            limit=cand_limit,
            collection_id=collection_id,
            file_ids=file_ids,
        )

        exact_rows: list[ChunkSearchRow] = []
        if exact_tokens:
            exact_rows = await _search_repo.search_chunks_exact(
                session,
                user_id,
                exact_tokens,
                limit=cand_limit,
                collection_id=collection_id,
                file_ids=file_ids,
            )

        trgm_primary_rows: list[ChunkSearchRow] = []
        if alpha_tokens and not exact_tokens:
            # Run high-precision trigram channel for typos / partial words / declensions.
            trgm_primary_rows = await _search_repo.search_chunks_trigram(
                session,
                user_id,
                alpha_tokens,
                limit=cand_limit,
                threshold=PRIMARY_TRIGRAM_THRESHOLD,
                collection_id=collection_id,
                file_ids=file_ids,
            )
        elif alpha_tokens and not fts_strict_rows:
            trgm_primary_rows = await _search_repo.search_chunks_trigram(
                session,
                user_id,
                alpha_tokens,
                limit=cand_limit,
                threshold=PRIMARY_TRIGRAM_THRESHOLD,
                collection_id=collection_id,
                file_ids=file_ids,
            )

        ranked_channels: list[tuple[Sequence[ChunkSearchRow], float]] = []
        if fts_strict_rows:
            ranked_channels.append((fts_strict_rows, 1.0))
        if exact_rows:
            ranked_channels.append((exact_rows, 1.3))
        if trgm_primary_rows:
            ranked_channels.append((trgm_primary_rows, 0.55))

        mode: Literal["hybrid", "relaxed_or", "relaxed_fuzzy", "none"] = (
            "hybrid" if ranked_channels else "none"
        )
        max_channel_total = max(
            (rows[0].total_matches for rows, _ in ranked_channels if rows),
            default=0,
        )

        # Pass 2: Auto-relaxation to OR FTS when strict matches are scarce on multi-word queries
        strict_count = len({r.chunk_id for r in fts_strict_rows} | {r.chunk_id for r in exact_rows})
        if strict_count < MIN_STRICT_HITS_BEFORE_OR and len(query_tokens) >= 2:
            or_rows = await _search_repo.search_chunks_or(
                session,
                user_id,
                query_tokens,
                limit=cand_limit,
                collection_id=collection_id,
                file_ids=file_ids,
            )
            if or_rows:
                ranked_channels.append((or_rows, 0.45))
                max_channel_total = max(max_channel_total, or_rows[0].total_matches)
                if mode == "none" or strict_count == 0:
                    mode = "relaxed_or"

        # Pass 3: Deeper auto-relaxation (softer trigram + stem prefixes) if still nothing found
        if not ranked_channels:
            fuzzy_tokens = [
                tok for tok in query_tokens if _is_alphabetic_word(tok) and len(tok) >= 4
            ]
            if fuzzy_tokens:
                trgm_relaxed = await _search_repo.search_chunks_trigram(
                    session,
                    user_id,
                    fuzzy_tokens,
                    limit=cand_limit,
                    threshold=RELAXED_TRIGRAM_THRESHOLD,
                    collection_id=collection_id,
                    file_ids=file_ids,
                )
                if trgm_relaxed:
                    ranked_channels.append((trgm_relaxed, 0.4))
                    max_channel_total = max(max_channel_total, trgm_relaxed[0].total_matches)

            prefixes = [tok[: max(5, len(tok) - 2)] for tok in fuzzy_tokens if len(tok) >= 7]
            if prefixes:
                prefix_rows = await _search_repo.search_chunks_exact(
                    session,
                    user_id,
                    prefixes,
                    limit=cand_limit,
                    collection_id=collection_id,
                    file_ids=file_ids,
                )
                if prefix_rows:
                    ranked_channels.append((prefix_rows, 0.35))
                    max_channel_total = max(max_channel_total, prefix_rows[0].total_matches)

            if ranked_channels:
                mode = "relaxed_fuzzy"

        if not ranked_channels:
            return SearchResult(hits=[], total_found=0, shown=0, mode="none")

        fused = _fuse_rrf(ranked_channels)
        total_found = max(len(fused), max_channel_total)

        selected: list[SearchHit] = []
        per_file_counts: Counter[UUID] = Counter()
        for row, rrf_score in fused:
            if len(selected) >= limit:
                break
            if per_file_counts[row.file_id] >= max_per_file:
                continue
            per_file_counts[row.file_id] += 1
            selected.append(_to_search_hit(row, rank_override=rrf_score, lang=lang))

        return SearchResult(
            hits=selected,
            total_found=total_found,
            shown=len(selected),
            mode=mode,
        )

    async def search_chunks(
        self,
        session: AsyncSession,
        user_id: UUID,
        query: str,
        *,
        limit: int = 8,
        collection_id: UUID | None = None,
        file_ids: Sequence[UUID] | None = None,
        lang: str = DEFAULT_LANG,
    ) -> list[SearchHit]:
        result = await self.search_chunks_detailed(
            session,
            user_id,
            query,
            limit=limit,
            collection_id=collection_id,
            file_ids=file_ids,
            lang=lang,
        )
        return result.hits

    async def search_files_by_title(
        self,
        session: AsyncSession,
        user_id: UUID,
        query: str,
        *,
        collection_id: UUID | None = None,
    ) -> list[File]:
        normalized = _normalize_query(query)
        if not normalized:
            return []
        await set_rls_user(session, user_id)
        return await _search_repo.search_files_by_title(
            session,
            user_id,
            normalized,
            collection_id=collection_id,
        )

    async def get_file_structure(
        self,
        session: AsyncSession,
        user_id: UUID,
        *,
        file_query: str | None = None,
        limit: int = 20,
    ) -> FileStructureResponse:
        await set_rls_user(session, user_id)
        all_rows = await _search_repo.list_ready_files_with_structure(
            session,
            user_id,
            limit=100,
        )
        total_files = len(all_rows)
        if total_files == 0:
            return FileStructureResponse(files=[], total_files=0, shown_files=0)

        target_rows: list[FileStructureRow] = all_rows
        note: str | None = None
        if file_query and file_query.strip():
            matched_files = await self.resolve_file_ids(session, user_id, file_query)
            matched_ids = {f.id for f in matched_files}
            if matched_ids:
                order_map = {f.id: idx for idx, f in enumerate(matched_files)}
                target_rows = sorted(
                    [r for r in all_rows if r.file_id in matched_ids],
                    key=lambda r: order_map.get(r.file_id, 999),
                )
            else:
                norm_q = normalize_identifier(file_query)
                fallback = [r for r in all_rows if norm_q in normalize_identifier(r.title)]
                if fallback:
                    target_rows = fallback
                else:
                    note = (
                        f"Файл по запросу «{file_query.strip()}» не найден; "
                        "показан список доступных файлов."
                    )

        clamped_limit = max(1, min(limit, 50))
        selected = [_build_structure_item(r) for r in target_rows[:clamped_limit]]
        return FileStructureResponse(
            files=selected,
            total_files=total_files,
            shown_files=len(selected),
            note=note,
        )

    async def query_table(
        self,
        session: AsyncSession,
        user_id: UUID,
        *,
        file_query: str,
        sheet: str | None = None,
        filters: Sequence[TableFilter] = (),
        match: Literal["all", "any"] = "all",
        limit: int = DEFAULT_TABLE_QUERY_LIMIT,
        offset: int = 0,
        lang: str = DEFAULT_LANG,
    ) -> TableQueryResult:
        await set_rls_user(session, user_id)
        matched_files = await self.resolve_file_ids(session, user_id, file_query)

        if not matched_files:
            all_rows = await _search_repo.list_ready_files_with_structure(
                session, user_id, limit=50
            )
            available = [r.title for r in all_rows]
            return TableQueryResult(
                error=f"Файл «{file_query}» не найден.",
                hints=[f"Доступные файлы: {', '.join(available)}"] if available else [],
            )

        target_file = matched_files[0]
        payload = await _search_repo.get_file_table_payload(session, user_id, target_file.id)
        if payload is None:
            return TableQueryResult(error=f"Содержимое файла «{target_file.title}» недоступно.")

        header_row_nums: list[int] | None = None
        struct_tables = (
            payload.structure.get("tables") if isinstance(payload.structure, dict) else None
        )
        if isinstance(struct_tables, list) and struct_tables:
            header_row_nums = [
                max(
                    0,
                    int(
                        t_info.get(
                            "first_data_row",
                            int(t_info.get("header_row_num", 1))
                            + int(t_info.get("header_rows", 1)),
                        )
                    )
                    - 1,
                )
                for t_info in struct_tables
                if isinstance(t_info, dict)
            ]

        parsed_tables = parse_markdown_tables(
            payload.markdown,
            table_header_row_nums=header_row_nums,
        )
        if not parsed_tables:
            return TableQueryResult(
                file_id=payload.file_id,
                file_title=payload.title,
                error=f"В файле «{payload.title}» не найдено таблиц.",
            )

        available_sheets = [
            tbl.sheet_name or f"Таблица {idx + 1}" for idx, tbl in enumerate(parsed_tables)
        ]

        selected_table: ParsedMarkdownTable | None = None
        if sheet and sheet.strip():
            norm_sheet = normalize_identifier(sheet)
            for tbl in parsed_tables:
                if tbl.sheet_name and normalize_identifier(tbl.sheet_name) == norm_sheet:
                    selected_table = tbl
                    break
            if selected_table is None:
                for tbl in parsed_tables:
                    if tbl.sheet_name and norm_sheet in normalize_identifier(tbl.sheet_name):
                        selected_table = tbl
                        break
            if selected_table is None:
                return TableQueryResult(
                    file_id=payload.file_id,
                    file_title=payload.title,
                    available_sheets=available_sheets,
                    error=f"Лист «{sheet}» не найден в файле «{payload.title}».",
                    hints=[f"Доступные листы: {', '.join(available_sheets)}"],
                )
        elif len(parsed_tables) == 1:
            selected_table = parsed_tables[0]
        elif filters:
            # Auto-pick the sheet whose columns match the most filters.
            best_tbl: ParsedMarkdownTable = parsed_tables[0]
            best_hits = -1
            for tbl in parsed_tables:
                hits = sum(
                    1 for flt in filters if _match_column_index(flt.column, tbl.headers) is not None
                )
                if hits > best_hits:
                    best_hits = hits
                    best_tbl = tbl
            selected_table = best_tbl
        else:
            selected_table = parsed_tables[0]

        resolved_filters: list[tuple[int, str, TableFilter]] = []
        matched_filter_descs: list[str] = []
        for flt in filters:
            col_idx = _match_column_index(flt.column, selected_table.headers)
            if col_idx is None:
                return TableQueryResult(
                    file_id=payload.file_id,
                    file_title=payload.title,
                    sheet=selected_table.sheet_name,
                    available_sheets=available_sheets,
                    columns=list(selected_table.headers),
                    total_rows_in_table=len(selected_table.rows),
                    error=(
                        f"Столбец «{flt.column}» не найден на листе "
                        f"«{selected_table.sheet_name or 'таблица'}»."
                    ),
                    hints=[f"Доступные столбцы: {', '.join(selected_table.headers)}"],
                )
            col_name = selected_table.headers[col_idx]
            resolved_filters.append((col_idx, col_name, flt))
            val_repr = flt.values if flt.op == "in" else flt.value
            matched_filter_descs.append(
                f"{col_name} {flt.op}" + (f" {val_repr!r}" if val_repr is not None else "")
            )

        matched_entries: list[tuple[int, tuple[str, ...], int | None]] = []
        for idx, (row_num, vals) in enumerate(selected_table.rows):
            if not resolved_filters:
                matched = True
            else:
                outcomes = [
                    _evaluate_filter(vals[col_idx] if col_idx < len(vals) else "", flt)
                    for col_idx, _, flt in resolved_filters
                ]
                matched = all(outcomes) if match == "all" else any(outcomes)
            if matched:
                char_start = (
                    selected_table.row_char_spans[idx][0]
                    if idx < len(selected_table.row_char_spans)
                    else None
                )
                matched_entries.append((row_num, vals, char_start))

        clamped_limit = max(1, min(limit, MAX_TABLE_QUERY_LIMIT))
        clamped_offset = max(0, offset)
        total_matched = len(matched_entries)
        page_slice = matched_entries[clamped_offset : clamped_offset + clamped_limit]

        result_rows: list[TableQueryRow] = []
        for row_num, vals, char_start in page_slice:
            chunk = _find_chunk_for_row(
                payload.chunks,
                sheet_name=selected_table.sheet_name,
                row_num=row_num,
                char_start=char_start,
            )
            loc = dict(chunk.locator) if chunk and isinstance(chunk.locator, dict) else {}
            label = format_hit_label(payload.title, loc, lang=lang)
            row_dict = {
                col: (vals[i] if i < len(vals) else "")
                for i, col in enumerate(selected_table.headers)
            }
            result_rows.append(
                TableQueryRow(
                    row_num=row_num,
                    sheet=selected_table.sheet_name,
                    values=row_dict,
                    chunk_id=chunk.id if chunk is not None else None,
                    file_id=payload.file_id,
                    file_title=payload.title,
                    file_format=payload.format,
                    locator=loc,
                    label=label,
                )
            )

        hints: list[str] = []
        if total_matched == 0 and resolved_filters:
            for col_idx, col_name, _ in resolved_filters[:3]:
                counts: Counter[str] = Counter()
                for _, vals in selected_table.rows:
                    v = vals[col_idx].strip() if col_idx < len(vals) else ""
                    counts[v or "(пусто)"] += 1
                top_vals = ", ".join(f"«{v}» ({c})" for v, c in counts.most_common(8))
                hints.append(f"Значения в столбце «{col_name}»: {top_vals}")

        return TableQueryResult(
            file_id=payload.file_id,
            file_title=payload.title,
            sheet=selected_table.sheet_name,
            available_sheets=available_sheets,
            columns=list(selected_table.headers),
            total_rows_in_table=len(selected_table.rows),
            total_matched=total_matched,
            shown=len(result_rows),
            offset=clamped_offset,
            rows=result_rows,
            matched_filters=matched_filter_descs,
            hints=hints,
        )


_default_search_service = SearchService()


async def search_chunks(
    session: AsyncSession,
    user_id: UUID,
    query: str,
    *,
    limit: int = 8,
    collection_id: UUID | None = None,
    file_ids: Sequence[UUID] | None = None,
    lang: str = DEFAULT_LANG,
) -> list[SearchHit]:
    return await _default_search_service.search_chunks(
        session,
        user_id,
        query,
        limit=limit,
        collection_id=collection_id,
        file_ids=file_ids,
        lang=lang,
    )


async def search_chunks_detailed(
    session: AsyncSession,
    user_id: UUID,
    query: str,
    *,
    limit: int = 8,
    collection_id: UUID | None = None,
    file_ids: Sequence[UUID] | None = None,
    lang: str = DEFAULT_LANG,
) -> SearchResult:
    return await _default_search_service.search_chunks_detailed(
        session,
        user_id,
        query,
        limit=limit,
        collection_id=collection_id,
        file_ids=file_ids,
        lang=lang,
    )


async def search_files_by_title(
    session: AsyncSession,
    user_id: UUID,
    query: str,
    *,
    collection_id: UUID | None = None,
) -> list[File]:
    return await _default_search_service.search_files_by_title(
        session,
        user_id,
        query,
        collection_id=collection_id,
    )


async def get_file_structure(
    session: AsyncSession,
    user_id: UUID,
    *,
    file_query: str | None = None,
    limit: int = 20,
) -> FileStructureResponse:
    return await _default_search_service.get_file_structure(
        session,
        user_id,
        file_query=file_query,
        limit=limit,
    )


async def query_table(
    session: AsyncSession,
    user_id: UUID,
    *,
    file_query: str,
    sheet: str | None = None,
    filters: Sequence[TableFilter] = (),
    match: Literal["all", "any"] = "all",
    limit: int = DEFAULT_TABLE_QUERY_LIMIT,
    offset: int = 0,
    lang: str = DEFAULT_LANG,
) -> TableQueryResult:
    return await _default_search_service.query_table(
        session,
        user_id,
        file_query=file_query,
        sheet=sheet,
        filters=filters,
        match=match,
        limit=limit,
        offset=offset,
        lang=lang,
    )
