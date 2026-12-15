from datetime import UTC, datetime, timedelta
from uuid import UUID

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import settings
from app.core.cookies import ACCESS_COOKIE_NAME, CSRF_COOKIE_NAME, REFRESH_COOKIE_NAME
from app.core.csrf import CSRF_HEADER_NAME
from app.db.models.profile import Profile
from app.db.session import set_rls_user
from app.integrations.auth.fake import FakeAuthProvider
from app.repositories.collections import CollectionRepository
from app.repositories.profiles import ProfileRepository


async def _fetch_csrf_headers(client: AsyncClient) -> dict[str, str]:
    resp = await client.get("/health")
    assert resp.status_code == 200
    csrf_token = client.cookies.get(CSRF_COOKIE_NAME)
    assert csrf_token
    return {CSRF_HEADER_NAME: csrf_token}


def _enable_guest_mode(test_app: FastAPI) -> None:
    test_app.state.custom_settings = settings.model_copy(
        update={"GUEST_MODE_ENABLED": True},
    )


async def test_guest_mode_disabled_returns_404_and_redirects_home_to_login(
    test_app: FastAPI,
) -> None:
    fake_auth: FakeAuthProvider = test_app.state.auth_provider
    transport = ASGITransport(app=test_app)

    async with AsyncClient(
        transport=transport,
        base_url="http://test",
        follow_redirects=False,
    ) as client:
        csrf_headers = await _fetch_csrf_headers(client)

        home_resp = await client.get("/")
        assert home_resp.status_code == 303
        assert home_resp.headers["location"] == "/login"

        guest_resp = await client.post("/auth/guest", headers=csrf_headers)
        assert guest_resp.status_code == 404

        # Even if someone has an anonymous token, it is rejected while the flag is off
        anon_session = await fake_auth.sign_in_anonymous()
        client.cookies.set(
            ACCESS_COOKIE_NAME, anon_session.access_token, domain="test.local", path="/"
        )
        client.cookies.set(
            REFRESH_COOKIE_NAME, anon_session.refresh_token, domain="test.local", path="/"
        )
        assert (await client.get("/auth/me")).status_code == 401
        assert (await client.post("/auth/refresh", headers=csrf_headers)).status_code == 401


async def test_welcome_page_shown_when_guest_mode_enabled(test_app: FastAPI) -> None:
    _enable_guest_mode(test_app)
    transport = ASGITransport(app=test_app)

    async with AsyncClient(
        transport=transport,
        base_url="http://test",
        follow_redirects=False,
    ) as client:
        ru_resp = await client.get("/")
        assert ru_resp.status_code == 200
        assert "Попробовать без регистрации" in ru_resp.text
        assert 'action="/auth/guest"' in ru_resp.text
        assert 'href="/login"' in ru_resp.text
        assert 'class="tabs"' not in ru_resp.text

        en_resp = await client.get("/", cookies={"lang": "en", "theme": "dark"})
        assert en_resp.status_code == 200
        assert '<html lang="en" data-theme="dark">' in en_resp.text
        assert "Try without signing up" in en_resp.text
        assert "Sign in" in en_resp.text


async def test_guest_login_requires_csrf_creates_profile_and_is_idempotent(
    test_app: FastAPI,
    app_session_maker: async_sessionmaker[AsyncSession],
) -> None:
    _enable_guest_mode(test_app)
    transport = ASGITransport(app=test_app)

    async with AsyncClient(
        transport=transport,
        base_url="http://test",
        follow_redirects=False,
    ) as client:
        # Without CSRF -> 403
        no_csrf = await client.post("/auth/guest")
        assert no_csrf.status_code == 403
        assert no_csrf.json()["code"] == "csrf_invalid"

        csrf_headers = await _fetch_csrf_headers(client)
        resp = await client.post("/auth/guest", headers=csrf_headers)
        assert resp.status_code == 200
        payload = resp.json()
        assert payload["is_guest"] is True
        assert payload["created"] is True
        assert payload["redirect_url"] == "/"
        guest_id = UUID(payload["user_id"])

        set_cookie_headers = resp.headers.get_list("set-cookie")
        access_header = next(h for h in set_cookie_headers if f"{ACCESS_COOKIE_NAME}=" in h)
        refresh_header = next(h for h in set_cookie_headers if f"{REFRESH_COOKIE_NAME}=" in h)
        assert "HttpOnly" in access_header
        assert "HttpOnly" in refresh_header

        # Verify profile and default collection in DB
        profile_repo = ProfileRepository()
        collection_repo = CollectionRepository()
        async with app_session_maker() as session, session.begin():
            await set_rls_user(session, guest_id)
            profile = await profile_repo.get_by_user_id(session, guest_id)
            assert profile is not None
            assert profile.is_guest is True
            assert profile.first_name == ""
            assert profile.last_name == ""
            assert profile.profession == ""
            assert profile.email == ""
            assert profile.last_seen_at is not None

            collections = await collection_repo.list_by_user(session, guest_id)
            assert len(collections) == 1
            assert collections[0].name == "Личное"
            assert collections[0].is_default is True

        # Calling POST /auth/guest again does not recreate session
        old_access = client.cookies.get(ACCESS_COOKIE_NAME)
        second_resp = await client.post("/auth/guest", headers=csrf_headers)
        assert second_resp.status_code == 200
        assert second_resp.json()["created"] is False
        assert UUID(second_resp.json()["user_id"]) == guest_id
        assert second_resp.json()["is_guest"] is True
        assert client.cookies.get(ACCESS_COOKIE_NAME) == old_access


