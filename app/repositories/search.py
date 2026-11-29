from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from sqlalchemy import bindparam, select, text
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.file import File

MAX_CHUNKS_PER_FILE = 3
TITLE_WORD_SIMILARITY_THRESHOLD = 0.35


@dataclass(frozen=True, slots=True)
class ChunkSearchRow:
    chunk_id: UUID
    file_id: UUID
    file_title: str
    file_format: str
    content: str
    locator: dict[str, Any]
    rank: float


_STRICT_SEARCH_SQL = text(
    """
    WITH q AS (
        SELECT
            websearch_to_tsquery('russian', :query) AS q_ru,
            websearch_to_tsquery('english', :query) AS q_en,
            websearch_to_tsquery('simple', :query) AS q_simple
    ),
    combined AS (
        SELECT (q_ru || q_en || q_simple) AS tsq
        FROM q
        WHERE q_ru <> ''::tsquery AND q_en <> ''::tsquery
    ),
    ranked AS (
        SELECT
            c.id AS chunk_id,
            c.file_id AS file_id,
            f.title AS file_title,
            f.format AS file_format,
            c.content AS content,
            c.locator AS locator,
            c.position AS position,
            ts_rank_cd(c.tsv, combined.tsq, 1)::double precision AS rank,
            row_number() OVER (
                PARTITION BY c.file_id
                ORDER BY ts_rank_cd(c.tsv, combined.tsq, 1) DESC, c.position ASC
            ) AS file_rn
        FROM app.chunks c
        JOIN app.files f
          ON f.id = c.file_id AND f.user_id = c.user_id
        CROSS JOIN combined
        WHERE c.user_id = :user_id
          AND f.user_id = :user_id
          AND f.status = 'ready'
          AND c.tsv @@ combined.tsq
          AND (CAST(:collection_id AS uuid) IS NULL OR f.collection_id = :collection_id)
          AND (CAST(:file_ids AS uuid[]) IS NULL OR c.file_id = ANY(:file_ids))
    )
    SELECT chunk_id, file_id, file_title, file_format, content, locator, rank
    FROM ranked
    WHERE file_rn <= :max_per_file
    ORDER BY rank DESC, file_rn ASC, position ASC
    LIMIT :limit
    """
).bindparams(
    bindparam("user_id", type_=PG_UUID(as_uuid=True)),
    bindparam("collection_id", type_=PG_UUID(as_uuid=True)),
    bindparam("file_ids", type_=ARRAY(PG_UUID(as_uuid=True))),
)

_OR_SEARCH_SQL = text(
    """
    WITH meaningful_tokens AS (
        SELECT tok
        FROM unnest(CAST(:tokens AS text[])) AS tok
        WHERE websearch_to_tsquery('russian', tok) <> ''::tsquery
          AND websearch_to_tsquery('english', tok) <> ''::tsquery
    ),
    or_text AS (
        SELECT string_agg(tok, ' OR ') AS expr
        FROM meaningful_tokens
    ),
    combined AS (
        SELECT (
            websearch_to_tsquery('russian', expr)
            || websearch_to_tsquery('english', expr)
            || websearch_to_tsquery('simple', expr)
        ) AS tsq
        FROM or_text
        WHERE expr IS NOT NULL
    ),
    ranked AS (
        SELECT
            c.id AS chunk_id,
            c.file_id AS file_id,
            f.title AS file_title,
            f.format AS file_format,
            c.content AS content,
            c.locator AS locator,
            c.position AS position,
            ts_rank_cd(c.tsv, combined.tsq, 1)::double precision AS rank,
            row_number() OVER (
                PARTITION BY c.file_id
                ORDER BY ts_rank_cd(c.tsv, combined.tsq, 1) DESC, c.position ASC
            ) AS file_rn
        FROM app.chunks c
        JOIN app.files f
          ON f.id = c.file_id AND f.user_id = c.user_id
        CROSS JOIN combined
        WHERE c.user_id = :user_id
          AND f.user_id = :user_id
          AND f.status = 'ready'
          AND c.tsv @@ combined.tsq
          AND (CAST(:collection_id AS uuid) IS NULL OR f.collection_id = :collection_id)
          AND (CAST(:file_ids AS uuid[]) IS NULL OR c.file_id = ANY(:file_ids))
          AND (CAST(:exclude_chunk_ids AS uuid[]) IS NULL OR NOT (c.id = ANY(:exclude_chunk_ids)))
    )
    SELECT chunk_id, file_id, file_title, file_format, content, locator, rank
    FROM ranked
    WHERE file_rn <= :max_per_file
    ORDER BY rank DESC, file_rn ASC, position ASC
    LIMIT :limit
    """
).bindparams(
    bindparam("user_id", type_=PG_UUID(as_uuid=True)),
    bindparam("collection_id", type_=PG_UUID(as_uuid=True)),
    bindparam("file_ids", type_=ARRAY(PG_UUID(as_uuid=True))),
    bindparam("exclude_chunk_ids", type_=ARRAY(PG_UUID(as_uuid=True))),
)

