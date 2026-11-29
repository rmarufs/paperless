from uuid import UUID

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.cookies import ACCESS_COOKIE_NAME, CSRF_COOKIE_NAME, REFRESH_COOKIE_NAME
from app.core.csrf import CSRF_FORM_FIELD, CSRF_HEADER_NAME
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


async def test_register_confirm_login_and_single_profile_and_default_collection(
    test_app: FastAPI,
    app_session_maker: async_sessionmaker[AsyncSession],
) -> None:
    fake_auth: FakeAuthProvider = test_app.state.auth_provider
    transport = ASGITransport(app=test_app)

    async with AsyncClient(
        transport=transport,
        base_url="http://test",
        follow_redirects=False,
    ) as client:
        csrf_headers = await _fetch_csrf_headers(client)

        # 1. Register user
        reg_resp = await client.post(
            "/auth/register",
            headers=csrf_headers,
            json={
                "email": "anna.petrova@example.com",
                "password": "password123",
                "first_name": "Анна",
                "last_name": "Петрова",
                "profession": "Юрист",
            },
        )
        assert reg_resp.status_code == 201
        reg_data = reg_resp.json()
        user_id = UUID(reg_data["user_id"])
        assert reg_data["email"] == "anna.petrova@example.com"
        assert reg_data["email_confirmation_required"] is True

        # 2. Email confirmation via token_hash
        token_hash = fake_auth.get_signup_token_hash("anna.petrova@example.com")
        assert token_hash is not None

        confirm_resp = await client.get(
            "/auth/confirm",
            params={"token_hash": token_hash, "type": "signup"},
        )
        assert confirm_resp.status_code == 303
        assert confirm_resp.headers["location"] == "/"
        assert ACCESS_COOKIE_NAME in client.cookies
        assert REFRESH_COOKIE_NAME in client.cookies

        # 3. Verify profile and default collection "Личное" were created on first login
        profile_repo = ProfileRepository()
        collection_repo = CollectionRepository()
        async with app_session_maker() as session, session.begin():
            await set_rls_user(session, user_id)
            profile = await profile_repo.get_by_user_id(session, user_id)
            assert profile is not None
            assert profile.first_name == "Анна"
            assert profile.last_name == "Петрова"
            assert profile.profession == "Юрист"
            assert profile.email == "anna.petrova@example.com"

            collections = await collection_repo.list_by_user(session, user_id)
            assert len(collections) == 1
            assert collections[0].name == "Личное"
            assert collections[0].is_default is True

        # 4. Second login does not duplicate profile or default collection
        login_resp = await client.post(
            "/auth/login",
            headers=csrf_headers,
            json={
                "email": "anna.petrova@example.com",
                "password": "password123",
            },
        )
        assert login_resp.status_code == 200
        assert login_resp.json()["email"] == "anna.petrova@example.com"

        async with app_session_maker() as session, session.begin():
            await set_rls_user(session, user_id)
            collections_after = await collection_repo.list_by_user(session, user_id)
            assert len(collections_after) == 1


async def test_unconfirmed_email_and_wrong_password_return_clear_localized_errors(
    test_app: FastAPI,
) -> None:
    fake_auth: FakeAuthProvider = test_app.state.auth_provider
    transport = ASGITransport(app=test_app)

    async with AsyncClient(transport=transport, base_url="http://test") as client:
        csrf_headers = await _fetch_csrf_headers(client)

        await client.post(
            "/auth/register",
            headers=csrf_headers,
            json={
                "email": "unconfirmed@example.com",
                "password": "password123",
                "first_name": "Иван",
                "last_name": "Иванов",
                "profession": "Инженер",
            },
        )

        # Unconfirmed email login attempt -> 403 with clear RU message
        unconf_resp = await client.post(
            "/auth/login",
            headers=csrf_headers,
            json={
                "email": "unconfirmed@example.com",
                "password": "password123",
            },
        )
        assert unconf_resp.status_code == 403
        assert unconf_resp.json()["code"] == "email_not_confirmed"
        assert "Почта не подтверждена" in unconf_resp.json()["detail"]

        # Confirm email, then try wrong password -> 401 with clear message
        token_hash = fake_auth.get_signup_token_hash("unconfirmed@example.com")
        assert token_hash is not None
        await client.get("/auth/confirm", params={"token_hash": token_hash, "type": "signup"})

        wrong_pw_resp = await client.post(
            "/auth/login",
            headers=csrf_headers,
            json={
                "email": "unconfirmed@example.com",
                "password": "wrongpassword99",
            },
        )
        assert wrong_pw_resp.status_code == 401
        assert wrong_pw_resp.json()["code"] == "invalid_credentials"
        assert "Неверный email или пароль" in wrong_pw_resp.json()["detail"]


