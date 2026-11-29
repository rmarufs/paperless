from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.file import Collection

DEFAULT_COLLECTION_NAME = "Личное"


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

    async def list_by_user(
        self,
        session: AsyncSession,
        user_id: UUID,
    ) -> list[Collection]:
        stmt = (
            select(Collection)
            .where(Collection.user_id == user_id)
            .order_by(Collection.is_default.desc(), Collection.created_at.asc())
        )
        result = await session.execute(stmt)
        return list(result.scalars().all())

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
        return collection
