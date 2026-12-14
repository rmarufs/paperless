from datetime import date, datetime

from sqlalchemy import delete, func, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.guest import GuestDailyUsage, GuestSignup


class GuestSignupRepository:
    """Per-IP guest creation log (table has no user_id and no RLS)."""

    async def lock_ip_hash(self, session: AsyncSession, ip_hash: str) -> None:
        await session.execute(
            text("SELECT pg_advisory_xact_lock(hashtext('app.guest_signups'), hashtext(:ip_hash))"),
            {"ip_hash": ip_hash},
        )

    async def count_since(
        self,
        session: AsyncSession,
        ip_hash: str,
        *,
        since: datetime,
    ) -> int:
        stmt = select(func.count(GuestSignup.id)).where(
            GuestSignup.ip_hash == ip_hash,
            GuestSignup.created_at >= since,
        )
        result = await session.execute(stmt)
        return int(result.scalar_one())

    async def oldest_since(
        self,
        session: AsyncSession,
        ip_hash: str,
        *,
        since: datetime,
    ) -> datetime | None:
        stmt = select(func.min(GuestSignup.created_at)).where(
            GuestSignup.ip_hash == ip_hash,
            GuestSignup.created_at >= since,
        )
        result = await session.execute(stmt)
        return result.scalar_one_or_none()

    async def create(
        self,
        session: AsyncSession,
        ip_hash: str,
        *,
        created_at: datetime | None = None,
    ) -> GuestSignup:
        row = GuestSignup(ip_hash=ip_hash)
        if created_at is not None:
            row.created_at = created_at
        session.add(row)
        await session.flush()
        return row

    async def delete_older_than(
        self,
        session: AsyncSession,
        *,
        cutoff: datetime,
        batch_limit: int = 500,
    ) -> int:
        subq = (
            select(GuestSignup.id)
            .where(GuestSignup.created_at < cutoff)
            .order_by(GuestSignup.created_at.asc())
            .limit(max(1, batch_limit))
        )
        stmt = delete(GuestSignup).where(GuestSignup.id.in_(subq)).returning(GuestSignup.id)
        result = await session.execute(stmt)
        return len(result.scalars().all())


class GuestDailyUsageRepository:
    """Global daily guest chat question counter (table has no user_id and no RLS)."""

    async def get_count(self, session: AsyncSession, usage_date: date) -> int:
        stmt = select(GuestDailyUsage.questions_count).where(
            GuestDailyUsage.usage_date == usage_date,
        )
        result = await session.execute(stmt)
        value = result.scalar_one_or_none()
        return int(value) if value is not None else 0

    async def reserve_slot(
        self,
        session: AsyncSession,
        usage_date: date,
        *,
        limit: int,
    ) -> bool:
        if limit < 1:
            return False
        ensure_stmt = (
            pg_insert(GuestDailyUsage)
            .values(usage_date=usage_date, questions_count=0)
            .on_conflict_do_nothing(index_elements=[GuestDailyUsage.usage_date])
        )
        await session.execute(ensure_stmt)

        inc_stmt = (
            update(GuestDailyUsage)
            .where(
                GuestDailyUsage.usage_date == usage_date,
                GuestDailyUsage.questions_count < limit,
            )
            .values(questions_count=GuestDailyUsage.questions_count + 1)
            .returning(GuestDailyUsage.questions_count)
        )
        result = await session.execute(inc_stmt)
        return result.scalar_one_or_none() is not None

    async def release_slot(self, session: AsyncSession, usage_date: date) -> None:
        stmt = (
            update(GuestDailyUsage)
            .where(
                GuestDailyUsage.usage_date == usage_date,
                GuestDailyUsage.questions_count > 0,
            )
            .values(questions_count=GuestDailyUsage.questions_count - 1)
        )
        await session.execute(stmt)
