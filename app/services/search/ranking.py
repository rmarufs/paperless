from collections.abc import Sequence
from typing import Any
from uuid import UUID

from app.core.i18n import DEFAULT_LANG, t
from app.repositories.search import ChunkSearchRow
from app.schemas.search import SearchHit

MAX_SEARCH_QUERY_LENGTH = 500
MIN_STRICT_HITS_BEFORE_OR = 3
RRF_K = 60.0
PRIMARY_TRIGRAM_THRESHOLD = 0.55
RELAXED_TRIGRAM_THRESHOLD = 0.42
# Minimum RRF score (~0.00623): accepts strict FTS, exact codes, primary trigram,
# relaxed OR, and top relaxed-trigram hits while rejecting lone weak prefix/tail noise.
MIN_RELEVANT_HIT_SCORE = 0.38 / (RRF_K + 1.0)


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


def filter_relevant_hits(
    hits: Sequence[SearchHit],
    *,
    min_score: float = MIN_RELEVANT_HIT_SCORE,
) -> list[SearchHit]:
    """Keep only search hits whose ranking score clears the relevance threshold."""
    return [hit for hit in hits if hit.rank >= min_score]
