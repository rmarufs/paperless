import re
from collections import Counter
from collections.abc import Sequence
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.i18n import DEFAULT_LANG, t
from app.db.models.file import File
from app.db.session import set_rls_user
from app.repositories.search import MAX_CHUNKS_PER_FILE, ChunkSearchRow, SearchRepository
from app.schemas.search import SearchHit

MAX_SEARCH_QUERY_LENGTH = 500
MIN_STRICT_HITS_BEFORE_OR = 3

_TOKEN_RE = re.compile(r"[^\W_]+(?:-[^\W_]+)*", re.UNICODE)

_search_repo = SearchRepository()


def _normalize_query(query: str) -> str:
    return query.strip()[:MAX_SEARCH_QUERY_LENGTH].strip()


def _extract_or_tokens(query: str) -> list[str]:
    seen: set[str] = set()
    tokens: list[str] = []
    for raw_tok in _TOKEN_RE.findall(query):
        tok = raw_tok.strip("-")
        if not tok:
            continue
        lowered = tok.lower()
        if lowered == "or" or lowered in seen:
            continue
        seen.add(lowered)
        tokens.append(tok)
    return tokens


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


def _to_search_hit(row: ChunkSearchRow, *, lang: str) -> SearchHit:
    return SearchHit(
        chunk_id=row.chunk_id,
        file_id=row.file_id,
        file_title=row.file_title,
        file_format=row.file_format,
        content=row.content,
        locator=row.locator,
        rank=row.rank,
        label=format_hit_label(row.file_title, row.locator, lang=lang),
    )


class SearchService:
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
        normalized = _normalize_query(query)
        if not normalized or limit <= 0:
            return []
        if file_ids is not None and len(file_ids) == 0:
            return []

        await set_rls_user(session, user_id)

        strict_rows = await _search_repo.search_chunks_strict(
            session,
            user_id,
            normalized,
            limit=limit,
            collection_id=collection_id,
            file_ids=file_ids,
            max_per_file=MAX_CHUNKS_PER_FILE,
        )

        merged: list[ChunkSearchRow] = list(strict_rows)
        if len(strict_rows) < MIN_STRICT_HITS_BEFORE_OR and len(merged) < limit:
            or_tokens = _extract_or_tokens(normalized)
            if len(or_tokens) >= 2:
                per_file_counts: Counter[UUID] = Counter(row.file_id for row in merged)
                seen_chunk_ids = [row.chunk_id for row in merged]
                or_rows = await _search_repo.search_chunks_or(
                    session,
                    user_id,
                    or_tokens,
                    limit=limit * 2,
                    collection_id=collection_id,
                    file_ids=file_ids,
                    exclude_chunk_ids=seen_chunk_ids,
                    max_per_file=MAX_CHUNKS_PER_FILE,
                )
                for row in or_rows:
                    if len(merged) >= limit:
                        break
                    if per_file_counts[row.file_id] >= MAX_CHUNKS_PER_FILE:
                        continue
                    per_file_counts[row.file_id] += 1
                    merged.append(row)

        return [_to_search_hit(row, lang=lang) for row in merged[:limit]]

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
