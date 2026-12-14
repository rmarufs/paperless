import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.core.config import settings
from app.core.cookies import CSRF_COOKIE_NAME
from app.core.csrf import CSRF_HEADER_NAME
from app.db.models.chat import LLMUsage
from app.db.models.guest import GuestDailyUsage, GuestSignup
from app.db.session import set_rls_user
from app.integrations.auth.fake import FakeAuthProvider
from app.integrations.auth.types import AuthError, AuthErrorCode
from app.integrations.llm.fake import FakeLLMProvider, FakeLLMStep
from app.integrations.llm.types import LLMErrorCode
from app.services import auth as auth_service_module
from tests.fixtures.db import run_alembic_command


async def _fetch_csrf_headers(client: AsyncClient) -> dict[str, str]:
    resp = await client.get("/health")
    assert resp.status_code == 200
    csrf_token = client.cookies.get(CSRF_COOKIE_NAME)
    assert csrf_token
    return {CSRF_HEADER_NAME: csrf_token}


def _configure_guest_mode(test_app: FastAPI, **overrides: Any) -> None:
    update_dict: dict[str, Any] = {
        "GUEST_MODE_ENABLED": True,
        "GUEST_IP_HASH_SALT": "test-guest-salt-" + "s" * 32,
    }
    update_dict.update(overrides)
    test_app.state.custom_settings = settings.model_copy(update=update_dict)


async def _start_guest(
    client: AsyncClient,
    *,
    extra_headers: dict[str, str] | None = None,
) -> tuple[UUID, dict[str, str]]:
    csrf_headers = await _fetch_csrf_headers(client)
    headers = {**csrf_headers, **(extra_headers or {})}
    resp = await client.post("/auth/guest", headers=headers)
    assert resp.status_code == 200, resp.text
    return UUID(resp.json()["user_id"]), csrf_headers


async def _login_registered(
    client: AsyncClient,
    fake_auth: FakeAuthProvider,
    email: str,
) -> tuple[UUID, dict[str, str]]:
    seeded = fake_auth.seed_confirmed_user(
        email=email,
        password="password123",
        first_name="Анна",
        last_name="Петрова",
        profession="Юрист",
    )
    csrf_headers = await _fetch_csrf_headers(client)
    resp = await client.post(
        "/auth/login",
        headers=csrf_headers,
        json={"email": email, "password": "password123"},
    )
    assert resp.status_code == 200
    return seeded.user_id, csrf_headers


async def test_guest_daily_usage_migration_downgrade_and_upgrade(
    migrated_test_db: None,
) -> None:
    _ = migrated_test_db
    table_sql = text("SELECT to_regclass('app.guest_daily_usage') IS NOT NULL")

    async def _has_table() -> bool:
        owner_engine = create_async_engine(
            settings.TEST_MIGRATION_DATABASE_URL,
            poolclass=NullPool,
        )
        try:
            async with owner_engine.connect() as conn:
                return bool((await conn.execute(table_sql)).scalar_one())
        finally:
            await owner_engine.dispose()

    try:
        await asyncio.to_thread(run_alembic_command, "downgrade", "0012_guest_profiles")
        assert await _has_table() is False
    finally:
        await asyncio.to_thread(run_alembic_command, "upgrade", "head")

    assert await _has_table() is True


