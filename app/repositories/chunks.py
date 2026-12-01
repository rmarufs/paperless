from collections.abc import Sequence
from uuid import UUID

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.file import Chunk
from app.services.ingestion.types import ChunkDraft


class ChunkRepository:
    async def list_by_file_id(
        self,
        session: AsyncSession,
        user_id: UUID,
        file_id: UUID,
    ) -> list[Chunk]:
        stmt = (
            select(Chunk)
            .where(
                Chunk.user_id == user_id,
                Chunk.file_id == file_id,
            )
            .order_by(Chunk.position.asc())
        )
        result = await session.execute(stmt)
        return list(result.scalars().all())

    async def list_by_ids_for_file(
        self,
        session: AsyncSession,
        user_id: UUID,
        file_id: UUID,
        chunk_ids: Sequence[UUID],
    ) -> list[Chunk]:
        if not chunk_ids:
            return []
        stmt = (
            select(Chunk)
            .where(
                Chunk.user_id == user_id,
                Chunk.file_id == file_id,
                Chunk.id.in_(list(chunk_ids)),
            )
            .order_by(Chunk.position.asc())
        )
        result = await session.execute(stmt)
        return list(result.scalars().all())

    async def insert_for_file(
        self,
        session: AsyncSession,
        user_id: UUID,
        file_id: UUID,
        drafts: Sequence[ChunkDraft],
    ) -> list[Chunk]:
        rows = [
            Chunk(
                user_id=user_id,
                file_id=file_id,
                position=draft.position,
                content=draft.content,
                locator=dict(draft.locator),
            )
            for draft in drafts
        ]
        session.add_all(rows)
        await session.flush()
        return rows

    async def replace_for_file(
        self,
        session: AsyncSession,
        user_id: UUID,
        file_id: UUID,
        drafts: Sequence[ChunkDraft],
    ) -> list[Chunk]:
        await self.delete_by_file_id(session, user_id, file_id)
        return await self.insert_for_file(session, user_id, file_id, drafts)

    async def delete_by_ids(
        self,
        session: AsyncSession,
        user_id: UUID,
        chunk_ids: Sequence[UUID],
    ) -> None:
        if not chunk_ids:
            return
        stmt = delete(Chunk).where(
            Chunk.user_id == user_id,
            Chunk.id.in_(list(chunk_ids)),
        )
        await session.execute(stmt)

    async def delete_by_file_id(
        self,
        session: AsyncSession,
        user_id: UUID,
        file_id: UUID,
    ) -> None:
        stmt = delete(Chunk).where(
            Chunk.user_id == user_id,
            Chunk.file_id == file_id,
        )
        await session.execute(stmt)
