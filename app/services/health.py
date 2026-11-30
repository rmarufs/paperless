import logging

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.repositories.health import HealthRepository
from app.schemas.health import HealthResponse

logger = logging.getLogger(__name__)


class HealthService:
    def __init__(self, repository: HealthRepository) -> None:
        self._repository = repository

    async def check_health(self) -> tuple[HealthResponse, int]:
        try:
            await self._repository.ping()
        except Exception as exc:
            logger.error("Database health check failed", exc_info=exc)
            return HealthResponse(status="error", database="unavailable"), 503
        return HealthResponse(status="ok", database="ok"), 200


async def verify_production_startup(
    app_settings: Settings,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    if app_settings.ENV != "production":
        return

    app_settings.check_production_settings()

    async with session_factory() as session:
        role = await HealthRepository(session).get_current_role_privileges()

    if role.is_superuser or role.bypass_rls:
        flags: list[str] = []
        if role.is_superuser:
            flags.append("SUPERUSER")
        if role.bypass_rls:
            flags.append("BYPASSRLS")
        flags_text = ", ".join(flags)
        msg = (
            f"Production startup aborted: DATABASE_URL connects as role '{role.role_name}' "
            f"with forbidden privileges ({flags_text}). "
            "Use a non-superuser application role without BYPASSRLS so RLS is enforced."
        )
        logger.error(msg)
        raise RuntimeError(msg)