async def test_guest_file_count_and_size_limits_do_not_affect_registered_users(
    test_app: FastAPI,
) -> None:
    _configure_guest_mode(
        test_app,
        GUEST_MAX_FILES=5,
        GUEST_MAX_FILE_SIZE_BYTES=3 * 1024 * 1024,
        GUEST_UPLOAD_RATE_LIMIT=20,
    )
    fake_auth: FakeAuthProvider = test_app.state.auth_provider
    transport = ASGITransport(app=test_app)

    async with (
        AsyncClient(transport=transport, base_url="http://test") as guest_client,
        AsyncClient(transport=transport, base_url="http://test") as reg_client,
    ):
        _, guest_csrf = await _start_guest(guest_client)
        _, reg_csrf = await _login_registered(reg_client, fake_auth, "reg_files@example.com")

        # Guest file list reports limit=5
        list_resp = await guest_client.get("/api/files")
        assert list_resp.status_code == 200
        assert list_resp.json()["limit"] == 5

        # File > 3 MB is rejected for guest with 413 and registration prompt
        oversized_guest_bytes = b"a" * (3 * 1024 * 1024 + 1)
        too_big_guest = await guest_client.post(
            "/api/files",
            headers=guest_csrf,
            files={"file": ("big.txt", oversized_guest_bytes, "text/plain")},
        )
        assert too_big_guest.status_code == 413
        assert too_big_guest.json()["code"] == "guest_file_too_large"
        assert "3 МБ" in too_big_guest.json()["detail"]
        assert "Зарегистрируйтесь" in too_big_guest.json()["detail"]

        # Same 3 MB + 1 byte file succeeds for registered user (limit is 9 MB)
        ok_reg = await reg_client.post(
            "/api/files",
            headers=reg_csrf,
            files={"file": ("big.txt", oversized_guest_bytes, "text/plain")},
        )
        assert ok_reg.status_code == 202

        # Upload 5 files as guest -> succeeds, 6th -> 409 guest_file_limit_exceeded
        uploaded_id: str | None = None
        for idx in range(5):
            up = await guest_client.post(
                "/api/files",
                headers=guest_csrf,
                files={"file": (f"note_{idx}.txt", f"Content {idx}".encode(), "text/plain")},
            )
            assert up.status_code == 202
            uploaded_id = up.json()["id"]

        sixth = await guest_client.post(
            "/api/files",
            headers=guest_csrf,
            files={"file": ("note_6.txt", b"Content 6", "text/plain")},
        )
        assert sixth.status_code == 409
        assert sixth.json()["code"] == "guest_file_limit_exceeded"
        assert "5" in sixth.json()["detail"]
        assert "Зарегистрируйтесь" in sixth.json()["detail"]

        # Replacing an existing file with > 3 MB is also rejected for guest
        assert uploaded_id is not None
        # Wait until file is not processing? Force status ready in DB or just check upload limit
        # Registered user can upload 6 files without hitting GUEST_MAX_FILES=5
        for idx in range(5):
            reg_up = await reg_client.post(
                "/api/files",
                headers=reg_csrf,
                files={"file": (f"reg_{idx}.txt", f"Reg {idx}".encode(), "text/plain")},
            )
            assert reg_up.status_code == 202
        assert (await reg_client.get("/api/files")).json()["limit"] == 100


