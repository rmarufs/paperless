import socket
import threading
import time
from collections.abc import AsyncIterator, Callable, Iterator
from concurrent.futures import ThreadPoolExecutor

import pytest
import uvicorn
from fastapi import FastAPI
from playwright.sync_api import Browser, Page, Playwright, sync_playwright
from sqlalchemy import pool
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.core.config import settings
from app.db.session import get_db_session
from app.main import create_app

type PlaywrightRunner = Callable[[Callable[[Page], None]], None]


def _build_app_with_db_url(
    database_url: str,
    connect_timeout: float | None = None,
) -> tuple[FastAPI, AsyncEngine]:
    connect_args = {"timeout": connect_timeout} if connect_timeout is not None else {}
    test_engine = create_async_engine(
        database_url,
        poolclass=pool.NullPool,
        connect_args=connect_args,
    )
    session_maker = async_sessionmaker(
        bind=test_engine,
        class_=AsyncSession,
        expire_on_commit=False,
    )

    async def _override_get_db_session() -> AsyncIterator[AsyncSession]:
        async with session_maker() as session:
            yield session

    application = create_app()
    application.dependency_overrides[get_db_session] = _override_get_db_session
    return application, test_engine


@pytest.fixture
async def test_app() -> AsyncIterator[FastAPI]:
    application, test_engine = _build_app_with_db_url(settings.TEST_DATABASE_URL)
    yield application
    await test_engine.dispose()


@pytest.fixture
async def unavailable_db_app() -> AsyncIterator[FastAPI]:
    application, test_engine = _build_app_with_db_url(
        "postgresql+asyncpg://127.0.0.1:1/paperless_test",
        connect_timeout=0.2,
    )
    yield application
    await test_engine.dispose()


def _get_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        address = sock.getsockname()
        return int(address[1])


@pytest.fixture(scope="session")
def live_server_url() -> Iterator[str]:
    port = _get_free_port()
    application, _ = _build_app_with_db_url(settings.TEST_DATABASE_URL)
    config = uvicorn.Config(
        application,
        host="127.0.0.1",
        port=port,
        log_level="warning",
    )
    server = uvicorn.Server(config=config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()

    deadline = time.monotonic() + 10.0
    while time.monotonic() < deadline:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            if sock.connect_ex(("127.0.0.1", port)) == 0:
                break
        time.sleep(0.05)
    else:
        msg = f"Live test server failed to start on port {port}"
        raise RuntimeError(msg)

    yield f"http://127.0.0.1:{port}"

    server.should_exit = True
    thread.join(timeout=5.0)


# sync_playwright запускает собственный цикл asyncio в текущем потоке, поэтому браузер
# работает в отдельном выделенном потоке и не конфликтует с циклом pytest-asyncio.
@pytest.fixture(scope="session")
def run_in_playwright() -> Iterator[PlaywrightRunner]:
    executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="playwright-e2e")

    def _start() -> tuple[Playwright, Browser]:
        pw = sync_playwright().start()
        browser = pw.chromium.launch()
        return pw, browser

    pw, browser = executor.submit(_start).result()

    def _run(scenario: Callable[[Page], None]) -> None:
        def _execute() -> None:
            context = browser.new_context()
            page = context.new_page()
            try:
                scenario(page)
            finally:
                context.close()

        executor.submit(_execute).result()

    try:
        yield _run
    finally:

        def _stop() -> None:
            browser.close()
            pw.stop()

        executor.submit(_stop).result()
        executor.shutdown(wait=True)
