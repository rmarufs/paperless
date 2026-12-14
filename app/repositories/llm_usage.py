from datetime import datetime
from uuid import UUID

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.chat import LLMUsage


class LLMUsageRepository:
    async def lock_user_quota(
        self,
        session: AsyncSession,
        user_id: UUID,
    ) -> None:
        await session.execute(
            text("SELECT pg_advisory_xact_lock(hashtext('app.llm_usage'), hashtext(:uid))"),
            {"uid": str(user_id)},
        )

    async def count_in_window(
        self,
        session: AsyncSession,
        user_id: UUID,
        *,
        window_start: datetime,
        window_end: datetime,
    ) -> int:
        stmt = select(func.count(LLMUsage.id)).where(
            LLMUsage.user_id == user_id,
            LLMUsage.created_at >= window_start,
            LLMUsage.created_at < window_end,
        )
        result = await session.execute(stmt)
        return int(result.scalar_one())

    async def count_total_by_user(
        self,
        session: AsyncSession,
        user_id: UUID,
    ) -> int:
        stmt = select(func.count(LLMUsage.id)).where(LLMUsage.user_id == user_id)
        result = await session.execute(stmt)
        return int(result.scalar_one())

    async def create(
        self,
        session: AsyncSession,
        user_id: UUID,
        *,
        message_id: UUID | None,
        model: str,
        prompt_tokens: int,
        completion_tokens: int,
        calls: int,
    ) -> LLMUsage:
        row = LLMUsage(
            user_id=user_id,
            message_id=message_id,
            model=model,
            prompt_tokens=max(0, prompt_tokens),
            completion_tokens=max(0, completion_tokens),
            calls=max(1, calls),
        )
        session.add(row)
        await session.flush()
        await session.refresh(row)
        return row