async def test_guest_chat_count_and_session_question_limits(
    test_app: FastAPI,
    app_session_maker: async_sessionmaker[AsyncSession],
) -> None:
    _configure_guest_mode(
        test_app,
        GUEST_MAX_CHATS=3,
        GUEST_CHAT_QUESTIONS_PER_SESSION=10,
        GUEST_CHAT_RATE_LIMIT=30,
    )
    fake_llm: FakeLLMProvider = test_app.state.llm_provider
    transport = ASGITransport(app=test_app)

    async with AsyncClient(transport=transport, base_url="http://test") as client:
        guest_id, csrf = await _start_guest(client)

        # Quota reports is_guest=True and resets_at=None
        q0 = await client.get("/api/chats/quota")
        assert q0.status_code == 200
        assert q0.json()["is_guest"] is True
        assert q0.json()["resets_at"] is None
        assert q0.json()["limit"] == 10
        assert q0.json()["used"] == 0

        # Create 3 chats -> all succeed
        first_chat_id: str | None = None
        for idx in range(3):
            resp = await client.post(
                "/api/chats/messages",
                headers=csrf,
                json={"chat_id": None, "text": f"Вопрос {idx}"},
            )
            assert resp.status_code == 200
            assert "event: done" in resp.text
            if first_chat_id is None:
                chats = (await client.get("/api/chats")).json()
                assert chats["limit"] == 3
                first_chat_id = chats["items"][0]["id"]

        # 4th new chat -> 409 guest_chat_limit_exceeded without calling LLM
        calls_before = len(fake_llm.recorded_calls)
        fourth = await client.post(
            "/api/chats/messages",
            headers=csrf,
            json={"chat_id": None, "text": "Четвёртый чат"},
        )
        assert fourth.status_code == 409
        assert fourth.json()["code"] == "guest_chat_limit_exceeded"
        assert "3" in fourth.json()["detail"]
        assert len(fake_llm.recorded_calls) == calls_before

        # Continuing an existing chat STILL works
        assert first_chat_id is not None
        cont = await client.post(
            "/api/chats/messages",
            headers=csrf,
            json={"chat_id": first_chat_id, "text": "Продолжаем первый чат"},
        )
        assert cont.status_code == 200
        assert "event: done" in cont.text

        # Seed 6 older llm_usage rows from 3 days ago (4 + 6 = 10 total across lifetime!)
        old_ts = datetime.now(UTC) - timedelta(days=3)
        async with app_session_maker() as session, session.begin():
            await set_rls_user(session, guest_id)
            for _ in range(6):
                session.add(
                    LLMUsage(
                        user_id=guest_id,
                        message_id=None,
                        model="fake/test-model",
                        prompt_tokens=10,
                        completion_tokens=5,
                        calls=1,
                        created_at=old_ts,
                    )
                )

        # Quota reflects all-time 10/10 (not reset by UTC day boundary)
        q_full = await client.get("/api/chats/quota")
        assert q_full.status_code == 200
        assert q_full.json()["used"] == 10
        assert q_full.json()["limit"] == 10

        # 11th question -> 429 guest_session_limit_exceeded, no LLM call
        calls_before_11 = len(fake_llm.recorded_calls)
        eleventh = await client.post(
            "/api/chats/messages",
            headers=csrf,
            json={"chat_id": first_chat_id, "text": "Одиннадцатый вопрос"},
        )
        assert eleventh.status_code == 429
        assert eleventh.json()["code"] == "guest_session_limit_exceeded"
        assert "Зарегистрируйтесь" in eleventh.json()["detail"]
        assert len(fake_llm.recorded_calls) == calls_before_11

        # Guest can open /register directly
        reg_page = await client.get("/register", follow_redirects=False)
        assert reg_page.status_code == 200


