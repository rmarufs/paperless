from datetime import datetime, timedelta
from uuid import UUID

from sqlalchemy import or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.profile import Profile


class ProfileRepository:
    async def get_by_user_id(
        self,
        session: AsyncSession,
        user_id: UUID,
    ) -> Profile | None:
        stmt = select(Profile).where(Profile.id == user_id)
        result = await session.execute(stmt)
        return result.scalar_one_or_none()

    async def create(
        self,
        session: AsyncSession,
        user_id: UUID,
        *,
        first_name: str,
        last_name: str,
        profession: str,
        email: str,
        language: str = "ru",
        theme: str = "system",
        is_guest: bool = False,
        last_seen_at: datetime | None = None,
    ) -> Profile:
        profile = Profile(
            id=user_id,
            first_name=first_name,
            last_name=last_name,
            profession=profession,
            email=email,
            language=language,
            theme=theme,
            is_guest=is_guest,
            last_seen_at=last_seen_at,
        )
        session.add(profile)
        await session.flush()
        return profile

    async def touch_last_seen_if_stale(
        self,
        session: AsyncSession,
        user_id: UUID,
        *,
        now: datetime,
        min_interval: timedelta,
    ) -> bool:
        cutoff = now - min_interval
        stmt = (
            update(Profile)
            .where(
                Profile.id == user_id,
                Profile.is_guest.is_(True),
                or_(Profile.last_seen_at.is_(None), Profile.last_seen_at <= cutoff),
            )
            .values(last_seen_at=now)
            .returning(Profile.id)
        )
        result = await session.execute(stmt)
        return result.scalar_one_or_none() is not None

    async def update_settings(
        self,
        session: AsyncSession,
        user_id: UUID,
        *,
        language: str | None = None,
        theme: str | None = None,
    ) -> Profile | None:
        profile = await self.get_by_user_id(session, user_id)
        if profile is None:
            return None
        if language is not None:
            profile.language = language
        if theme is not None:
            profile.theme = theme
        await session.flush()
        return profile