_TITLE_SEARCH_SQL = text(
    """
    SELECT f.id
    FROM app.files f
    WHERE f.user_id = :user_id
      AND (CAST(:collection_id AS uuid) IS NULL OR f.collection_id = :collection_id)
      AND (
          f.title ILIKE :ilike_pattern ESCAPE '\\'
          OR word_similarity(lower(:query), lower(f.title)) >= :sim_threshold
          OR lower(f.title) % lower(:query)
      )
    ORDER BY
        (f.title ILIKE :ilike_pattern ESCAPE '\\') DESC,
        GREATEST(
            word_similarity(lower(:query), lower(f.title)),
            similarity(lower(:query), lower(f.title))
        ) DESC,
        f.created_at DESC,
        f.id DESC
    """
).bindparams(
    bindparam("user_id", type_=PG_UUID(as_uuid=True)),
    bindparam("collection_id", type_=PG_UUID(as_uuid=True)),
)


def _escape_ilike(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


class SearchRepository:
    async def search_chunks_strict(
        self,
        session: AsyncSession,
        user_id: UUID,
        query: str,
        *,
        limit: int,
        collection_id: UUID | None = None,
        file_ids: Sequence[UUID] | None = None,
        max_per_file: int = MAX_CHUNKS_PER_FILE,
    ) -> list[ChunkSearchRow]:
        file_ids_param = list(file_ids) if file_ids is not None else None
        result = await session.execute(
            _STRICT_SEARCH_SQL,
            {
                "user_id": user_id,
                "query": query,
                "collection_id": collection_id,
                "file_ids": file_ids_param,
                "max_per_file": max_per_file,
                "limit": limit,
            },
        )
        return [
            ChunkSearchRow(
                chunk_id=row.chunk_id,
                file_id=row.file_id,
                file_title=str(row.file_title),
                file_format=str(row.file_format),
                content=str(row.content),
                locator=dict(row.locator) if isinstance(row.locator, dict) else {},
                rank=float(row.rank),
            )
            for row in result.all()
        ]

    async def search_chunks_or(
        self,
        session: AsyncSession,
        user_id: UUID,
        tokens: Sequence[str],
        *,
        limit: int,
        collection_id: UUID | None = None,
        file_ids: Sequence[UUID] | None = None,
        exclude_chunk_ids: Sequence[UUID] | None = None,
        max_per_file: int = MAX_CHUNKS_PER_FILE,
    ) -> list[ChunkSearchRow]:
        if not tokens:
            return []
        file_ids_param = list(file_ids) if file_ids is not None else None
        exclude_param = list(exclude_chunk_ids) if exclude_chunk_ids else None
        result = await session.execute(
            _OR_SEARCH_SQL,
            {
                "user_id": user_id,
                "tokens": list(tokens),
                "collection_id": collection_id,
                "file_ids": file_ids_param,
                "exclude_chunk_ids": exclude_param,
                "max_per_file": max_per_file,
                "limit": limit,
            },
        )
        return [
            ChunkSearchRow(
                chunk_id=row.chunk_id,
                file_id=row.file_id,
                file_title=str(row.file_title),
                file_format=str(row.file_format),
                content=str(row.content),
                locator=dict(row.locator) if isinstance(row.locator, dict) else {},
                rank=float(row.rank),
            )
            for row in result.all()
        ]

    async def search_files_by_title(
        self,
        session: AsyncSession,
        user_id: UUID,
        query: str,
        *,
        collection_id: UUID | None = None,
    ) -> list[File]:
        ilike_pattern = f"%{_escape_ilike(query)}%"
        result = await session.execute(
            _TITLE_SEARCH_SQL,
            {
                "user_id": user_id,
                "query": query,
                "collection_id": collection_id,
                "ilike_pattern": ilike_pattern,
                "sim_threshold": TITLE_WORD_SIMILARITY_THRESHOLD,
            },
        )
        ordered_ids = [row.id for row in result.all()]
        if not ordered_ids:
            return []

        files_result = await session.execute(
            select(File).where(
                File.user_id == user_id,
                File.id.in_(ordered_ids),
            )
        )
        by_id = {f.id: f for f in files_result.scalars().all()}
        return [by_id[fid] for fid in ordered_ids if fid in by_id]
