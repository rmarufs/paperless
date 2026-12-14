from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import set_rls_user
from app.repositories.profiles import ProfileRepository

_profile_repo = ProfileRepository()


class HomeService:
    async def get_user_first_name(
        self,
        session: AsyncSession,
        user_id: UUID,
    ) -> str:
        await set_rls_user(session, user_id)
        profile = await _profile_repo.get_by_user_id(session, user_id)
        if profile is None or profile.is_guest:
            return ""
        return profile.first_name.strip()
