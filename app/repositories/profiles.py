from uuid import UUID

from sqlalchemy import select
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
        )
        session.add(profile)
        await session.flush()
        return profile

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