async def test_logout_clears_cookies_and_expired_access_refreshes_automatically(
    test_app: FastAPI,
) -> None:
    fake_auth: FakeAuthProvider = test_app.state.auth_provider
    user = fake_auth.seed_confirmed_user(
        email="session@example.com",
        password="password123",
        first_name="Ольга",
        last_name="Орлова",
        profession="Аналитик",
    )
    transport = ASGITransport(app=test_app)

    async with AsyncClient(transport=transport, base_url="http://test") as client:
        csrf_headers = await _fetch_csrf_headers(client)

        login_resp = await client.post(
            "/auth/login",
            headers=csrf_headers,
            json={"email": "session@example.com", "password": "password123"},
        )
        assert login_resp.status_code == 200
        old_refresh = client.cookies.get(REFRESH_COOKIE_NAME)
        assert old_refresh

        # Replace access_token with an expired token; current_user auto-refreshes
        expired_access = fake_auth.issue_access_token(user.user_id, expires_delta_seconds=-60)
        client.cookies.set(ACCESS_COOKIE_NAME, expired_access, domain="test.local", path="/")

        me_resp = await client.get("/auth/me")
        assert me_resp.status_code == 200
        assert me_resp.json()["email"] == "session@example.com"
        new_access = client.cookies.get(ACCESS_COOKIE_NAME)
        new_refresh = client.cookies.get(REFRESH_COOKIE_NAME)
        assert new_access is not None and new_access != expired_access
        assert new_refresh is not None and new_refresh != old_refresh

        # Logout clears auth cookies and invalidates session
        logout_resp = await client.post("/auth/logout", headers=csrf_headers)
        assert logout_resp.status_code == 200
        assert client.cookies.get(ACCESS_COOKIE_NAME) is None
        assert client.cookies.get(REFRESH_COOKIE_NAME) is None

        me_after_logout = await client.get("/auth/me")
        assert me_after_logout.status_code == 401


async def test_expired_access_token_refreshes_on_get_files_with_browser_cookies(
    test_app: FastAPI,
) -> None:
    fake_auth: FakeAuthProvider = test_app.state.auth_provider
    user = fake_auth.seed_confirmed_user(
        email="files_refresh@example.com",
        password="password123",
        first_name="Мария",
        last_name="Кузнецова",
        profession="Аудитор",
    )
    transport = ASGITransport(app=test_app)

    async with AsyncClient(
        transport=transport,
        base_url="http://test",
        follow_redirects=False,
    ) as client:
        csrf_headers = await _fetch_csrf_headers(client)

        login_resp = await client.post(
            "/auth/login",
            headers=csrf_headers,
            json={"email": "files_refresh@example.com", "password": "password123"},
        )
        assert login_resp.status_code == 200

        set_cookie_headers = login_resp.headers.get_list("set-cookie")
        refresh_header = next(h for h in set_cookie_headers if f"{REFRESH_COOKIE_NAME}=" in h)
        assert "Path=/" in refresh_header
        assert "HttpOnly" in refresh_header
        assert "SameSite=lax" in refresh_header

        old_refresh = client.cookies.get(REFRESH_COOKIE_NAME)
        assert old_refresh is not None

        expired_access = fake_auth.issue_access_token(user.user_id, expires_delta_seconds=-60)
        client.cookies.set(ACCESS_COOKIE_NAME, expired_access, domain="test.local", path="/")

        files_resp = await client.get("/files")
        assert files_resp.status_code == 200
        new_access = files_resp.cookies.get(ACCESS_COOKIE_NAME)
        new_refresh = files_resp.cookies.get(REFRESH_COOKIE_NAME)
        assert new_access is not None and new_access != expired_access
        assert new_refresh is not None and new_refresh != old_refresh


async def test_full_password_reset_flow(test_app: FastAPI) -> None:
    fake_auth: FakeAuthProvider = test_app.state.auth_provider
    fake_auth.seed_confirmed_user(
        email="reset@example.com",
        password="oldpassword123",
        first_name="Пётр",
        last_name="Смирнов",
        profession="Врач",
    )
    transport = ASGITransport(app=test_app)

    async with AsyncClient(
        transport=transport,
        base_url="http://test",
        follow_redirects=False,
    ) as client:
        csrf_headers = await _fetch_csrf_headers(client)

        # Forgot password returns identical response for existing and non-existing email
        forgot_existing = await client.post(
            "/auth/password/forgot",
            headers=csrf_headers,
            json={"email": "reset@example.com"},
        )
        forgot_non_existing = await client.post(
            "/auth/password/forgot",
            headers=csrf_headers,
            json={"email": "nobody@example.com"},
        )
        assert forgot_existing.status_code == 200
        assert forgot_non_existing.status_code == 200
        assert forgot_existing.json() == forgot_non_existing.json()

        # Verify recovery link -> sets cookies and redirects to /reset-password
        recovery_hash = fake_auth.get_recovery_token_hash("reset@example.com")
        assert recovery_hash is not None
        confirm_resp = await client.get(
            "/auth/confirm",
            params={"token_hash": recovery_hash, "type": "recovery"},
        )
        assert confirm_resp.status_code == 303
        assert confirm_resp.headers["location"] == "/reset-password"

        # Update password
        reset_resp = await client.post(
            "/auth/password/reset",
            headers=csrf_headers,
            json={"new_password": "newpassword456"},
        )
        assert reset_resp.status_code == 200

        # Old password fails, new password succeeds
        old_login = await client.post(
            "/auth/login",
            headers=csrf_headers,
            json={"email": "reset@example.com", "password": "oldpassword123"},
        )
        assert old_login.status_code == 401

        new_login = await client.post(
            "/auth/login",
            headers=csrf_headers,
            json={"email": "reset@example.com", "password": "newpassword456"},
        )
        assert new_login.status_code == 200


