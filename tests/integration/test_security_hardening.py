import asyncio
import logging
from typing import Any
from uuid import UUID

import pytest
from fastapi import FastAPI
from fastapi.routing import APIRoute
from httpx import ASGITransport, AsyncClient
from sqlalchemy import pool
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.config import Settings, settings
from app.core.cookies import ACCESS_COOKIE_NAME, CSRF_COOKIE_NAME, REFRESH_COOKIE_NAME
from app.core.csrf import CSRF_HEADER_NAME
from app.core.rate_limit import InMemoryRateLimiter
from app.core.security import (
    CONTENT_SECURITY_POLICY,
    PERMISSIONS_POLICY,
    REQUEST_ID_HEADER,
    STRICT_TRANSPORT_SECURITY,
)
from app.db.session import set_rls_user
from app.integrations.auth.fake import FakeAuthProvider
from app.integrations.llm.fake import FakeLLMProvider
from app.main import create_app
from app.repositories.chunks import ChunkRepository
from app.services.files import AsyncFileProcessor
from app.services.health import verify_production_startup


class _ManualClock:
    def __init__(self, initial: float = 1000.0) -> None:
        self.now = initial

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


async def _fetch_csrf_headers(client: AsyncClient) -> dict[str, str]:
    resp = await client.get("/health")
    assert resp.status_code == 200
    token = client.cookies.get(CSRF_COOKIE_NAME)
    assert token
    return {CSRF_HEADER_NAME: token}


async def _register_and_login(
    client: AsyncClient,
    fake_auth: FakeAuthProvider,
    *,
    email: str,
    password: str = "password123",
) -> tuple[UUID, dict[str, str]]:
    user = fake_auth.seed_confirmed_user(
        email=email,
        password=password,
        first_name="Тест",
        last_name="Юзер",
        profession="Инженер",
    )
    csrf_headers = await _fetch_csrf_headers(client)
    login_resp = await client.post(
        "/auth/login",
        headers=csrf_headers,
        json={"email": email, "password": password},
    )
    assert login_resp.status_code == 200
    return user.user_id, csrf_headers


def _assert_base_security_headers(headers: Any, *, expect_hsts: bool = False) -> None:
    assert headers.get("content-security-policy") == CONTENT_SECURITY_POLICY
    assert headers.get("x-content-type-options") == "nosniff"
    assert headers.get("referrer-policy") == "same-origin"
    assert headers.get("permissions-policy") == PERMISSIONS_POLICY
    assert headers.get(REQUEST_ID_HEADER)
    if expect_hsts:
        assert headers.get("strict-transport-security") == STRICT_TRANSPORT_SECURITY
    else:
        assert "strict-transport-security" not in headers


def _iter_api_routes(routes: Any) -> list[APIRoute]:
    collected: list[APIRoute] = []
    for route in routes:
        if isinstance(route, APIRoute) and route.path.startswith("/api"):
            collected.append(route)
        else:
            nested = getattr(route, "original_router", None)
            if nested is not None and hasattr(nested, "routes"):
                collected.extend(_iter_api_routes(nested.routes))
            elif hasattr(route, "routes"):
                collected.extend(_iter_api_routes(route.routes))
    return collected


# ---------------------------------------------------------------------------
# 1. Single-pass isolation sweep across ALL /api routes from app.routes
# ---------------------------------------------------------------------------


