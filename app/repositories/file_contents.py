from collections.abc import Sequence
from typing import Any
from uuid import UUID

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.file import FileContent


class FileContentRepository:
    async def get_by_file_id(
        self,
        session: AsyncSession,
        user_id: UUID,
        file_id: UUID,
    ) -> FileContent | None:
        stmt = select(FileContent).where(
            FileContent.user_id == user_id,
            FileContent.file_id == file_id,
        )
        result = await session.execute(stmt)
        return result.scalar_one_or_none()

    async def get_markdown_by_file_ids(
        self,
        session: AsyncSession,
        user_id: UUID,
        file_ids: Sequence[UUID],
    ) -> dict[UUID, str]:
        if not file_ids:
            return {}
        stmt = select(FileContent.file_id, FileContent.markdown).where(
            FileContent.user_id == user_id,
            FileContent.file_id.in_(list(file_ids)),
        )
        result = await session.execute(stmt)
        return {row[0]: str(row[1]) for row in result.all()}

    async def upsert(
        self,
        session: AsyncSession,
        user_id: UUID,
        file_id: UUID,
        *,
        markdown: str,
        outline: list[dict[str, Any]],
        structure: dict[str, Any] | None = None,
    ) -> FileContent:
        existing = await self.get_by_file_id(session, user_id, file_id)
        if existing is not None:
            existing.markdown = markdown
            existing.outline = outline
            if structure is not None:
                existing.structure = structure
            await session.flush()
            return existing

        content = FileContent(
            file_id=file_id,
            user_id=user_id,
            markdown=markdown,
            outline=outline,
            structure=structure if structure is not None else {},
        )
        session.add(content)
        await session.flush()
        return content

    async def delete_by_file_id(
        self,
        session: AsyncSession,
        user_id: UUID,
        file_id: UUID,
    ) -> None:
        stmt = delete(FileContent).where(
            FileContent.user_id == user_id,
            FileContent.file_id == file_id,
        )
        await session.execute(stmt)
