from typing import Annotated

from fastapi import APIRouter, Depends, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import get_db_session
from app.repositories.health import HealthRepository
from app.schemas.health import HealthResponse, HealthzResponse
from app.services.health import HealthService

router = APIRouter(tags=["health"])


def get_health_service(
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> HealthService:
    repository = HealthRepository(session=session)
    return HealthService(repository=repository)


@router.get("/health", response_model=HealthResponse)
async def get_health(
    response: Response,
    service: Annotated[HealthService, Depends(get_health_service)],
) -> HealthResponse:
    result, http_status = await service.check_health()
    response.status_code = http_status
    return result


@router.get("/healthz", response_model=HealthzResponse)
async def get_healthz(
    response: Response,
    service: Annotated[HealthService, Depends(get_health_service)],
) -> HealthzResponse:
    result, http_status = await service.check_health()
    response.status_code = http_status
    return HealthzResponse(status=result.status)