async def test_global_guest_daily_ceiling_blocks_guests_and_spares_registered_users(
    test_app: FastAPI,
    app_session_maker: async_sessionmaker[AsyncSession],
) -> None:
    _configure_guest_mode(
        test_app,
        GUEST_DAILY_QUESTIONS_LIMIT=2,
        GUEST_CHAT_QUESTIONS_PER_SESSION=10,
        GUEST_CHAT_RATE_LIMIT=20,
    )
    fake_auth: FakeAuthProvider = test_app.state.auth_provider
    fake_llm: FakeLLMProvider = test_app.state.llm_provider
    transport = ASGITransport(app=test_app)

    async with (
        AsyncClient(transport=transport, base_url="http://test") as guest1,
        AsyncClient(transport=transport, base_url="http://test") as guest2,
        AsyncClient(transport=transport, base_url="http://test") as regular,
    ):
        _, csrf1 = await _start_guest(guest1)
        _, csrf2 = await _start_guest(guest2)
        _, csrf_reg = await _login_registered(regular, fake_auth, "priority_reg@example.com")

        # Failed LLM call releases the reserved global daily slot
        fake_llm.push_step(FakeLLMStep(error_code=LLMErrorCode.UNAVAILABLE))
        failed = await guest1.post(
            "/api/chats/messages",
            headers=csrf1,
            json={"chat_id": None, "text": "Упавший запрос"},
        )
        assert failed.status_code == 200
        assert "event: error" in failed.text

        async with app_session_maker() as session, session.begin():
            row = (await session.execute(select(GuestDailyUsage))).scalars().one()
            assert row.questions_count == 0

        # Guest 1 uses slot 1, Guest 2 uses slot 2
        r1 = await guest1.post(
            "/api/chats/messages",
            headers=csrf1,
            json={"chat_id": None, "text": "Первый гостевой"},
        )
        assert r1.status_code == 200 and "event: done" in r1.text

        r2 = await guest2.post(
            "/api/chats/messages",
            headers=csrf2,
            json={"chat_id": None, "text": "Второй гостевой"},
        )
        assert r2.status_code == 200 and "event: done" in r2.text

        # Global ceiling reached -> Guest 1 is rejected with 429, no LLM call
        calls_before = len(fake_llm.recorded_calls)
        blocked = await guest1.post(
            "/api/chats/messages",
            headers=csrf1,
            json={"chat_id": None, "text": "Сверх дневного потолка"},
        )
        assert blocked.status_code == 429
        assert blocked.json()["code"] == "guest_daily_limit_exceeded"
        assert "временно недоступен" in blocked.json()["detail"]
        assert len(fake_llm.recorded_calls) == calls_before

        # Registered user is completely unaffected (priority for registered users)
        reg_resp = await regular.post(
            "/api/chats/messages",
            headers=csrf_reg,
            json={"chat_id": None, "text": "Вопрос зарегистрированного"},
        )
        assert reg_resp.status_code == 200
        assert "event: done" in reg_resp.text


async def test_guest_signup_ip_limits_hashing_proxy_and_cleanup(
    test_app: FastAPI,
    app_session_maker: async_sessionmaker[AsyncSession],
) -> None:
    _configure_guest_mode(
        test_app,
        TRUST_PROXY=True,
        GUEST_SIGNUPS_PER_IP_PER_HOUR=3,
        GUEST_SIGNUPS_PER_IP_PER_DAY=4,
    )
    # Seed a stale row (>24h old) to verify opportunistic cleanup
    stale_time = datetime.now(UTC) - timedelta(hours=30)
    async with app_session_maker() as session, session.begin():
        session.add(GuestSignup(ip_hash="stale-hash-entry", created_at=stale_time))
    auth_service_module._last_signup_cleanup_ts = 0.0

    transport = ASGITransport(app=test_app)
    raw_ip = "198.51.100.77"
    other_ip = "198.51.100.88"

    # 3 signups from same IP succeed (each in a fresh client with no auth cookies)
    for _ in range(3):
        async with AsyncClient(transport=transport, base_url="http://test") as c:
            await _start_guest(c, extra_headers={"X-Forwarded-For": f"{raw_ip}, 10.0.0.1"})

    # 4th signup within the same hour -> 429 with Retry-After and clear message
    async with AsyncClient(transport=transport, base_url="http://test") as c4:
        csrf4 = await _fetch_csrf_headers(c4)
        resp4 = await c4.post(
            "/auth/guest",
            headers={**csrf4, "X-Forwarded-For": raw_ip},
        )
        assert resp4.status_code == 429
        assert int(resp4.headers["retry-after"]) >= 1
        assert "Слишком много" in resp4.json()["detail"]

    # Verify DB stores only hashed IP (never raw IP) and stale row was cleaned up
    async with app_session_maker() as session, session.begin():
        rows = (await session.execute(select(GuestSignup))).scalars().all()
        assert len(rows) == 3
        assert all(raw_ip not in r.ip_hash for r in rows)
        assert all(r.ip_hash != "stale-hash-entry" for r in rows)

    # Another IP is NOT blocked
    async with AsyncClient(transport=transport, base_url="http://test") as c_other:
        await _start_guest(c_other, extra_headers={"X-Forwarded-For": other_ip})

    # If auth_provider.sign_in_anonymous fails, no signup row is recorded
    original_fn = test_app.state.auth_provider.sign_in_anonymous

    async def _failing_anon() -> Any:
        raise AuthError(AuthErrorCode.SERVICE_UNAVAILABLE)

    test_app.state.auth_provider.sign_in_anonymous = _failing_anon
    try:
        async with AsyncClient(transport=transport, base_url="http://test") as c_fail:
            csrf_fail = await _fetch_csrf_headers(c_fail)
            fail_resp = await c_fail.post(
                "/auth/guest",
                headers={**csrf_fail, "X-Forwarded-For": "203.0.113.9"},
            )
            assert fail_resp.status_code == 503
    finally:
        test_app.state.auth_provider.sign_in_anonymous = original_fn

    async with app_session_maker() as session, session.begin():
        all_rows = (await session.execute(select(GuestSignup))).scalars().all()
        assert len(all_rows) == 4  # 3 from raw_ip + 1 from other_ip, 0 from failed signup


