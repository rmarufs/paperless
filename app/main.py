from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from app.api.health import router as health_router
from app.core.config import Settings, get_settings
from app.db.session import engine
from app.web.pages import router as pages_router

_STATIC_DIR = Path(__file__).resolve().parent / "static"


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
    application.state.custom_settings = app_settings
    application.mount("/static", StaticFiles(directory=str(_STATIC_DIR)), name="static")
    application.include_router(health_router)
    application.include_router(pages_router)
    return application


app = create_app()
