from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from sqlalchemy import and_, bindparam, select, text
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.text_norm import normalize_search_text
from app.db.models.file import Chunk, File, FileContent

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
    total_matches: int = 0


@dataclass(frozen=True, slots=True)
class FileStructureRow:
    file_id: UUID
    title: str
    format: str
    markdown: str
    outline: list[dict[str, Any]]
    structure: dict[str, Any]


@dataclass(frozen=True, slots=True)
class FileTablePayload:
    file_id: UUID
    title: str
    format: str
    markdown: str
    structure: dict[str, Any]
    chunks: list[Chunk]


_STRICT_SEARCH_SQL = text(
    """
    WITH q AS (
        SELECT
            NULLIF(websearch_to_tsquery('russian', :raw_query), ''::tsquery) AS q_ru,
            NULLIF(websearch_to_tsquery('english', :raw_query), ''::tsquery) AS q_en,
            NULLIF(websearch_to_tsquery('simple', :norm_query), ''::tsquery) AS q_simple
    ),
    combined AS (
        SELECT (
            COALESCE(q_ru, ''::tsquery)
            || COALESCE(q_en, ''::tsquery)
            || COALESCE(q_simple, ''::tsquery)
        ) AS tsq
        FROM q
        WHERE q_ru IS NOT NULL OR q_en IS NOT NULL OR q_simple IS NOT NULL
    ),
    matched AS (
        SELECT
            c.id AS chunk_id,
            c.file_id AS file_id,
            f.title AS file_title,
            f.format AS file_format,
            c.content AS content,
            c.locator AS locator,
            c.position AS position,
            ts_rank_cd(c.tsv, combined.tsq, 1)::double precision AS rank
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
    SELECT
        chunk_id,
        file_id,
        file_title,
        file_format,
        content,
        locator,
        rank,
        COUNT(*) OVER ()::integer AS total_matches
    FROM matched
    ORDER BY rank DESC, position ASC
    LIMIT :limit
    """
).bindparams(
    bindparam("user_id", type_=PG_UUID(as_uuid=True)),
    bindparam("collection_id", type_=PG_UUID(as_uuid=True)),
    bindparam("file_ids", type_=ARRAY(PG_UUID(as_uuid=True))),
)

_OR_SEARCH_SQL = text(
    """
    WITH raw_expr AS (
        SELECT string_agg(tok, ' OR ') AS expr
        FROM unnest(CAST(:tokens AS text[])) AS tok
    ),
    q AS (
        SELECT
            NULLIF(websearch_to_tsquery('russian', expr), ''::tsquery) AS q_ru,
            NULLIF(websearch_to_tsquery('english', expr), ''::tsquery) AS q_en,
            NULLIF(websearch_to_tsquery('simple', expr), ''::tsquery) AS q_simple
        FROM raw_expr
        WHERE expr IS NOT NULL
    ),
    combined AS (
        SELECT (
            COALESCE(q_ru, ''::tsquery)
            || COALESCE(q_en, ''::tsquery)
            || COALESCE(q_simple, ''::tsquery)
        ) AS tsq
        FROM q
        WHERE q_ru IS NOT NULL OR q_en IS NOT NULL OR q_simple IS NOT NULL
    ),
    matched AS (
        SELECT
            c.id AS chunk_id,
            c.file_id AS file_id,
            f.title AS file_title,
            f.format AS file_format,
            c.content AS content,
            c.locator AS locator,
            c.position AS position,
            ts_rank_cd(c.tsv, combined.tsq, 1)::double precision AS rank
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
    SELECT
        chunk_id,
        file_id,
        file_title,
        file_format,
        content,
        locator,
        rank,
        COUNT(*) OVER ()::integer AS total_matches
    FROM matched
    ORDER BY rank DESC, position ASC
    LIMIT :limit
    """
).bindparams(
    bindparam("user_id", type_=PG_UUID(as_uuid=True)),
    bindparam("collection_id", type_=PG_UUID(as_uuid=True)),
    bindparam("file_ids", type_=ARRAY(PG_UUID(as_uuid=True))),
    bindparam("exclude_chunk_ids", type_=ARRAY(PG_UUID(as_uuid=True))),
)

_EXACT_TOKENS_SQL = text(
    """
    WITH matched AS (
        SELECT
            c.id AS chunk_id,
            c.file_id AS file_id,
            f.title AS file_title,
            f.format AS file_format,
            c.content AS content,
            c.locator AS locator,
            c.position AS position,
            (
                SELECT COUNT(*)::double precision
                FROM unnest(CAST(:patterns AS text[])) AS pat
                WHERE c.normalized_content ILIKE pat ESCAPE '\\'
            ) AS rank
        FROM app.chunks c
        JOIN app.files f
          ON f.id = c.file_id AND f.user_id = c.user_id
        WHERE c.user_id = :user_id
          AND f.user_id = :user_id
          AND f.status = 'ready'
          AND c.normalized_content ILIKE ANY(CAST(:patterns AS text[]))
          AND (CAST(:collection_id AS uuid) IS NULL OR f.collection_id = :collection_id)
          AND (CAST(:file_ids AS uuid[]) IS NULL OR c.file_id = ANY(:file_ids))
    )
    SELECT
        chunk_id,
        file_id,
        file_title,
        file_format,
        content,
        locator,
        rank,
        COUNT(*) OVER ()::integer AS total_matches
    FROM matched
    WHERE rank > 0
    ORDER BY rank DESC, position ASC
    LIMIT :limit
    """
).bindparams(
    bindparam("user_id", type_=PG_UUID(as_uuid=True)),
    bindparam("collection_id", type_=PG_UUID(as_uuid=True)),
    bindparam("file_ids", type_=ARRAY(PG_UUID(as_uuid=True))),
)

