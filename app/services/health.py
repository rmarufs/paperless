import logging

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