async def test_request_without_csrf_or_wrong_origin_returns_403_and_form_csrf_works(
    test_app: FastAPI,
) -> None:
    transport = ASGITransport(app=test_app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        csrf_headers = await _fetch_csrf_headers(client)
        csrf_token = csrf_headers[CSRF_HEADER_NAME]

        # Missing CSRF header -> 403
        no_csrf_resp = await client.post(
            "/auth/login",
            json={"email": "a@example.com", "password": "password123"},
        )
        assert no_csrf_resp.status_code == 403
        assert no_csrf_resp.json()["code"] == "csrf_invalid"

        # Mismatched Origin header -> 403
        bad_origin_resp = await client.post(
            "/auth/logout",
            headers={
                **csrf_headers,
                "Origin": "https://attacker.example.com",
            },
        )
        assert bad_origin_resp.status_code == 403
        assert bad_origin_resp.json()["code"] == "origin_invalid"

        # CSRF token passed as form field without X-CSRF-Token header -> accepted (200)
        form_logout_resp = await client.post(
            "/auth/logout",
            data={CSRF_FORM_FIELD: csrf_token},
        )
        assert form_logout_resp.status_code == 200


async def test_files_without_login_redirects_to_login(test_app: FastAPI) -> None:
    transport = ASGITransport(app=test_app)
    async with AsyncClient(
        transport=transport,
        base_url="http://test",
        follow_redirects=False,
    ) as client:
        resp = await client.get("/files")
        assert resp.status_code == 303
        assert resp.headers["location"] == "/login"


async def test_patch_settings_and_user_profile_isolation(test_app: FastAPI) -> None:
    fake_auth: FakeAuthProvider = test_app.state.auth_provider
    fake_auth.seed_confirmed_user(
        email="user1@example.com",
        password="password123",
        first_name="Анна",
        last_name="Первая",
        profession="Юрист",
    )
    fake_auth.seed_confirmed_user(
        email="user2@example.com",
        password="password123",
        first_name="Борис",
        last_name="Второй",
        profession="Бухгалтер",
    )
    transport = ASGITransport(app=test_app)

    async with (
        AsyncClient(transport=transport, base_url="http://test") as client1,
        AsyncClient(transport=transport, base_url="http://test") as client2,
    ):
        csrf1 = await _fetch_csrf_headers(client1)
        csrf2 = await _fetch_csrf_headers(client2)

        login1 = await client1.post(
            "/auth/login",
            headers=csrf1,
            json={"email": "user1@example.com", "password": "password123"},
        )
        login2 = await client2.post(
            "/auth/login",
            headers=csrf2,
            json={"email": "user2@example.com", "password": "password123"},
        )
        assert login1.status_code == 200
        assert login2.status_code == 200

        # Update user1 settings -> language=en, theme=dark
        patch_resp = await client1.patch(
            "/auth/me/settings",
            headers=csrf1,
            json={"language": "en", "theme": "dark"},
        )
        assert patch_resp.status_code == 200
        assert patch_resp.json()["language"] == "en"
        assert patch_resp.json()["theme"] == "dark"
        assert client1.cookies.get("lang") == "en"
        assert client1.cookies.get("theme") == "dark"

        # User 1 sees only User 1's profile with updated settings
        me1 = await client1.get("/auth/me")
        assert me1.status_code == 200
        assert me1.json()["email"] == "user1@example.com"
        assert me1.json()["first_name"] == "Анна"
        assert me1.json()["language"] == "en"
        assert me1.json()["theme"] == "dark"

        # User 2 sees only User 2's profile and untouched settings
        me2 = await client2.get("/auth/me")
        assert me2.status_code == 200
        assert me2.json()["email"] == "user2@example.com"
        assert me2.json()["first_name"] == "Борис"
        assert me2.json()["language"] == "ru"
        assert me2.json()["theme"] == "system"
        assert me1.json()["id"] != me2.json()["id"]