async def test_all_api_routes_enforce_isolation_in_single_pass(
    test_app: FastAPI,
    app_session_maker: async_sessionmaker[AsyncSession],
) -> None:
    processor: AsyncFileProcessor = test_app.state.file_processor
    test_app.state.llm_provider = FakeLLMProvider(mode="search")
    fake_auth: FakeAuthProvider = test_app.state.auth_provider
    transport = ASGITransport(app=test_app)

    secret_collection_name = "СекретнаяКоллекцияАльфа99"
    secret_file_title = "СекретныйДоговорБета88.txt"
    secret_file_body = "УникальныйТокенГамма77 сумма 987654 рублей"
    secret_chat_title = "СекретныйЧатДельта66"
    secret_chat_question = "Расскажи про УникальныйТокенГамма77"

    async with test_app.router.lifespan_context(test_app):
        # Seed User A resources: collection, ready file with chunk, saved chat
        async with AsyncClient(transport=transport, base_url="http://test") as client_a:
            user_a_id, csrf_a = await _register_and_login(
                client_a,
                fake_auth,
                email="isolation-owner@example.com",
            )

            col_resp = await client_a.post(
                "/api/collections",
                headers=csrf_a,
                json={"name": secret_collection_name},
            )
            assert col_resp.status_code == 201
            foreign_collection_id = col_resp.json()["id"]

            upload_resp = await client_a.post(
                "/api/files",
                headers=csrf_a,
                data={"collection_id": foreign_collection_id},
                files={
                    "file": (
                        secret_file_title,
                        secret_file_body.encode("utf-8"),
                        "text/plain",
                    )
                },
            )
            assert upload_resp.status_code == 202
            foreign_file_id = upload_resp.json()["id"]
            async with asyncio.timeout(15.0):
                await processor.wait_idle()

            async with app_session_maker() as session, session.begin():
                await set_rls_user(session, user_a_id)
                chunks = await ChunkRepository().list_by_file_id(
                    session,
                    user_a_id,
                    UUID(foreign_file_id),
                )
                assert chunks
                foreign_chunk_id = str(chunks[0].id)

            msg_resp = await client_a.post(
                "/api/chats/messages",
                headers=csrf_a,
                json={"text": secret_chat_question},
            )
            assert msg_resp.status_code == 200
            chats_resp = await client_a.get("/api/chats")
            assert chats_resp.status_code == 200
            foreign_chat_id = chats_resp.json()["items"][0]["id"]

            rename_resp = await client_a.patch(
                f"/api/chats/{foreign_chat_id}",
                headers=csrf_a,
                json={"title": secret_chat_title},
            )
            assert rename_resp.status_code == 200

        forbidden_leaks = (
            secret_collection_name,
            secret_file_title,
            "УникальныйТокенГамма77",
            "987654",
            secret_chat_title,
            foreign_file_id,
            foreign_collection_id,
            foreign_chat_id,
            foreign_chunk_id,
        )

        foreign_id_map = {
            "file_id": foreign_file_id,
            "collection_id": foreign_collection_id,
            "chat_id": foreign_chat_id,
            "chunk_id": foreign_chunk_id,
        }

        api_routes = _iter_api_routes(test_app.routes)
        assert len(api_routes) >= 18

        exercised: set[tuple[str, str]] = set()

        async with AsyncClient(transport=transport, base_url="http://test") as client_b:
            _, csrf_b = await _register_and_login(
                client_b,
                fake_auth,
                email="isolation-intruder@example.com",
            )

            for route in api_routes:
                methods = sorted(
                    m for m in (route.methods or set()) if m not in {"HEAD", "OPTIONS"}
                )
                for method in methods:
                    exercised.add((method, route.path))
                    path = route.path
                    has_path_id = False
                    for param in route.dependant.path_params:
                        has_path_id = True
                        replacement = foreign_id_map.get(param.name, foreign_file_id)
                        path = path.replace("{" + param.name + "}", replacement)

                    query_params: dict[str, Any] = {}
                    for qparam in route.dependant.query_params:
                        if qparam.name == "collection_id":
                            query_params["collection_id"] = foreign_collection_id
                        elif qparam.name == "chunk":
                            query_params["chunk"] = foreign_chunk_id
                        elif qparam.name == "q":
                            query_params["q"] = secret_file_title
                        elif qparam.name == "part":
                            query_params["part"] = 0

                    is_mutating = method in {"POST", "PUT", "PATCH", "DELETE"}
                    is_multipart_upload = method == "POST" and (
                        route.path == "/api/files" or route.path.endswith("/replace")
                    )

                    request_kwargs: dict[str, Any] = {"params": query_params}
                    targets_foreign_in_body = False

                    if is_multipart_upload:
                        request_kwargs["files"] = {
                            "file": ("probe.txt", b"Hello probe content", "text/plain")
                        }
                        if route.path == "/api/files":
                            request_kwargs["data"] = {"collection_id": foreign_collection_id}
                            targets_foreign_in_body = True
                    elif route.dependant.body_params:
                        body_payload: dict[str, Any] = {}
                        for bparam in route.dependant.body_params:
                            model_type = bparam.field_info.annotation
                            model_fields = getattr(model_type, "model_fields", None)
                            if isinstance(model_fields, dict):
                                for fname in model_fields:
                                    if fname == "collection_id":
                                        body_payload[fname] = foreign_collection_id
                                        targets_foreign_in_body = True
                                    elif fname == "chat_id":
                                        body_payload[fname] = foreign_chat_id
                                        targets_foreign_in_body = True
                                    elif fname == "file_id":
                                        body_payload[fname] = foreign_file_id
                                        targets_foreign_in_body = True
                                    elif fname == "chunk_id":
                                        body_payload[fname] = foreign_chunk_id
                                        targets_foreign_in_body = True
                                    elif fname in {"name", "title"}:
                                        body_payload[fname] = "ЧужоеПереименование"
                                    elif fname == "text":
                                        body_payload[fname] = "УникальныйТокенГамма77"
                        request_kwargs["json"] = body_payload

                    # First: mutating route without CSRF must return 403 and leak nothing
                    if is_mutating:
                        no_csrf_resp = await client_b.request(method, path, **request_kwargs)
                        assert no_csrf_resp.status_code == 403, (
                            f"Expected 403 without CSRF on {method} {route.path}, "
                            f"got {no_csrf_resp.status_code}"
                        )
                        for secret in forbidden_leaks:
                            assert secret not in no_csrf_resp.text

                    # Second: authenticated request with valid CSRF
                    resp = await client_b.request(
                        method,
                        path,
                        headers=csrf_b if is_mutating else None,
                        **request_kwargs,
                    )

                    if has_path_id or targets_foreign_in_body:
                        assert resp.status_code == 404, (
                            f"Expected 404 for foreign resource on {method} {route.path}, "
                            f"got {resp.status_code}: {resp.text}"
                        )
                    else:
                        assert resp.status_code in {200, 201}, (
                            f"Expected 200/201 on {method} {route.path}, got {resp.status_code}"
                        )

                    for secret in forbidden_leaks:
                        assert secret not in resp.text, (
                            f"Foreign secret {secret!r} leaked by {method} {route.path}"
                        )

            # Also check chat search without foreign chat_id does not leak User A's file content
            chat_probe = await client_b.post(
                "/api/chats/messages",
                headers=csrf_b,
                json={"text": "УникальныйТокенГамма77"},
            )
            assert chat_probe.status_code == 200
            assert "В ваших файлах этого нет" in chat_probe.text
            for secret in (
                secret_collection_name,
                secret_file_title,
                "987654",
                secret_chat_title,
                foreign_file_id,
                foreign_collection_id,
                foreign_chat_id,
                foreign_chunk_id,
            ):
                assert secret not in chat_probe.text

        expected_pairs = {
            (method, route.path)
            for route in api_routes
            for method in (route.methods or set())
            if method not in {"HEAD", "OPTIONS"}
        }
        assert exercised == expected_pairs