async def test_post_guest_keeps_existing_registered_user_session(test_app: FastAPI) -> None:
    _enable_guest_mode(test_app)
    fake_auth: FakeAuthProvider = test_app.state.auth_provider
    seeded = fake_auth.seed_confirmed_user(
        email="registered@example.com",
        password="password123",
        first_name="Анна",
    )
    transport = ASGITransport(app=test_app)

    async with AsyncClient(transport=transport, base_url="http://test") as client:
        csrf_headers = await _fetch_csrf_headers(client)
        login_resp = await client.post(
            "/auth/login",
            headers=csrf_headers,
            json={"email": "registered@example.com", "password": "password123"},
        )
        assert login_resp.status_code == 200

        guest_resp = await client.post("/auth/guest", headers=csrf_headers)
        assert guest_resp.status_code == 200
        assert guest_resp.json()["created"] is False
        assert guest_resp.json()["is_guest"] is False
        assert UUID(guest_resp.json()["user_id"]) == seeded.user_id


async def test_guest_last_seen_throttled_to_10_minutes_and_auto_refresh(
    test_app: FastAPI,
    app_session_maker: async_sessionmaker[AsyncSession],
) -> None:
    _enable_guest_mode(test_app)
    fake_auth: FakeAuthProvider = test_app.state.auth_provider
    transport = ASGITransport(app=test_app)

    async with AsyncClient(transport=transport, base_url="http://test") as client:
        csrf_headers = await _fetch_csrf_headers(client)
        start_resp = await client.post("/auth/guest", headers=csrf_headers)
        assert start_resp.status_code == 200
        guest_id = UUID(start_resp.json()["user_id"])

        profile_repo = ProfileRepository()
        async with app_session_maker() as session, session.begin():
            await set_rls_user(session, guest_id)
            profile = await profile_repo.get_by_user_id(session, guest_id)
            assert profile is not None and profile.last_seen_at is not None
            initial_seen = profile.last_seen_at

        # Immediate request does not bump last_seen_at
        me_resp = await client.get("/auth/me")
        assert me_resp.status_code == 200
        assert me_resp.json()["is_guest"] is True
        async with app_session_maker() as session, session.begin():
            await set_rls_user(session, guest_id)
            profile_after = await profile_repo.get_by_user_id(session, guest_id)
            assert profile_after is not None
            assert profile_after.last_seen_at == initial_seen

        # Move last_seen_at back 11 minutes -> next request refreshes it
        stale_time = datetime.now(UTC) - timedelta(minutes=11)
        async with app_session_maker() as session, session.begin():
            await set_rls_user(session, guest_id)
            await session.execute(
                update(Profile).where(Profile.id == guest_id).values(last_seen_at=stale_time)
            )

        assert (await client.get("/auth/me")).status_code == 200
        async with app_session_maker() as session, session.begin():
            await set_rls_user(session, guest_id)
            profile_refreshed = await profile_repo.get_by_user_id(session, guest_id)
            assert profile_refreshed is not None
            assert profile_refreshed.last_seen_at is not None
            assert profile_refreshed.last_seen_at > stale_time

        # Expired access token refreshes automatically and preserves is_guest=True
        expired_access = fake_auth.issue_access_token(guest_id, expires_delta_seconds=-60)
        client.cookies.set(ACCESS_COOKIE_NAME, expired_access, domain="test.local", path="/")
        me_after_refresh = await client.get("/auth/me")
        assert me_after_refresh.status_code == 200
        assert me_after_refresh.json()["is_guest"] is True
        assert client.cookies.get(ACCESS_COOKIE_NAME) != expired_access