_TRIGRAM_SEARCH_SQL = text(
    """
    WITH token_hits AS (
        SELECT
            c.id AS chunk_id,
            COUNT(DISTINCT t.tok)::double precision AS matched_tokens,
            AVG(strict_word_similarity(t.tok, c.normalized_content))::double precision AS avg_sim,
            MAX(strict_word_similarity(t.tok, c.normalized_content))::double precision AS max_sim
        FROM unnest(CAST(:tokens AS text[])) AS t(tok)
        JOIN app.chunks c
          ON t.tok <<% c.normalized_content
        JOIN app.files f
          ON f.id = c.file_id AND f.user_id = c.user_id
        WHERE c.user_id = :user_id
          AND f.user_id = :user_id
          AND f.status = 'ready'
          AND (CAST(:collection_id AS uuid) IS NULL OR f.collection_id = :collection_id)
          AND (CAST(:file_ids AS uuid[]) IS NULL OR c.file_id = ANY(:file_ids))
        GROUP BY c.id
    )
    SELECT
        c.id AS chunk_id,
        c.file_id AS file_id,
        f.title AS file_title,
        f.format AS file_format,
        c.content AS content,
        c.locator AS locator,
        (th.matched_tokens + th.avg_sim + 0.5 * th.max_sim)::double precision AS rank,
        COUNT(*) OVER ()::integer AS total_matches
    FROM token_hits th
    JOIN app.chunks c
      ON c.id = th.chunk_id AND c.user_id = :user_id
    JOIN app.files f
      ON f.id = c.file_id AND f.user_id = c.user_id
    ORDER BY th.matched_tokens DESC, th.avg_sim DESC, c.position ASC
    LIMIT :limit
    """
).bindparams(
    bindparam("user_id", type_=PG_UUID(as_uuid=True)),
    bindparam("collection_id", type_=PG_UUID(as_uuid=True)),
    bindparam("file_ids", type_=ARRAY(PG_UUID(as_uuid=True))),
)