# ---------------------------------------------------------------------------
# 2. Rate limiting: login, register, forgot password, file upload, TRUST_PROXY
# ---------------------------------------------------------------------------


async def test_rate_limits_login_register_forgot_upload_and_trust_proxy(
    test_app: FastAPI,
) -> None:
    clock = _ManualClock(5000.0)
    test_app.state.rate_limiter = InMemoryRateLimiter(clock=clock)
    fake_auth: FakeAuthProvider = test_app.state.auth_provider
    fake_auth.seed_confirmed_user(
        email="victim@example.com",
        password="correctpassword123",
        first_name="Иван",
        last_name="Иванов",
        profession="Инженер",
    )

    transport = ASGITransport(app=test_app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        csrf = await _fetch_csrf_headers(client)

        # Login: 5 failed attempts allowed (401), 6th returns 429 with Retry-After
        for _ in range(5):
            r = await client.post(
                "/auth/login",
                headers=csrf,
                json={"email": "victim@example.com", "password": "wrongpassword"},
            )
            assert r.status_code == 401

        r6 = await client.post(
            "/auth/login",
            headers=csrf,
            json={"email": "victim@example.com", "password": "correctpassword123"},
        )
        assert r6.status_code == 429
        assert int(r6.headers["retry-after"]) >= 1
        assert "Слишком много" in r6.json()["detail"]
        _assert_base_security_headers(r6.headers)

        # English localization on 429
        client.cookies.set("lang", "en")
        r6_en = await client.post(
            "/auth/login",
            headers=csrf,
            json={"email": "victim@example.com", "password": "correctpassword123"},
        )
        client.cookies.delete("lang")
        assert r6_en.status_code == 429
        assert "Too many" in r6_en.json()["detail"]

        # With TRUST_PROXY=False (default), spoofing X-Forwarded-For does NOT bypass rate limit
        r_spoof = await client.post(
            "/auth/login",
            headers={**csrf, "X-Forwarded-For": "198.51.100.99"},
            json={"email": "victim@example.com", "password": "correctpassword123"},
        )
        assert r_spoof.status_code == 429

        # After 60s window expires, login succeeds again
        clock.advance(61.0)
        r_ok = await client.post(
            "/auth/login",
            headers=csrf,
            json={"email": "victim@example.com", "password": "correctpassword123"},
        )
        assert r_ok.status_code == 200

        # Login IP-wide limit: 20 attempts across different emails in 60s, 21st -> 429
        test_app.state.rate_limiter.clear()
        for i in range(20):
            resp = await client.post(
                "/auth/login",
                headers=csrf,
                json={"email": f"u{i}@example.com", "password": "wrongpassword"},
            )
            assert resp.status_code == 401
        r21 = await client.post(
            "/auth/login",
            headers=csrf,
            json={"email": "u21@example.com", "password": "wrongpassword"},
        )
        assert r21.status_code == 429
        assert int(r21.headers["retry-after"]) >= 1

        # With TRUST_PROXY=True, a distinct X-Forwarded-For IP gets its own bucket
        test_app.state.custom_settings = settings.model_copy(update={"TRUST_PROXY": True})
        r_proxy = await client.post(
            "/auth/login",
            headers={**csrf, "X-Forwarded-For": "203.0.113.55, 10.0.0.1"},
            json={"email": "victim@example.com", "password": "correctpassword123"},
        )
        assert r_proxy.status_code == 200
        test_app.state.custom_settings = None

        # Register: 3 per minute per IP, 4th -> 429, after 60s allowed again
        test_app.state.rate_limiter.clear()
        for i in range(3):
            reg = await client.post(
                "/auth/register",
                headers=csrf,
                json={
                    "email": f"reg{i}@example.com",
                    "password": "password123",
                    "first_name": "Имя",
                    "last_name": "Фамилия",
                    "profession": "Врач",
                },
            )
            assert reg.status_code == 201
        reg4 = await client.post(
            "/auth/register",
            headers=csrf,
            json={
                "email": "reg4@example.com",
                "password": "password123",
                "first_name": "Имя",
                "last_name": "Фамилия",
                "profession": "Врач",
            },
        )
        assert reg4.status_code == 429
        assert int(reg4.headers["retry-after"]) >= 1
        clock.advance(61.0)
        reg5 = await client.post(
            "/auth/register",
            headers=csrf,
            json={
                "email": "reg5@example.com",
                "password": "password123",
                "first_name": "Имя",
                "last_name": "Фамилия",
                "profession": "Врач",
            },
        )
        assert reg5.status_code == 201

        # Forgot password: 3 per hour per email, 4th -> 429, after 3600s allowed again
        for _ in range(3):
            fp = await client.post(
                "/auth/password/forgot",
                headers=csrf,
                json={"email": "victim@example.com"},
            )
            assert fp.status_code == 200
        fp4 = await client.post(
            "/auth/password/forgot",
            headers=csrf,
            json={"email": "VICTIM@example.com"},
        )
        assert fp4.status_code == 429
        assert int(fp4.headers["retry-after"]) >= 1
        clock.advance(3601.0)
        fp5 = await client.post(
            "/auth/password/forgot",
            headers=csrf,
            json={"email": "victim@example.com"},
        )
        assert fp5.status_code == 200

        # File upload: 30 per minute per user, 31st -> 429, after 60s allowed again
        test_app.state.rate_limiter.clear()
        for i in range(30):
            up = await client.post(
                "/api/files",
                headers=csrf,
                files={"file": (f"doc_{i}.txt", f"Текст документа {i}".encode(), "text/plain")},
            )
            assert up.status_code == 202
        up31 = await client.post(
            "/api/files",
            headers=csrf,
            files={"file": ("doc_31.txt", b"Too many uploads", "text/plain")},
        )
        assert up31.status_code == 429
        assert int(up31.headers["retry-after"]) >= 1
        assert "Слишком много загрузок" in up31.json()["detail"]

        clock.advance(61.0)
        up32 = await client.post(
            "/api/files",
            headers=csrf,
            files={"file": ("doc_32.txt", b"Allowed after window", "text/plain")},
        )
        assert up32.status_code == 202


# ---------------------------------------------------------------------------
# 3. Security headers, CSP, HSTS, Secure cookies, and /docs disabled in prod
# ---------------------------------------------------------------------------


async def test_security_headers_csp_hsts_cookies_and_docs_in_production(
    test_app: FastAPI,
) -> None:
    # Non-production: headers present, HSTS absent, /openapi.json & /docs enabled
    transport = ASGITransport(app=test_app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        html_resp = await client.get("/login")
        assert html_resp.status_code == 200
        _assert_base_security_headers(html_resp.headers, expect_hsts=False)

        api_resp = await client.get("/health")
        assert api_resp.status_code == 200
        _assert_base_security_headers(api_resp.headers, expect_hsts=False)

        static_resp = await client.get("/static/css/base.css")
        assert static_resp.status_code == 200
        _assert_base_security_headers(static_resp.headers, expect_hsts=False)

        docs_resp = await client.get("/docs")
        assert docs_resp.status_code == 200
        openapi_resp = await client.get("/openapi.json")
        assert openapi_resp.status_code == 200

        # Non-prod CSRF cookie must NOT be Secure, must be SameSite=lax and not HttpOnly
        csrf_cookies = [
            h
            for h in html_resp.headers.get_list("set-cookie")
            if h.startswith(f"{CSRF_COOKIE_NAME}=")
        ]
        assert csrf_cookies
        assert "samesite=lax" in csrf_cookies[0].lower()
        assert "secure" not in csrf_cookies[0].lower()
        assert "httponly" not in csrf_cookies[0].lower()

    # Production app: HSTS present, /docs /redoc /openapi.json disabled, Secure cookies
    prod_settings = Settings(
        _env_file=None,
        ENV="production",
        AUTH_PROVIDER="supabase",
        LLM_PROVIDER="openrouter",
        OPENROUTER_API_KEY="sk-or-test-key",
        SECRET_KEY="p" * 40,
    )
    fake_auth = FakeAuthProvider()
    fake_llm = FakeLLMProvider()
    prod_app = create_app(
        prod_settings,
        auth_provider=fake_auth,
        llm_provider=fake_llm,
        session_factory=test_app.state.session_factory,
    )
    prod_app.dependency_overrides = dict(test_app.dependency_overrides)

    prod_transport = ASGITransport(app=prod_app)
    async with AsyncClient(
        transport=prod_transport, base_url="https://paperless.example"
    ) as client:
        login_page_resp = await client.get("/login")
        assert login_page_resp.status_code == 200
        _assert_base_security_headers(login_page_resp.headers, expect_hsts=True)

        csrf_headers_list = [
            h
            for h in login_page_resp.headers.get_list("set-cookie")
            if h.startswith(f"{CSRF_COOKIE_NAME}=")
        ]
        assert csrf_headers_list
        assert "; secure" in csrf_headers_list[0].lower()
        assert "samesite=lax" in csrf_headers_list[0].lower()

        for disabled_path in ("/docs", "/redoc", "/openapi.json"):
            resp = await client.get(disabled_path)
            assert resp.status_code == 404
            _assert_base_security_headers(resp.headers, expect_hsts=True)

        # Login in prod sets HttpOnly + Secure + SameSite=lax auth cookies
        fake_auth.seed_confirmed_user(
            email="prod-cookie@example.com",
            password="password123",
            first_name="Анна",
            last_name="Петрова",
            profession="Юрист",
        )
        csrf_token = client.cookies.get(CSRF_COOKIE_NAME)
        assert csrf_token
        login_resp = await client.post(
            "/auth/login",
            headers={CSRF_HEADER_NAME: csrf_token},
            json={"email": "prod-cookie@example.com", "password": "password123"},
        )
        assert login_resp.status_code == 200
        set_cookies = login_resp.headers.get_list("set-cookie")
        for cookie_name in (ACCESS_COOKIE_NAME, REFRESH_COOKIE_NAME):
            matching = [h for h in set_cookies if h.startswith(f"{cookie_name}=")]
            assert matching
            lower = matching[0].lower()
            assert "httponly" in lower
            assert "samesite=lax" in lower
            assert "; secure" in lower


# ---------------------------------------------------------------------------
# 4. 500 error page + API JSON 500, 413 body limit, and safe request_id logging
# ---------------------------------------------------------------------------


async def test_500_error_page_and_api_json_without_traceback(test_app: FastAPI) -> None:
    secret_boom = "SUPER_SECRET_DB_INTERNAL_DETAIL_XYZ123"

    @test_app.get("/_test_boom_page")
    async def _boom_page() -> str:
        raise RuntimeError(secret_boom)

    @test_app.get("/api/_test_boom_api")
    async def _boom_api() -> dict[str, str]:
        raise RuntimeError(secret_boom)

    transport = ASGITransport(app=test_app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        page_resp = await client.get("/_test_boom_page")
        assert page_resp.status_code == 500
        assert "text/html" in page_resp.headers["content-type"]
        assert "Что-то пошло не так" in page_resp.text
        assert "Traceback" not in page_resp.text
        assert secret_boom not in page_resp.text
        _assert_base_security_headers(page_resp.headers)

        api_resp = await client.get("/api/_test_boom_api")
        assert api_resp.status_code == 500
        assert "application/json" in api_resp.headers["content-type"]
        body = api_resp.json()
        assert list(body.keys()) == ["detail"]
        assert "Traceback" not in api_resp.text
        assert secret_boom not in api_resp.text
        _assert_base_security_headers(api_resp.headers)

        client.cookies.set("lang", "en")
        api_resp_en = await client.get("/api/_test_boom_api")
        assert api_resp_en.status_code == 500
        assert "internal server error" in api_resp_en.json()["detail"].lower()


async def test_request_body_over_10mb_returns_413_immediately(test_app: FastAPI) -> None:
    transport = ASGITransport(app=test_app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        csrf = await _fetch_csrf_headers(client)

        # Oversized Content-Length (> 10 MB) rejected immediately with 413
        resp = await client.post(
            "/api/files",
            headers={**csrf, "Content-Length": str(10 * 1024 * 1024 + 1)},
            content=b"small",
        )
        assert resp.status_code == 413
        assert resp.json()["code"] == "request_too_large"
        assert "10" in resp.json()["detail"]
        _assert_base_security_headers(resp.headers)


async def test_request_id_header_and_safe_access_logs(
    test_app: FastAPI,
    caplog: pytest.LogCaptureFixture,
) -> None:
    fake_auth: FakeAuthProvider = test_app.state.auth_provider
    secret_password = "UltraSecretPassword_987654!"
    secret_doc_text = "ConfidentialDocumentSecretText_445566"
    secret_question = "SecretUserChatQuestion_778899"

    fake_auth.seed_confirmed_user(
        email="log-audit@example.com",
        password=secret_password,
        first_name="Олег",
        last_name="Сидоров",
        profession="Аналитик",
    )

    transport = ASGITransport(app=test_app)
    with caplog.at_level(logging.INFO):
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            csrf = await _fetch_csrf_headers(client)
            login_resp = await client.post(
                "/auth/login",
                headers=csrf,
                json={"email": "log-audit@example.com", "password": secret_password},
            )
            assert login_resp.status_code == 200
            req_id = login_resp.headers[REQUEST_ID_HEADER]
            assert len(req_id) >= 16

            access_token = client.cookies.get(ACCESS_COOKIE_NAME)
            assert access_token

            upload_resp = await client.post(
                "/api/files",
                headers=csrf,
                files={"file": ("audit.txt", secret_doc_text.encode("utf-8"), "text/plain")},
            )
            assert upload_resp.status_code == 202

            chat_resp = await client.post(
                "/api/chats/messages",
                headers=csrf,
                json={"text": secret_question},
            )
            assert chat_resp.status_code == 200

    access_messages = [rec.message for rec in caplog.records if rec.name == "app.access"]
    assert any(
        f"request_id={req_id}" in msg and "path=/auth/login" in msg for msg in access_messages
    )

    all_log_text = "\n".join(rec.getMessage() for rec in caplog.records)
    for sensitive in (
        secret_password,
        access_token,
        csrf[CSRF_HEADER_NAME],
        secret_doc_text,
        secret_question,
    ):
        assert sensitive not in all_log_text


# ---------------------------------------------------------------------------
# 5. Production startup rejects BYPASSRLS / superuser DB role, accepts paperless_app
# ---------------------------------------------------------------------------


async def test_production_startup_rejects_privileged_db_role_and_accepts_app_role(
    app_session_maker: async_sessionmaker[AsyncSession],
) -> None:
    prod_settings = Settings(
        _env_file=None,
        ENV="production",
        AUTH_PROVIDER="supabase",
        LLM_PROVIDER="openrouter",
        OPENROUTER_API_KEY="sk-or-test-key",
        SECRET_KEY="s" * 40,
    )

    # paperless_app role (non-superuser, no BYPASSRLS) passes startup check
    await verify_production_startup(prod_settings, app_session_maker)

    # Migration / superuser role (TEST_MIGRATION_DATABASE_URL) must fail startup check
    priv_engine = create_async_engine(settings.TEST_MIGRATION_DATABASE_URL, poolclass=pool.NullPool)
    priv_session_maker = async_sessionmaker(
        bind=priv_engine,
        class_=AsyncSession,
        expire_on_commit=False,
    )
    try:
        with pytest.raises(RuntimeError, match="Production startup aborted"):
            await verify_production_startup(prod_settings, priv_session_maker)
    finally:
        await priv_engine.dispose()