async def test_guest_access_to_workspace_and_forbidden_account_routes(
    test_app: FastAPI,
) -> None:
    _enable_guest_mode(test_app)
    processor = test_app.state.file_processor

    async with test_app.router.lifespan_context(test_app):
        transport = ASGITransport(app=test_app)
        async with AsyncClient(
            transport=transport,
            base_url="http://test",
            follow_redirects=False,
        ) as client:
            csrf_headers = await _fetch_csrf_headers(client)
            start_resp = await client.post("/auth/guest", headers=csrf_headers)
            assert start_resp.status_code == 200

            # Home page renders neutral greeting without "User"
            home_resp = await client.get("/")
            assert home_resp.status_code == 200
            assert 'data-guest="true"' in home_resp.text
            assert "Здравствуйте," not in home_resp.text
            assert "Здравствуйте" in home_resp.text

            # Files, chat, collections pages/APIs are accessible
            assert (await client.get("/files")).status_code == 200
            assert (await client.get("/chat")).status_code == 200
            col_resp = await client.post(
                "/api/collections",
                headers=csrf_headers,
                json={"name": "Рабочее"},
            )
            assert col_resp.status_code == 201

            # Upload file, process, and open viewer
            upload_resp = await client.post(
                "/api/files",
                headers=csrf_headers,
                files={"file": ("guest_note.txt", b"Hello from guest document.", "text/plain")},
            )
            assert upload_resp.status_code == 202
            file_id = upload_resp.json()["id"]
            await processor.wait_idle()

            viewer_resp = await client.get(f"/files/{file_id}")
            assert viewer_resp.status_code == 200
            assert "Hello from guest document." in viewer_resp.text

            # Send a question in chat as guest
            chat_resp = await client.post(
                "/api/chats/messages",
                headers=csrf_headers,
                json={"chat_id": None, "text": "Hello from guest"},
            )
            assert chat_resp.status_code == 200
            assert "event: done" in chat_resp.text

            # Forbidden API routes for guest -> 403 with clear localized error
            reset_resp = await client.post(
                "/auth/password/reset",
                headers=csrf_headers,
                json={"new_password": "newpassword456"},
            )
            assert reset_resp.status_code == 403
            assert "гостевом режиме" in reset_resp.json()["detail"]

            settings_resp = await client.patch(
                "/auth/me/settings",
                headers=csrf_headers,
                json={"theme": "dark"},
            )
            assert settings_resp.status_code == 403
            assert "гостевом режиме" in settings_resp.json()["detail"]

            forgot_resp = await client.post(
                "/auth/password/forgot",
                headers=csrf_headers,
                json={"email": "someone@example.com"},
            )
            assert forgot_resp.status_code == 403
            assert "гостевом режиме" in forgot_resp.json()["detail"]

            # Forbidden pages for guest -> 303 redirect to /
            forgot_page = await client.get("/forgot-password")
            assert forgot_page.status_code == 303
            assert forgot_page.headers["location"] == "/"

            reset_page = await client.get("/reset-password")
            assert reset_page.status_code == 303
            assert reset_page.headers["location"] == "/"


async def test_guest_rls_isolation_between_guests_and_registered_user(
    test_app: FastAPI,
) -> None:
    _enable_guest_mode(test_app)
    fake_auth: FakeAuthProvider = test_app.state.auth_provider
    fake_auth.seed_confirmed_user(
        email="owner@example.com",
        password="password123",
        first_name="Ольга",
    )
    transport = ASGITransport(app=test_app)

    async with (
        AsyncClient(transport=transport, base_url="http://test") as guest_a,
        AsyncClient(transport=transport, base_url="http://test") as guest_b,
        AsyncClient(transport=transport, base_url="http://test") as regular,
    ):
        csrf_a = await _fetch_csrf_headers(guest_a)
        csrf_b = await _fetch_csrf_headers(guest_b)
        csrf_r = await _fetch_csrf_headers(regular)

        assert (await guest_a.post("/auth/guest", headers=csrf_a)).status_code == 200
        assert (await guest_b.post("/auth/guest", headers=csrf_b)).status_code == 200
        assert (
            await regular.post(
                "/auth/login",
                headers=csrf_r,
                json={"email": "owner@example.com", "password": "password123"},
            )
        ).status_code == 200

        # Guest A creates a collection and uploads a file
        col_a = await guest_a.post(
            "/api/collections",
            headers=csrf_a,
            json={"name": "Секрет гостя А"},
        )
        assert col_a.status_code == 201
        up_a = await guest_a.post(
            "/api/files",
            headers=csrf_a,
            files={"file": ("secret_a.txt", b"Secret content A", "text/plain")},
        )
        assert up_a.status_code == 202
        file_id_a = up_a.json()["id"]

        # Guest B and registered user see zero files from Guest A and cannot fetch by ID
        assert (await guest_b.get("/api/files")).json()["items"] == []
        assert (await guest_b.get(f"/api/files/{file_id_a}")).status_code == 404
        assert (await regular.get("/api/files")).json()["items"] == []
        assert (await regular.get(f"/api/files/{file_id_a}")).status_code == 404

        col_names_b = [c["name"] for c in (await guest_b.get("/api/collections")).json()["items"]]
        assert "Секрет гостя А" not in col_names_b