_TITLE_SEARCH_SQL = text(
    """
    SELECT f.id
    FROM app.files f
    WHERE f.user_id = :user_id
      AND (CAST(:collection_id AS uuid) IS NULL OR f.collection_id = :collection_id)
      AND (
          f.title ILIKE :raw_ilike ESCAPE '\\'
          OR app.normalize_search_text(f.title) ILIKE :norm_ilike ESCAPE '\\'
          OR word_similarity(:norm_query, app.normalize_search_text(f.title)) >= :sim_threshold
          OR app.normalize_search_text(f.title) % :norm_query
      )
    ORDER BY
        (
            f.title ILIKE :raw_ilike ESCAPE '\\'
            OR app.normalize_search_text(f.title) ILIKE :norm_ilike ESCAPE '\\'
        ) DESC,
        GREATEST(
            word_similarity(:norm_query, app.normalize_search_text(f.title)),
            similarity(:norm_query, app.normalize_search_text(f.title))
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


def _rows_from_result(rows: Sequence[Any]) -> list[ChunkSearchRow]:
    return [
        ChunkSearchRow(
            chunk_id=row.chunk_id,
            file_id=row.file_id,
            file_title=str(row.file_title),
            file_format=str(row.file_format),
            content=str(row.content),
            locator=dict(row.locator) if isinstance(row.locator, dict) else {},
            rank=float(row.rank),
            total_matches=int(row.total_matches),
        )
        for row in rows
    ]


class SearchRepository:
    async def search_chunks_strict(
        self,
        session: AsyncSession,
        user_id: UUID,
        raw_query: str,
        *,
        norm_query: str | None = None,
        limit: int,
        collection_id: UUID | None = None,
        file_ids: Sequence[UUID] | None = None,
    ) -> list[ChunkSearchRow]:
        file_ids_param = list(file_ids) if file_ids is not None else None
        effective_norm = norm_query if norm_query is not None else normalize_search_text(raw_query)
        result = await session.execute(
            _STRICT_SEARCH_SQL,
            {
                "user_id": user_id,
                "raw_query": raw_query,
                "norm_query": effective_norm,
                "collection_id": collection_id,
                "file_ids": file_ids_param,
                "limit": limit,
            },
        )
        return _rows_from_result(result.all())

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
                "limit": limit,
            },
        )
        return _rows_from_result(result.all())

    async def search_chunks_exact(
        self,
        session: AsyncSession,
        user_id: UUID,
        tokens: Sequence[str],
        *,
        limit: int,
        collection_id: UUID | None = None,
        file_ids: Sequence[UUID] | None = None,
    ) -> list[ChunkSearchRow]:
        patterns = [f"%{_escape_ilike(tok)}%" for tok in tokens if tok]
        if not patterns:
            return []
        file_ids_param = list(file_ids) if file_ids is not None else None
        result = await session.execute(
            _EXACT_TOKENS_SQL,
            {
                "user_id": user_id,
                "patterns": patterns,
                "collection_id": collection_id,
                "file_ids": file_ids_param,
                "limit": limit,
            },
        )
        return _rows_from_result(result.all())

    async def search_chunks_trigram(
        self,
        session: AsyncSession,
        user_id: UUID,
        tokens: Sequence[str],
        *,
        limit: int,
        threshold: float = 0.50,
        collection_id: UUID | None = None,
        file_ids: Sequence[UUID] | None = None,
    ) -> list[ChunkSearchRow]:
        cleaned = [tok for tok in tokens if len(tok) >= 3][:8]
        if not cleaned:
            return []
        await session.execute(
            text("SELECT set_config('pg_trgm.strict_word_similarity_threshold', :val, true)"),
            {"val": f"{threshold:.2f}"},
        )
        file_ids_param = list(file_ids) if file_ids is not None else None
        result = await session.execute(
            _TRIGRAM_SEARCH_SQL,
            {
                "user_id": user_id,
                "tokens": cleaned,
                "collection_id": collection_id,
                "file_ids": file_ids_param,
                "limit": limit,
            },
        )
        return _rows_from_result(result.all())

    async def search_files_by_title(
        self,
        session: AsyncSession,
        user_id: UUID,
        query: str,
        *,
        collection_id: UUID | None = None,
        ready_only: bool = False,
    ) -> list[File]:
        raw_ilike = f"%{_escape_ilike(query)}%"
        norm_query = normalize_search_text(query)
        norm_ilike = f"%{_escape_ilike(norm_query)}%"
        result = await session.execute(
            _TITLE_SEARCH_SQL,
            {
                "user_id": user_id,
                "raw_ilike": raw_ilike,
                "norm_ilike": norm_ilike,
                "norm_query": norm_query,
                "collection_id": collection_id,
                "sim_threshold": TITLE_WORD_SIMILARITY_THRESHOLD,
            },
        )
        ordered_ids = [row.id for row in result.all()]
        if not ordered_ids:
            return []

        stmt = select(File).where(
            File.user_id == user_id,
            File.id.in_(ordered_ids),
        )
        if ready_only:
            stmt = stmt.where(File.status == "ready")
        files_result = await session.execute(stmt)
        by_id = {f.id: f for f in files_result.scalars().all()}
        return [by_id[fid] for fid in ordered_ids if fid in by_id]

    async def list_ready_files_with_structure(
        self,
        session: AsyncSession,
        user_id: UUID,
        *,
        file_ids: Sequence[UUID] | None = None,
        limit: int = 50,
    ) -> list[FileStructureRow]:
        stmt = (
            select(
                File.id,
                File.title,
                File.format,
                FileContent.markdown,
                FileContent.outline,
                FileContent.structure,
            )
            .join(
                FileContent,
                and_(
                    FileContent.file_id == File.id,
                    FileContent.user_id == File.user_id,
                ),
            )
            .where(
                File.user_id == user_id,
                File.status == "ready",
            )
            .order_by(File.created_at.desc(), File.id.desc())
            .limit(limit)
        )
        if file_ids is not None:
            if not file_ids:
                return []
            stmt = stmt.where(File.id.in_(list(file_ids)))

        result = await session.execute(stmt)
        return [
            FileStructureRow(
                file_id=row.id,
                title=str(row.title),
                format=str(row.format),
                markdown=str(row.markdown or ""),
                outline=list(row.outline) if isinstance(row.outline, list) else [],
                structure=dict(row.structure) if isinstance(row.structure, dict) else {},
            )
            for row in result.all()
        ]

    async def get_file_table_payload(
        self,
        session: AsyncSession,
        user_id: UUID,
        file_id: UUID,
    ) -> FileTablePayload | None:
        file_stmt = (
            select(File, FileContent)
            .join(
                FileContent,
                and_(
                    FileContent.file_id == File.id,
                    FileContent.user_id == File.user_id,
                ),
            )
            .where(
                File.user_id == user_id,
                File.id == file_id,
                File.status == "ready",
            )
        )
        res = await session.execute(file_stmt)
        pair = res.first()
        if pair is None:
            return None
        file_row, content_row = pair

        chunks_stmt = (
            select(Chunk)
            .where(
                Chunk.user_id == user_id,
                Chunk.file_id == file_id,
            )
            .order_by(Chunk.position.asc())
        )
        chunks_res = await session.execute(chunks_stmt)
        chunks = list(chunks_res.scalars().all())
        return FileTablePayload(
            file_id=file_row.id,
            title=str(file_row.title),
            format=str(file_row.format),
            markdown=str(content_row.markdown or ""),
            structure=dict(content_row.structure)
            if isinstance(content_row.structure, dict)
            else {},
            chunks=chunks,
        )
