import socket
import threading
import time
from collections.abc import AsyncIterator, Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlparse

import pytest
import uvicorn
from alembic import command
from alembic.config import Config
from fastapi import FastAPI
from playwright.sync_api import Browser, Page, Playwright, sync_playwright
from sqlalchemy import event, pool, text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

import app.db.session as db_session_module
import app.main as main_module
from app.core.config import settings
from app.core.rate_limit import InMemoryRateLimiter
from app.db.session import get_db_session
from app.integrations.auth.fake import FakeAuthProvider
from app.integrations.llm.fake import FakeLLMProvider
from app.main import create_app

type PlaywrightRunner = Callable[[Callable[[Page], None]], None]

_PROJECT_ROOT = Path(__file__).resolve().parents[2]


def assert_test_database_url(database_url: str, *, label: str = "database") -> None:
    db_name = urlparse(database_url).path.lstrip("/")
    if "test" not in db_name.lower():
        msg = (
            f"Refusing to run tests against non-test database {db_name!r} ({label}). "
            "Test database name must contain 'test' (e.g. paperless_test)."
        )
        raise RuntimeError(msg)


@pytest.fixture(scope="session", autouse=True)
def _guard_test_database_only() -> Iterator[None]:
    """Guarantee no test or accidental create_app() call can connect to a non-test database."""
    assert_test_database_url(settings.TEST_DATABASE_URL, label="TEST_DATABASE_URL")
    assert_test_database_url(
        settings.TEST_MIGRATION_DATABASE_URL,
        label="TEST_MIGRATION_DATABASE_URL",
    )

    guard_engine = _create_app_role_engine(settings.TEST_MIGRATION_DATABASE_URL)
    guard_session_maker = async_sessionmaker(
        bind=guard_engine,
        class_=AsyncSession,
        expire_on_commit=False,
    )
    prev_engine = db_session_module.engine
    prev_session_maker = db_session_module.async_session_maker
    prev_main_engine = main_module.engine
    prev_main_session_maker = main_module.async_session_maker

    db_session_module.engine = guard_engine
    db_session_module.async_session_maker = guard_session_maker
    main_module.engine = guard_engine
    main_module.async_session_maker = guard_session_maker
    try:
        yield
    finally:
        db_session_module.engine = prev_engine
        db_session_module.async_session_maker = prev_session_maker
        main_module.engine = prev_main_engine
        main_module.async_session_maker = prev_main_session_maker
        guard_engine.sync_engine.dispose()


def run_alembic_command(
    action: Literal["upgrade", "downgrade"],
    revision: str = "head",
) -> None:
    assert_test_database_url(
        settings.TEST_MIGRATION_DATABASE_URL,
        label="TEST_MIGRATION_DATABASE_URL",
    )
    previous_migration_url = settings.MIGRATION_DATABASE_URL
    settings.MIGRATION_DATABASE_URL = settings.TEST_MIGRATION_DATABASE_URL
    try:
        alembic_cfg = Config(str(_PROJECT_ROOT / "alembic.ini"))
        alembic_cfg.set_main_option("script_location", str(_PROJECT_ROOT / "migrations"))
        if action == "upgrade":
            command.upgrade(alembic_cfg, revision)
        else:
            command.downgrade(alembic_cfg, revision)
    finally:
        settings.MIGRATION_DATABASE_URL = previous_migration_url


@pytest.fixture(scope="session")
def migrated_test_db() -> Iterator[None]:
    run_alembic_command("upgrade", "head")
    yield


def _create_app_role_engine(
    database_url: str,
    connect_timeout: float | None = None,
) -> AsyncEngine:
    assert_test_database_url(database_url, label="app_role_engine")
    connect_args = {"timeout": connect_timeout} if connect_timeout is not None else {}
    test_engine = create_async_engine(
        database_url,
        poolclass=pool.NullPool,
        connect_args=connect_args,
    )

    @event.listens_for(test_engine.sync_engine, "connect")
    def _set_role_on_connect(dbapi_connection: Any, _connection_record: Any) -> None:
        cursor = dbapi_connection.cursor()
        cursor.execute("SET ROLE paperless_app")
        cursor.close()

    return test_engine


async def _truncate_all_app_tables(owner_url: str) -> None:
    assert_test_database_url(owner_url, label="truncate_all_app_tables")
    owner_engine = create_async_engine(owner_url, poolclass=pool.NullPool)
    try:
        async with owner_engine.begin() as conn:
            await conn.execute(
                text(
                    "TRUNCATE TABLE "
                    "app.llm_usage, "
                    "app.message_citations, "
                    "app.messages, "
                    "app.chats, "
                    "app.chunks, "
                    "app.file_contents, "
                    "app.files, "
                    "app.collections, "
                    "app.profiles, "
                    "app.guest_signups "
                    "CASCADE"
                )
            )
    finally:
        await owner_engine.dispose()