async def test_guest_ui_disabled_renders_no_guest_controls_or_banner(
    test_app: FastAPI,
) -> None:
    test_app.state.custom_settings = settings.model_copy(
        update={"GUEST_MODE_ENABLED": False},
    )
    fake_auth: FakeAuthProvider = test_app.state.auth_provider
    fake_auth.seed_confirmed_user(
        email="regular-off@example.com",
        password="password123",
        first_name="Анна",
    )
    transport = ASGITransport(app=test_app)

    async with AsyncClient(transport=transport, base_url="http://test") as client:
        for auth_path in ("/login", "/register"):
            resp = await client.get(auth_path)
            assert resp.status_code == 200
            assert 'id="guest-try-form"' not in resp.text
            assert 'id="guest-try-btn"' not in resp.text

        csrf = await _fetch_csrf_headers(client)
        login_resp = await client.post(
            "/auth/login",
            headers=csrf,
            json={"email": "regular-off@example.com", "password": "password123"},
        )
        assert login_resp.status_code == 200

        for app_path in ("/", "/files", "/chat"):
            page_resp = await client.get(app_path)
            assert page_resp.status_code == 200
            assert 'id="guest-header-indicator"' not in page_resp.text
            assert 'id="guest-notice-banner"' not in page_resp.text
            assert 'id="logout-dialog-body"' not in page_resp.text


async def test_guest_ui_enabled_renders_controls_indicator_banner_and_logout_warning(
    test_app: FastAPI,
) -> None:
    test_app.state.custom_settings = settings.model_copy(
        update={"GUEST_MODE_ENABLED": True, "GUEST_TTL_DAYS": 7},
    )
    fake_auth: FakeAuthProvider = test_app.state.auth_provider
    fake_auth.seed_confirmed_user(
        email="regular-on@example.com",
        password="password123",
        first_name="Игорь",
    )
    transport = ASGITransport(app=test_app)

    async with (
        AsyncClient(transport=transport, base_url="http://test") as guest_client,
        AsyncClient(transport=transport, base_url="http://test") as regular_client,
    ):
        # Anonymous visitor sees secondary guest entry button on /login and /register (RU & EN)
        for auth_path in ("/login", "/register"):
            ru_resp = await guest_client.get(auth_path)
            assert ru_resp.status_code == 200
            assert 'id="guest-try-form"' in ru_resp.text
            assert 'action="/auth/guest"' in ru_resp.text
            assert "Попробовать без регистрации" in ru_resp.text

            en_resp = await guest_client.get(auth_path, cookies={"lang": "en"})
            assert en_resp.status_code == 200
            assert "Try without signing up" in en_resp.text

        # Start guest session
        csrf_g = await _fetch_csrf_headers(guest_client)
        assert (await guest_client.post("/auth/guest", headers=csrf_g)).status_code == 200

        # Guest sees header indicator, one-time banner markup with TTL, and logout warning
        for app_path in ("/", "/files", "/chat"):
            g_resp = await guest_client.get(app_path)
            assert g_resp.status_code == 200
            assert 'id="guest-header-indicator"' in g_resp.text
            assert 'id="guest-header-register"' in g_resp.text
            assert "Гостевой режим" in g_resp.text
            assert 'id="guest-notice-banner"' in g_resp.text
            assert "7" in g_resp.text
            assert 'id="logout-dialog-body"' in g_resp.text

        # EN check for guest UI
        g_en = await guest_client.get("/", cookies={"lang": "en"})
        assert g_en.status_code == 200
        assert "Guest mode" in g_en.text
        assert (
            "Guest data won&#39;t be saved" in g_en.text or "Guest data won't be saved" in g_en.text
        )

        # Existing guest visiting /register does NOT see redundant "try without signing up" form
        g_reg = await guest_client.get("/register")
        assert g_reg.status_code == 200
        assert 'id="guest-try-form"' not in g_reg.text
        assert 'id="guest-try-btn"' not in g_reg.text

        # Regular logged-in user sees NONE of the guest UI elements even when flag is enabled
        csrf_r = await _fetch_csrf_headers(regular_client)
        assert (
            await regular_client.post(
                "/auth/login",
                headers=csrf_r,
                json={"email": "regular-on@example.com", "password": "password123"},
            )
        ).status_code == 200

        for app_path in ("/", "/files", "/chat"):
            r_resp = await regular_client.get(app_path)
            assert r_resp.status_code == 200
            assert 'id="guest-header-indicator"' not in r_resp.text
            assert 'id="guest-notice-banner"' not in r_resp.text
            assert 'id="logout-dialog-body"' not in r_resp.text
