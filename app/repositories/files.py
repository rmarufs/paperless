from dataclasses import dataclass
from typing import Literal
from uuid import UUID

from sqlalchemy import and_, delete, func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.file import Collection, File


@dataclass(frozen=True, slots=True)
class RecentFileRow:
    file: File
    collection_name: str
    collection_is_default: bool


class FileRepository:
    async def lock_user_files(
        self,
        session: AsyncSession,
        user_id: UUID,
    ) -> None:
        await session.execute(
            text("SELECT pg_advisory_xact_lock(hashtext('app.files'), hashtext(:uid))"),
            {"uid": str(user_id)},
        )

    async def count_by_user(
        self,
        session: AsyncSession,
        user_id: UUID,
    ) -> int:
        stmt = select(func.count(File.id)).where(File.user_id == user_id)
        result = await session.execute(stmt)
        return int(result.scalar_one())

    async def count_ready_by_user(
        self,
        session: AsyncSession,
        user_id: UUID,
    ) -> int:
        stmt = select(func.count(File.id)).where(
            File.user_id == user_id,
            File.status == "ready",
        )
        result = await session.execute(stmt)
        return int(result.scalar_one())

    async def list_by_user(
        self,
        session: AsyncSession,
        user_id: UUID,
        *,
        collection_id: UUID | None = None,
    ) -> list[File]:
        stmt = select(File).where(File.user_id == user_id)
        if collection_id is not None:
            stmt = stmt.where(File.collection_id == collection_id)
        stmt = stmt.order_by(File.created_at.desc(), File.id.desc())
        result = await session.execute(stmt)
        return list(result.scalars().all())

    async def list_ready_with_collections(
        self,
        session: AsyncSession,
        user_id: UUID,
    ) -> list[RecentFileRow]:
        stmt = (
            select(File, Collection.name, Collection.is_default)
            .join(
                Collection,
                and_(
                    Collection.id == File.collection_id,
                    Collection.user_id == File.user_id,
                ),
            )
            .where(
                File.user_id == user_id,
                File.status == "ready",
            )
            .order_by(File.created_at.desc(), File.id.desc())
        )
        result = await session.execute(stmt)
        return [
            RecentFileRow(
                file=row[0],
                collection_name=str(row[1]),
                collection_is_default=bool(row[2]),
            )
            for row in result.all()
        ]

    async def list_recent(
        self,
        session: AsyncSession,
        user_id: UUID,
        *,
        collection_id: UUID | None = None,
        limit: int = 2,
    ) -> list[RecentFileRow]:
        base_stmt = (
            select(File, Collection.name, Collection.is_default)
            .join(
                Collection,
                and_(
                    Collection.id == File.collection_id,
                    Collection.user_id == File.user_id,
                ),
            )
            .where(
                File.user_id == user_id,
                File.status == "ready",
            )
        )
        if collection_id is not None:
            base_stmt = base_stmt.where(File.collection_id == collection_id)

        opened_stmt = (
            base_stmt.where(File.last_opened_at.is_not(None))
            .order_by(File.last_opened_at.desc(), File.id.desc())
            .limit(limit)
        )
        opened_result = await session.execute(opened_stmt)
        rows = list(opened_result.all())
        if len(rows) < limit:
            remaining = limit - len(rows)
            opened_ids = [row[0].id for row in rows]
            uploaded_stmt = base_stmt
            if opened_ids:
                uploaded_stmt = uploaded_stmt.where(File.id.not_in(opened_ids))
            uploaded_stmt = uploaded_stmt.order_by(File.created_at.desc(), File.id.desc()).limit(
                remaining
            )
            uploaded_result = await session.execute(uploaded_stmt)
            rows.extend(uploaded_result.all())

        return [
            RecentFileRow(
                file=row[0],
                collection_name=str(row[1]),
                collection_is_default=bool(row[2]),
            )
            for row in rows
        ]

    async def get_by_id(
        self,
        session: AsyncSession,
        user_id: UUID,
        file_id: UUID,
    ) -> File | None:
        stmt = select(File).where(
            File.user_id == user_id,
            File.id == file_id,
        )
        result = await session.execute(stmt)
        return result.scalar_one_or_none()

    async def get_for_update(
        self,
        session: AsyncSession,
        user_id: UUID,
        file_id: UUID,
    ) -> File | None:
        stmt = (
            select(File)
            .where(
                File.user_id == user_id,
                File.id == file_id,
            )
            .with_for_update()
        )
        result = await session.execute(stmt)
        return result.scalar_one_or_none()

    async def create(
        self,
        session: AsyncSession,
        user_id: UUID,
        *,
        collection_id: UUID,
        title: str,
        fmt: str,
        size_bytes: int,
        status: str = "processing",
    ) -> File:
        file_row = File(
            user_id=user_id,
            collection_id=collection_id,
            title=title,
            format=fmt,
            size_bytes=size_bytes,
            status=status,
            error_message=None,
            replace_status=None,
            replace_error_message=None,
        )
        session.add(file_row)
        await session.flush()
        await session.refresh(file_row)
        return file_row

    async def mark_ready(
        self,
        session: AsyncSession,
        user_id: UUID,
        file_id: UUID,
    ) -> File | None:
        file_row = await self.get_for_update(session, user_id, file_id)
        if file_row is None:
            return None
        file_row.status = "ready"
        file_row.error_message = None
        await session.flush()
        await session.refresh(file_row)
        return file_row

    async def mark_error(
        self,
        session: AsyncSession,
        user_id: UUID,
        file_id: UUID,
        error_code: str,
    ) -> File | None:
        file_row = await self.get_for_update(session, user_id, file_id)
        if file_row is None:
            return None
        file_row.status = "error"
        file_row.error_message = error_code
        await session.flush()
        await session.refresh(file_row)
        return file_row

    async def mark_replace_processing(
        self,
        session: AsyncSession,
        user_id: UUID,
        file_id: UUID,
    ) -> File | None:
        file_row = await self.get_for_update(session, user_id, file_id)
        if file_row is None:
            return None
        file_row.replace_status = "processing"
        file_row.replace_error_message = None
        await session.flush()
        await session.refresh(file_row)
        return file_row

    async def mark_replace_ready(
        self,
        session: AsyncSession,
        user_id: UUID,
        file_id: UUID,
        *,
        title: str,
        fmt: str,
        size_bytes: int,
    ) -> File | None:
        file_row = await self.get_for_update(session, user_id, file_id)
        if file_row is None:
            return None
        file_row.title = title
        file_row.format = fmt
        file_row.size_bytes = size_bytes
        file_row.status = "ready"
        file_row.error_message = None
        file_row.replace_status = None
        file_row.replace_error_message = None
        await session.flush()
        await session.refresh(file_row)
        return file_row

    async def mark_replace_error(
        self,
        session: AsyncSession,
        user_id: UUID,
        file_id: UUID,
        error_code: str,
    ) -> File | None:
        file_row = await self.get_for_update(session, user_id, file_id)
        if file_row is None:
            return None
        file_row.replace_status = "error"
        file_row.replace_error_message = error_code
        await session.flush()
        await session.refresh(file_row)
        return file_row

    async def update_collection(
        self,
        session: AsyncSession,
        user_id: UUID,
        file_id: UUID,
        *,
        collection_id: UUID,
    ) -> File | None:
        file_row = await self.get_for_update(session, user_id, file_id)
        if file_row is None:
            return None
        file_row.collection_id = collection_id
        await session.flush()
        await session.refresh(file_row)
        return file_row

    async def move_collection_files(
        self,
        session: AsyncSession,
        user_id: UUID,
        *,
        from_collection_id: UUID,
        to_collection_id: UUID,
    ) -> int:
        stmt = (
            update(File)
            .where(
                File.user_id == user_id,
                File.collection_id == from_collection_id,
            )
            .values(collection_id=to_collection_id)
            .returning(File.id)
        )
        result = await session.execute(stmt)
        return len(result.all())

    async def mark_opened(
        self,
        session: AsyncSession,
        user_id: UUID,
        file_id: UUID,
        *,
        opened_from: Literal["files", "chat"],
    ) -> File | None:
        stmt = (
            update(File)
            .where(
                File.user_id == user_id,
                File.id == file_id,
            )
            .values(
                last_opened_at=func.now(),
                last_opened_from=opened_from,
            )
            .returning(File)
        )
        result = await session.execute(stmt)
        return result.scalar_one_or_none()

    async def delete_by_id(
        self,
        session: AsyncSession,
        user_id: UUID,
        file_id: UUID,
    ) -> bool:
        stmt = (
            delete(File)
            .where(
                File.user_id == user_id,
                File.id == file_id,
            )
            .returning(File.id)
        )
        result = await session.execute(stmt)
        return result.scalar_one_or_none() is not None

    async def mark_interrupted_on_startup(self, session: AsyncSession) -> int:
        """System-wide startup recovery via SECURITY DEFINER DB function."""
        result = await session.execute(text("SELECT app.mark_interrupted_processing_files()"))
        return int(result.scalar_one())

    async def list_ready_file_refs(
        self,
        session: AsyncSession,
        user_id: UUID | None = None,
        *,
        file_id: UUID | None = None,
    ) -> list[tuple[UUID, UUID]]:
        stmt = (
            select(File.user_id, File.id)
            .where(File.status == "ready")
            .order_by(File.created_at.asc(), File.id.asc())
        )
        if user_id is not None:
            stmt = stmt.where(File.user_id == user_id)
        if file_id is not None:
            stmt = stmt.where(File.id == file_id)
        result = await session.execute(stmt)
        return [(row[0], row[1]) for row in result.all()]