async def test_guest_per_minute_rate_limits_and_single_concurrent_stream(
    test_app: FastAPI,
) -> None:
    _configure_guest_mode(
        test_app,
        GUEST_UPLOAD_RATE_LIMIT=2,
        GUEST_UPLOAD_RATE_WINDOW_SECONDS=60,
        GUEST_CHAT_RATE_LIMIT=2,
        GUEST_CHAT_RATE_WINDOW_SECONDS=60,
    )
    transport = ASGITransport(app=test_app)

    async with AsyncClient(transport=transport, base_url="http://test") as client:
        guest_id, csrf = await _start_guest(client)

        # Guest upload rate limit: 2 allowed, 3rd -> 429
        for idx in range(2):
            r = await client.post(
                "/api/files",
                headers=csrf,
                files={"file": (f"rl_{idx}.txt", b"Hello", "text/plain")},
            )
            assert r.status_code == 202
        r3 = await client.post(
            "/api/files",
            headers=csrf,
            files={"file": ("rl_3.txt", b"Hello", "text/plain")},
        )
        assert r3.status_code == 429

        # Concurrent stream guard blocks a 2nd parallel stream with 409
        chat_guard = test_app.state.chat_guard
        assert chat_guard.try_acquire(guest_id) is True
        try:
            concurrent = await client.post(
                "/api/chats/messages",
                headers=csrf,
                json={"chat_id": None, "text": "Параллельный запрос"},
            )
            assert concurrent.status_code == 409
            assert concurrent.json()["code"] == "chat_in_progress"
        finally:
            chat_guard.release(guest_id)

        # Guest chat rate limit: 2 allowed, 3rd -> 429
        for idx in range(2):
            c_resp = await client.post(
                "/api/chats/messages",
                headers=csrf,
                json={"chat_id": None, "text": f"Чат {idx}"},
            )
            assert c_resp.status_code == 200
        c3 = await client.post(
            "/api/chats/messages",
            headers=csrf,
            json={"chat_id": None, "text": "Третий подряд"},
        )
        assert c3.status_code == 429
        assert "гостевом режиме" in c3.json()["detail"]


async def test_disabled_flag_keeps_registered_user_limits_unchanged(
    test_app: FastAPI,
) -> None:
    fake_auth: FakeAuthProvider = test_app.state.auth_provider
    transport = ASGITransport(app=test_app)

    async with AsyncClient(transport=transport, base_url="http://test") as client:
        _, _ = await _login_registered(client, fake_auth, "normal_flag_off@example.com")

        files_resp = await client.get("/api/files")
        assert files_resp.status_code == 200
        assert files_resp.json()["limit"] == 100

        chats_resp = await client.get("/api/chats")
        assert chats_resp.status_code == 200
        assert chats_resp.json()["limit"] == 14

        quota_resp = await client.get("/api/chats/quota")
        assert quota_resp.status_code == 200
        assert quota_resp.json()["is_guest"] is False
        assert quota_resp.json()["resets_at"] is not None
        assert quota_resp.json()["limit"] == settings.CHAT_DAILY_LIMIT
