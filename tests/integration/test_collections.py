import asyncio
from pathlib import Path
from uuid import UUID, uuid4

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from app.core.cookies import CSRF_COOKIE_NAME
from app.core.csrf import CSRF_HEADER_NAME
from app.integrations.auth.fake import FakeAuthProvider
from app.services.collections import MAX_COLLECTIONS_PER_USER
from app.services.files import AsyncFileProcessor

FILES_DIR = Path(__file__).resolve().parents[1] / "fixtures" / "files"


async def _fetch_csrf_headers(client: AsyncClient) -> dict[str, str]:
    resp = await client.get("/health")
    assert resp.status_code == 200
    csrf_token = client.cookies.get(CSRF_COOKIE_NAME)
    assert csrf_token
    return {CSRF_HEADER_NAME: csrf_token}


async def _login_user(
    client: AsyncClient,
    fake_auth: FakeAuthProvider,
    email: str,
) -> tuple[UUID, dict[str, str]]:
    user = fake_auth.seed_confirmed_user(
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
    return user.user_id, csrf_headers


async def test_collections_crud_validation_uniqueness_limit_and_default_protection(
    test_app: FastAPI,
) -> None:
    fake_auth: FakeAuthProvider = test_app.state.auth_provider

    async with test_app.router.lifespan_context(test_app):
        transport = ASGITransport(app=test_app)

        # Unauthenticated GET returns 401
        async with AsyncClient(transport=transport, base_url="http://test") as guest:
            assert (await guest.get("/api/collections")).status_code == 401

        async with AsyncClient(transport=transport, base_url="http://test") as client:
            _, csrf_headers = await _login_user(client, fake_auth, "col_crud@example.com")

            # Initial list has only default collection "Личное" with 0 files
            list_resp = await client.get("/api/collections")
            assert list_resp.status_code == 200
            list_data = list_resp.json()
            assert list_data["total"] == 1
            assert list_data["limit"] == MAX_COLLECTIONS_PER_USER
            assert len(list_data["items"]) == 1
            default_col = list_data["items"][0]
            assert default_col["is_default"] is True
            assert default_col["name"] == "Личное"
            assert default_col["file_count"] == 0
            default_id = default_col["id"]

            # CSRF required on POST/PATCH/DELETE
            assert (
                await client.post("/api/collections", json={"name": "Без CSRF"})
            ).status_code == 403
            assert (
                await client.patch(f"/api/collections/{default_id}", json={"name": "Новое"})
            ).status_code == 403
            assert (await client.delete(f"/api/collections/{default_id}")).status_code == 403

            # Validation: empty, whitespace-only, > 40 chars -> 422 localized
            for bad_name in ("", "   ", "a" * 41):
                bad_resp = await client.post(
                    "/api/collections",
                    headers=csrf_headers,
                    json={"name": bad_name},
                )
                assert bad_resp.status_code == 422
                assert bad_resp.json()["code"] == "collection_name_invalid"
                assert "40" in bad_resp.json()["detail"]

            # Create valid collection (trimmed & collapsed whitespace)
            create_resp = await client.post(
                "/api/collections",
                headers=csrf_headers,
                json={"name": "  Договоры  "},
            )
            assert create_resp.status_code == 201
            created = create_resp.json()
            assert created["name"] == "Договоры"
            assert created["is_default"] is False
            assert created["file_count"] == 0
            col_id = created["id"]

            # Uniqueness (exact and case-insensitive) -> 409 localized
            for dup_name in ("Договоры", "договоры", "ДОГОВОРЫ"):
                dup_resp = await client.post(
                    "/api/collections",
                    headers=csrf_headers,
                    json={"name": dup_name},
                )
                assert dup_resp.status_code == 409
                assert dup_resp.json()["code"] == "collection_already_exists"

            # Default "Личное" cannot be renamed or deleted (400 localized)
            rename_default = await client.patch(
                f"/api/collections/{default_id}",
                headers=csrf_headers,
                json={"name": "Другое"},
            )
            assert rename_default.status_code == 400
            assert rename_default.json()["code"] == "default_collection_protected"

            delete_default = await client.delete(
                f"/api/collections/{default_id}",
                headers=csrf_headers,
            )
            assert delete_default.status_code == 400
            assert delete_default.json()["code"] == "default_collection_protected"

            # Rename custom collection
            rename_resp = await client.patch(
                f"/api/collections/{col_id}",
                headers=csrf_headers,
                json={"name": "Контракты"},
            )
            assert rename_resp.status_code == 200
            assert rename_resp.json()["name"] == "Контракты"

            # Rename to existing name ("Личное") -> 409
            rename_dup = await client.patch(
                f"/api/collections/{col_id}",
                headers=csrf_headers,
                json={"name": "личное"},
            )
            assert rename_dup.status_code == 409
            assert rename_dup.json()["code"] == "collection_already_exists"

            # Limit of 20 collections total (currently 2: default + "Контракты")
            for idx in range(MAX_COLLECTIONS_PER_USER - 2):
                r = await client.post(
                    "/api/collections",
                    headers=csrf_headers,
                    json={"name": f"Коллекция {idx + 1}"},
                )
                assert r.status_code == 201

            # 21st collection -> 409
            over_limit = await client.post(
                "/api/collections",
                headers=csrf_headers,
                json={"name": "Лишняя"},
            )
            assert over_limit.status_code == 409
            assert over_limit.json()["code"] == "collection_limit_exceeded"
            assert "20" in over_limit.json()["detail"]

            # Localized EN error message check
            client.cookies.set("lang", "en")
            over_limit_en = await client.post(
                "/api/collections",
                headers=csrf_headers,
                json={"name": "Extra"},
            )
            assert over_limit_en.status_code == 409
            assert "20 collections" in over_limit_en.json()["detail"]


async def test_delete_collection_moves_files_to_default_and_move_file_endpoint(
    test_app: FastAPI,
) -> None:
    fake_auth: FakeAuthProvider = test_app.state.auth_provider
    processor: AsyncFileProcessor = test_app.state.file_processor
    valid_txt = (FILES_DIR / "sample_utf8.txt").read_bytes()

    async with test_app.router.lifespan_context(test_app):
        transport = ASGITransport(app=test_app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            _, csrf_headers = await _login_user(client, fake_auth, "col_move@example.com")

            cols_initial = (await client.get("/api/collections")).json()["items"]
            default_id = cols_initial[0]["id"]

            # Create two custom collections
            c1 = (
                await client.post(
                    "/api/collections",
                    headers=csrf_headers,
                    json={"name": "Договоры"},
                )
            ).json()
            c2 = (
                await client.post(
                    "/api/collections",
                    headers=csrf_headers,
                    json={"name": "Сотрудники"},
                )
            ).json()

            # Upload 2 files into "Договоры"
            f1 = (
                await client.post(
                    "/api/files",
                    headers=csrf_headers,
                    data={"collection_id": c1["id"]},
                    files={"file": ("contract1.txt", valid_txt, "text/plain")},
                )
            ).json()
            f2 = (
                await client.post(
                    "/api/files",
                    headers=csrf_headers,
                    data={"collection_id": c1["id"]},
                    files={"file": ("contract2.txt", valid_txt, "text/plain")},
                )
            ).json()

            async with asyncio.timeout(15.0):
                await processor.wait_idle()

            # Check counts: default=0, c1=2, c2=0
            counts = {
                item["id"]: item["file_count"]
                for item in (await client.get("/api/collections")).json()["items"]
            }
            assert counts[default_id] == 0
            assert counts[c1["id"]] == 2
            assert counts[c2["id"]] == 0

            # PATCH /api/files/{id} requires CSRF
            assert (
                await client.patch(
                    f"/api/files/{f1['id']}",
                    json={"collection_id": c2["id"]},
                )
            ).status_code == 403

            # Move f1 from "Договоры" to "Сотрудники"
            move_resp = await client.patch(
                f"/api/files/{f1['id']}",
                headers=csrf_headers,
                json={"collection_id": c2["id"]},
            )
            assert move_resp.status_code == 200
            assert move_resp.json()["collection_id"] == c2["id"]

            counts_after_move = {
                item["id"]: item["file_count"]
                for item in (await client.get("/api/collections")).json()["items"]
            }
            assert counts_after_move[c1["id"]] == 1
            assert counts_after_move[c2["id"]] == 1

            # Delete "Договоры": remaining file f2 moves to "Личное", collection disappears
            del_resp = await client.delete(
                f"/api/collections/{c1['id']}",
                headers=csrf_headers,
            )
            assert del_resp.status_code == 204

            f2_after = (await client.get(f"/api/files/{f2['id']}")).json()
            assert f2_after["collection_id"] == default_id

            cols_after = (await client.get("/api/collections")).json()["items"]
            by_id = {item["id"]: item for item in cols_after}
            assert c1["id"] not in by_id
            assert by_id[default_id]["file_count"] == 1
            assert by_id[c2["id"]]["file_count"] == 1


async def test_collections_and_file_move_user_isolation_returns_404(
    test_app: FastAPI,
) -> None:
    fake_auth: FakeAuthProvider = test_app.state.auth_provider
    processor: AsyncFileProcessor = test_app.state.file_processor
    valid_txt = (FILES_DIR / "sample_utf8.txt").read_bytes()

    async with test_app.router.lifespan_context(test_app):
        transport = ASGITransport(app=test_app)
        async with (
            AsyncClient(transport=transport, base_url="http://test") as client_a,
            AsyncClient(transport=transport, base_url="http://test") as client_b,
        ):
            _, csrf_a = await _login_user(client_a, fake_auth, "iso_a@example.com")
            _, csrf_b = await _login_user(client_b, fake_auth, "iso_b@example.com")

            col_a = (
                await client_a.post(
                    "/api/collections",
                    headers=csrf_a,
                    json={"name": "Приватное А"},
                )
            ).json()
            file_a = (
                await client_a.post(
                    "/api/files",
                    headers=csrf_a,
                    data={"collection_id": col_a["id"]},
                    files={"file": ("secret_a.txt", valid_txt, "text/plain")},
                )
            ).json()
            file_b = (
                await client_b.post(
                    "/api/files",
                    headers=csrf_b,
                    files={"file": ("own_b.txt", valid_txt, "text/plain")},
                )
            ).json()

            async with asyncio.timeout(15.0):
                await processor.wait_idle()

            # User B does not see User A's collection
            cols_b = (await client_b.get("/api/collections")).json()["items"]
            assert all(item["id"] != col_a["id"] for item in cols_b)

            # User B cannot rename or delete User A's collection -> 404
            assert (
                await client_b.patch(
                    f"/api/collections/{col_a['id']}",
                    headers=csrf_b,
                    json={"name": "Взлом"},
                )
            ).status_code == 404
            assert (
                await client_b.delete(
                    f"/api/collections/{col_a['id']}",
                    headers=csrf_b,
                )
            ).status_code == 404

            # User B cannot move User A's file -> 404
            col_b_default = cols_b[0]["id"]
            assert (
                await client_b.patch(
                    f"/api/files/{file_a['id']}",
                    headers=csrf_b,
                    json={"collection_id": col_b_default},
                )
            ).status_code == 404

            # User B cannot move own file into User A's collection -> 404
            assert (
                await client_b.patch(
                    f"/api/files/{file_b['id']}",
                    headers=csrf_b,
                    json={"collection_id": col_a["id"]},
                )
            ).status_code == 404

            # Non-existent UUIDs -> 404
            missing_id = str(uuid4())
            assert (
                await client_b.patch(
                    f"/api/collections/{missing_id}",
                    headers=csrf_b,
                    json={"name": "Нет"},
                )
            ).status_code == 404
            assert (
                await client_b.delete(
                    f"/api/collections/{missing_id}",
                    headers=csrf_b,
                )
            ).status_code == 404
            assert (
                await client_b.patch(
                    f"/api/files/{missing_id}",
                    headers=csrf_b,
                    json={"collection_id": col_b_default},
                )
            ).status_code == 404
