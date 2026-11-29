from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import and_, delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.file import Collection, File

DEFAULT_COLLECTION_NAME = "Личное"


@dataclass(frozen=True, slots=True)
class CollectionWithCount:
    collection: Collection
    file_count: int


class CollectionRepository:
    async def get_by_id(
        self,
        session: AsyncSession,
        user_id: UUID,
        collection_id: UUID,
    ) -> Collection | None:
        stmt = select(Collection).where(
            Collection.user_id == user_id,
            Collection.id == collection_id,
        )
        result = await session.execute(stmt)
        return result.scalar_one_or_none()

    async def get_for_update(
        self,
        session: AsyncSession,
        user_id: UUID,
        collection_id: UUID,
    ) -> Collection | None:
        stmt = (
            select(Collection)
            .where(
                Collection.user_id == user_id,
                Collection.id == collection_id,
            )
            .with_for_update()
        )
        result = await session.execute(stmt)
        return result.scalar_one_or_none()

    async def get_default(
        self,
        session: AsyncSession,
        user_id: UUID,
    ) -> Collection | None:
        stmt = select(Collection).where(
            Collection.user_id == user_id,
            Collection.is_default.is_(True),
        )
        result = await session.execute(stmt)
        return result.scalar_one_or_none()

    async def get_default_for_update(
        self,
        session: AsyncSession,
        user_id: UUID,
    ) -> Collection | None:
        stmt = (
            select(Collection)
            .where(
                Collection.user_id == user_id,
                Collection.is_default.is_(True),
            )
            .with_for_update()
        )
        result = await session.execute(stmt)
        return result.scalar_one_or_none()

    async def get_by_name_ci(
        self,
        session: AsyncSession,
        user_id: UUID,
        name: str,
        *,
        exclude_id: UUID | None = None,
    ) -> Collection | None:
        stmt = select(Collection).where(
            Collection.user_id == user_id,
            func.lower(Collection.name) == func.lower(name),
        )
        if exclude_id is not None:
            stmt = stmt.where(Collection.id != exclude_id)
        result = await session.execute(stmt)
        return result.scalar_one_or_none()

    async def count_by_user(
        self,
        session: AsyncSession,
        user_id: UUID,
    ) -> int:
        stmt = select(func.count(Collection.id)).where(Collection.user_id == user_id)
        result = await session.execute(stmt)
        return int(result.scalar_one())

    async def count_files(
        self,
        session: AsyncSession,
        user_id: UUID,
        collection_id: UUID,
    ) -> int:
        stmt = select(func.count(File.id)).where(
            File.user_id == user_id,
            File.collection_id == collection_id,
        )
        result = await session.execute(stmt)
        return int(result.scalar_one())

    async def list_by_user(
        self,
        session: AsyncSession,
        user_id: UUID,
    ) -> list[Collection]:
        stmt = (
            select(Collection)
            .where(Collection.user_id == user_id)
            .order_by(
                Collection.is_default.desc(), Collection.created_at.asc(), Collection.id.asc()
            )
        )
        result = await session.execute(stmt)
        return list(result.scalars().all())

    async def list_with_file_counts(
        self,
        session: AsyncSession,
        user_id: UUID,
    ) -> list[CollectionWithCount]:
        stmt = (
            select(Collection, func.count(File.id).label("file_count"))
            .outerjoin(
                File,
                and_(
                    File.collection_id == Collection.id,
                    File.user_id == Collection.user_id,
                ),
            )
            .where(Collection.user_id == user_id)
            .group_by(Collection.id)
            .order_by(
                Collection.is_default.desc(), Collection.created_at.asc(), Collection.id.asc()
            )
        )
        result = await session.execute(stmt)
        return [
            CollectionWithCount(collection=row[0], file_count=int(row[1])) for row in result.all()
        ]

    async def create_default(
        self,
        session: AsyncSession,
        user_id: UUID,
        *,
        name: str = DEFAULT_COLLECTION_NAME,
    ) -> Collection:
        collection = Collection(
            user_id=user_id,
            name=name,
            is_default=True,
        )
        session.add(collection)
        await session.flush()
        await session.refresh(collection)
        return collection

    async def create(
        self,
        session: AsyncSession,
        user_id: UUID,
        *,
        name: str,
    ) -> Collection:
        collection = Collection(
            user_id=user_id,
            name=name,
            is_default=False,
        )
        session.add(collection)
        await session.flush()
        await session.refresh(collection)
        return collection

    async def rename(
        self,
        session: AsyncSession,
        user_id: UUID,
        collection_id: UUID,
        *,
        name: str,
    ) -> Collection | None:
        stmt = (
            update(Collection)
            .where(
                Collection.user_id == user_id,
                Collection.id == collection_id,
            )
            .values(name=name)
            .returning(Collection)
        )
        result = await session.execute(stmt)
        return result.scalar_one_or_none()

    async def delete_by_id(
        self,
        session: AsyncSession,
        user_id: UUID,
        collection_id: UUID,
    ) -> bool:
        stmt = (
            delete(Collection)
            .where(
                Collection.user_id == user_id,
                Collection.id == collection_id,
            )
            .returning(Collection.id)
        )
        result = await session.execute(stmt)
        return result.scalar_one_or_none() is not None