@pytest.fixture
async def app_session_maker(
    migrated_test_db: None,
) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    _ = migrated_test_db
    await _truncate_all_app_tables(settings.TEST_MIGRATION_DATABASE_URL)
    test_engine = _create_app_role_engine(settings.TEST_MIGRATION_DATABASE_URL)
    session_maker = async_sessionmaker(
        bind=test_engine,
        class_=AsyncSession,
        expire_on_commit=False,
    )
    try:
        yield session_maker
    finally:
        await test_engine.dispose()
        await _truncate_all_app_tables(settings.TEST_MIGRATION_DATABASE_URL)


def _build_app_with_db_url(
    database_url: str,
    connect_timeout: float | None = None,
    *,
    fake_llm_mode: Literal["scripted", "search"] = "scripted",
) -> tuple[FastAPI, AsyncEngine, FakeAuthProvider, FakeLLMProvider]:
    test_engine = _create_app_role_engine(
        database_url,
        connect_timeout=connect_timeout,
    )
    session_maker = async_sessionmaker(
        bind=test_engine,
        class_=AsyncSession,
        expire_on_commit=False,
    )

    async def _override_get_db_session() -> AsyncIterator[AsyncSession]:
        async with session_maker() as session:
            yield session

    fake_auth = FakeAuthProvider()
    fake_llm = FakeLLMProvider(mode=fake_llm_mode)
    application = create_app(
        auth_provider=fake_auth,
        llm_provider=fake_llm,
        session_factory=session_maker,
    )
    application.dependency_overrides[get_db_session] = _override_get_db_session
    return application, test_engine, fake_auth, fake_llm


@pytest.fixture
async def test_app(migrated_test_db: None) -> AsyncIterator[FastAPI]:
    _ = migrated_test_db
    await _truncate_all_app_tables(settings.TEST_MIGRATION_DATABASE_URL)
    application, test_engine, _, _ = _build_app_with_db_url(settings.TEST_MIGRATION_DATABASE_URL)
    try:
        yield application
    finally:
        await test_engine.dispose()
        await _truncate_all_app_tables(settings.TEST_MIGRATION_DATABASE_URL)


@pytest.fixture
async def unavailable_db_app() -> AsyncIterator[FastAPI]:
    application, test_engine, _, _ = _build_app_with_db_url(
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
def _live_server_bundle(
    migrated_test_db: None,
) -> Iterator[tuple[str, FakeAuthProvider, FakeLLMProvider, InMemoryRateLimiter]]:
    _ = migrated_test_db
    port = _get_free_port()
    base_url = f"http://127.0.0.1:{port}"
    application, _, fake_auth, fake_llm = _build_app_with_db_url(
        settings.TEST_MIGRATION_DATABASE_URL,
        fake_llm_mode="search",
    )
    application.state.custom_settings = settings.model_copy(
        update={"APP_BASE_URL": base_url, "FAKE_LLM_MODE": "search"},
    )
    fake_auth.seed_confirmed_user(
        email="e2e@example.com",
        password="password123",
        first_name="Анна",
        last_name="Петрова",
        profession="Юрист",
    )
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

    yield base_url, fake_auth, fake_llm, application.state.rate_limiter

    server.should_exit = True
    thread.join(timeout=5.0)


@pytest.fixture(scope="session")
def live_server_url(
    _live_server_bundle: tuple[str, FakeAuthProvider, FakeLLMProvider, InMemoryRateLimiter],
) -> str:
    return _live_server_bundle[0]


@pytest.fixture(scope="session")
def live_fake_auth(
    _live_server_bundle: tuple[str, FakeAuthProvider, FakeLLMProvider, InMemoryRateLimiter],
) -> FakeAuthProvider:
    return _live_server_bundle[1]


@pytest.fixture(scope="session")
def live_fake_llm(
    _live_server_bundle: tuple[str, FakeAuthProvider, FakeLLMProvider, InMemoryRateLimiter],
) -> FakeLLMProvider:
    return _live_server_bundle[2]


@pytest.fixture(scope="session")
def live_rate_limiter(
    _live_server_bundle: tuple[str, FakeAuthProvider, FakeLLMProvider, InMemoryRateLimiter],
) -> InMemoryRateLimiter:
    return _live_server_bundle[3]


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
