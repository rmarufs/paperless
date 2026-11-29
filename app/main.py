from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.api.health import router as health_router
from app.core.config import Settings, get_settings
from app.db.session import engine


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    yield
    await engine.dispose()


def create_app(app_settings: Settings | None = None) -> FastAPI:
    _ = app_settings or get_settings()
    application = FastAPI(
        title="Paperless",
        lifespan=lifespan,
    )
    application.include_router(health_router)
    return application


app = create_app()
