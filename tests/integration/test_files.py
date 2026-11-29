import asyncio
import logging
from collections.abc import AsyncIterator
from pathlib import Path
from uuid import UUID

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.api.files import get_file_processor
from app.core.cookies import CSRF_COOKIE_NAME
from app.core.csrf import CSRF_HEADER_NAME
from app.db.models import Chat, Collection, File, Message, MessageCitation
from app.db.session import set_rls_user
from app.integrations.auth.fake import FakeAuthProvider
from app.repositories.chunks import ChunkRepository
from app.repositories.collections import CollectionRepository
from app.repositories.file_contents import FileContentRepository
from app.repositories.files import FileRepository
from app.services.files import (
    MAX_FILES_PER_USER,
    PROCESSING_INTERRUPTED_CODE,
    AsyncFileProcessor,
    FileProcessingJob,
)
from app.services.ingestion import MAX_FILE_SIZE_BYTES

FILES_DIR = Path(__file__).resolve().parents[1] / "fixtures" / "files"


async def _fetch_csrf_headers(client: AsyncClient) -> dict[str, str]:
    resp = await client.get("/health")
    assert resp.status_code == 200
    csrf_token = client.cookies.get(CSRF_COOKIE_NAME)
    assert csrf_token
    return {CSRF_HEADER_NAME: csrf_token}


async def _login_seeded_user(
    client: AsyncClient,
    fake_auth: FakeAuthProvider,
    email: str,
    *,
    first_name: str = "Анна",
    last_name: str = "Петрова",
) -> tuple[UUID, dict[str, str]]:
    user = fake_auth.seed_confirmed_user(
        email=email,
        password="password123",
        first_name=first_name,
        last_name=last_name,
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


@pytest.mark.parametrize(
    ("fixture_name", "expected_format", "expected_locator_kind"),
    [
        ("sample_3pages_with_image.pdf", "pdf", "pdf"),
        ("sample_doc.docx", "docx", "section"),
        ("sample_workbook.xlsx", "xlsx", "sheet"),
        ("sample_cp1251.csv", "csv", "rows"),
        ("sample_utf8.txt", "txt", "section"),
        ("sample_cp1251.txt", "txt", "section"),
    ],
)
async def test_upload_each_available_format_transitions_to_ready_with_content_and_chunks(
    test_app: FastAPI,
    fixture_name: str,
    expected_format: str,
    expected_locator_kind: str,
) -> None:
    fake_auth: FakeAuthProvider = test_app.state.auth_provider
    processor: AsyncFileProcessor = test_app.state.file_processor
    session_factory: async_sessionmaker[AsyncSession] = test_app.state.session_factory
    raw_bytes = (FILES_DIR / fixture_name).read_bytes()

    async with test_app.router.lifespan_context(test_app):
        transport = ASGITransport(app=test_app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            user_id, csrf_headers = await _login_seeded_user(client, fake_auth, "user1@example.com")

            upload_resp = await client.post(
                "/api/files",
                headers=csrf_headers,
                files={"file": (fixture_name, raw_bytes, "application/octet-stream")},
            )
            assert upload_resp.status_code == 202
            accepted = upload_resp.json()
            file_id = UUID(accepted["id"])
            assert accepted["status"] == "processing"
            assert accepted["format"] == expected_format
            assert accepted["size_bytes"] == len(raw_bytes)
            assert accepted["title"] == fixture_name

            async with asyncio.timeout(15.0):
                await processor.wait_idle()

            get_resp = await client.get(f"/api/files/{file_id}")
            assert get_resp.status_code == 200
            file_data = get_resp.json()
            assert file_data["status"] == "ready"
            assert file_data["error_message"] is None
            assert file_data["replace_status"] is None

    content_repo = FileContentRepository()
    chunk_repo = ChunkRepository()
    async with session_factory() as session, session.begin():
        await set_rls_user(session, user_id)
        content = await content_repo.get_by_file_id(session, user_id, file_id)
        assert content is not None
        assert len(content.markdown.strip()) > 0
        assert isinstance(content.outline, list)

        chunks = await chunk_repo.list_by_file_id(session, user_id, file_id)
        assert len(chunks) >= 1
        for chunk in chunks:
            assert chunk.locator["kind"] == expected_locator_kind
            assert isinstance(chunk.locator["char_start"], int)
            assert isinstance(chunk.locator["char_end"], int)


async def test_scan_produces_no_text_error_without_content_or_chunks(test_app: FastAPI) -> None:
    fake_auth: FakeAuthProvider = test_app.state.auth_provider
    processor: AsyncFileProcessor = test_app.state.file_processor
    session_factory: async_sessionmaker[AsyncSession] = test_app.state.session_factory
    scan_bytes = (FILES_DIR / "sample_scan.pdf").read_bytes()

    async with test_app.router.lifespan_context(test_app):
        transport = ASGITransport(app=test_app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            user_id, csrf_headers = await _login_seeded_user(client, fake_auth, "scan@example.com")

            resp = await client.post(
                "/api/files",
                headers=csrf_headers,
                files={"file": ("sample_scan.pdf", scan_bytes, "application/pdf")},
            )
            assert resp.status_code == 202
            file_id = UUID(resp.json()["id"])

            async with asyncio.timeout(15.0):
                await processor.wait_idle()

            status_resp = await client.get(f"/api/files/{file_id}")
            assert status_resp.status_code == 200
            payload = status_resp.json()
            assert payload["status"] == "error"
            assert payload["error_message"] == "no_text"

    content_repo = FileContentRepository()
    chunk_repo = ChunkRepository()
    async with session_factory() as session, session.begin():
        await set_rls_user(session, user_id)
        assert await content_repo.get_by_file_id(session, user_id, file_id) is None
        assert await chunk_repo.list_by_file_id(session, user_id, file_id) == []


async def test_upload_rejections_size_spoof_limit_csrf_and_auth(test_app: FastAPI) -> None:
    fake_auth: FakeAuthProvider = test_app.state.auth_provider
    session_factory: async_sessionmaker[AsyncSession] = test_app.state.session_factory
    wrong_ext_bytes = (FILES_DIR / "sample_wrong_ext.docx").read_bytes()
    valid_txt = (FILES_DIR / "sample_utf8.txt").read_bytes()

    async with test_app.router.lifespan_context(test_app):
        transport = ASGITransport(app=test_app)

        # 1. Unauthenticated upload -> 401 (with valid CSRF)
        async with AsyncClient(transport=transport, base_url="http://test") as guest:
            csrf_headers = await _fetch_csrf_headers(guest)
            unauth_resp = await guest.post(
                "/api/files",
                headers=csrf_headers,
                files={"file": ("sample_utf8.txt", valid_txt, "text/plain")},
            )
            assert unauth_resp.status_code == 401

        async with AsyncClient(transport=transport, base_url="http://test") as client:
            user_id, csrf_headers = await _login_seeded_user(
                client,
                fake_auth,
                "guards@example.com",
            )

            # 2. Missing CSRF -> 403
            no_csrf_resp = await client.post(
                "/api/files",
                files={"file": ("sample_utf8.txt", valid_txt, "text/plain")},
            )
            assert no_csrf_resp.status_code == 403

            # 3. File > 9 MB (9 MB + 1 byte) via Content-Length fast reject -> 413 without row
            oversized = b"x" * (MAX_FILE_SIZE_BYTES + 1)
            too_big_resp = await client.post(
                "/api/files",
                headers=csrf_headers,
                files={"file": ("huge.txt", oversized, "text/plain")},
            )
            assert too_big_resp.status_code == 413
            assert too_big_resp.json()["code"] == "file_too_large"

            # 4. File > 9 MB streamed without Content-Length (chunked) stops early -> 413
            boundary = "----PaperlessBoundary123"
            chunks_sent = 0

            async def _huge_multipart_stream() -> AsyncIterator[bytes]:
                nonlocal chunks_sent
                yield (
                    f"--{boundary}\r\n"
                    f'Content-Disposition: form-data; name="file"; filename="stream.txt"\r\n'
                    f"Content-Type: text/plain\r\n\r\n"
                ).encode()
                block = b"a" * (256 * 1024)
                for _ in range(56):  # 14 MB total if read completely
                    chunks_sent += 1
                    yield block
                yield f"\r\n--{boundary}--\r\n".encode()

            stream_resp = await client.post(
                "/api/files",
                headers={
                    **csrf_headers,
                    "Content-Type": f"multipart/form-data; boundary={boundary}",
                },
                content=_huge_multipart_stream(),
            )
            assert stream_resp.status_code == 413
            assert stream_resp.json()["code"] == "file_too_large"
            assert chunks_sent < 45  # Stopped early instead of reading full 14 MB stream

            # 5. Format spoofing (PDF renamed to .docx) -> 422 without creating a row
            spoof_resp = await client.post(
                "/api/files",
                headers=csrf_headers,
                files={"file": ("fake.docx", wrong_ext_bytes, "application/octet-stream")},
            )
            assert spoof_resp.status_code == 422
            assert spoof_resp.json()["code"] == "unsupported_format"

            # Verify zero rows were created by all rejected attempts
            list_resp = await client.get("/api/files")
            assert list_resp.status_code == 200
            assert list_resp.json() == {"items": [], "used": 0, "limit": MAX_FILES_PER_USER}

            # 6. 101st file -> 409 without creating a row
            collection_repo = CollectionRepository()
            async with session_factory() as session, session.begin():
                await set_rls_user(session, user_id)
                default_col = await collection_repo.get_default(session, user_id)
                assert default_col is not None
                session.add_all(
                    [
                        File(
                            user_id=user_id,
                            collection_id=default_col.id,
                            title=f"file-{idx}.txt",
                            format="txt",
                            size_bytes=100,
                            status="ready",
                        )
                        for idx in range(MAX_FILES_PER_USER)
                    ]
                )

            limit_resp = await client.post(
                "/api/files",
                headers=csrf_headers,
                files={"file": ("file-101.txt", valid_txt, "text/plain")},
            )
            assert limit_resp.status_code == 409
            assert limit_resp.json()["code"] == "file_limit_exceeded"

            list_after = await client.get("/api/files")
            assert list_after.status_code == 200
            assert list_after.json()["used"] == MAX_FILES_PER_USER
            assert list_after.json()["limit"] == MAX_FILES_PER_USER


async def test_user_isolation_for_get_delete_replace_and_collection_upload(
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
            _, csrf_a = await _login_seeded_user(client_a, fake_auth, "owner@example.com")
            _, csrf_b = await _login_seeded_user(client_b, fake_auth, "other@example.com")

            upload_a = await client_a.post(
                "/api/files",
                headers=csrf_a,
                files={"file": ("secret.txt", valid_txt, "text/plain")},
            )
            assert upload_a.status_code == 202
            file_id_a = upload_a.json()["id"]
            col_id_a = upload_a.json()["collection_id"]

            async with asyncio.timeout(15.0):
                await processor.wait_idle()

            # User B cannot list, view, delete, or replace User A's file (404, not 403)
            list_b = await client_b.get("/api/files")
            assert list_b.status_code == 200
            assert list_b.json() == {"items": [], "used": 0, "limit": MAX_FILES_PER_USER}

            assert (await client_b.get(f"/api/files/{file_id_a}")).status_code == 404
            assert (
                await client_b.delete(f"/api/files/{file_id_a}", headers=csrf_b)
            ).status_code == 404
            assert (
                await client_b.post(
                    f"/api/files/{file_id_a}/replace",
                    headers=csrf_b,
                    files={"file": ("hack.txt", valid_txt, "text/plain")},
                )
            ).status_code == 404

            # User B cannot upload into User A's collection -> 404
            wrong_col_resp = await client_b.post(
                "/api/files",
                headers=csrf_b,
                data={"collection_id": col_id_a},
                files={"file": ("intruder.txt", valid_txt, "text/plain")},
            )
            assert wrong_col_resp.status_code == 404
            assert wrong_col_resp.json()["code"] == "collection_not_found"


async def test_delete_cascades_content_chunks_and_nulls_citation_chunk_id(
    test_app: FastAPI,
) -> None:
    fake_auth: FakeAuthProvider = test_app.state.auth_provider
    processor: AsyncFileProcessor = test_app.state.file_processor
    session_factory: async_sessionmaker[AsyncSession] = test_app.state.session_factory
    valid_txt = (FILES_DIR / "sample_utf8.txt").read_bytes()

    async with test_app.router.lifespan_context(test_app):
        transport = ASGITransport(app=test_app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            user_id, csrf_headers = await _login_seeded_user(
                client,
                fake_auth,
                "delete@example.com",
            )

            upload_resp = await client.post(
                "/api/files",
                headers=csrf_headers,
                files={"file": ("memo.txt", valid_txt, "text/plain")},
            )
            assert upload_resp.status_code == 202
            file_id = UUID(upload_resp.json()["id"])

            async with asyncio.timeout(15.0):
                await processor.wait_idle()

            # Create a chat message citation pointing to the file's first chunk
            chunk_repo = ChunkRepository()
            async with session_factory() as session, session.begin():
                await set_rls_user(session, user_id)
                chunks = await chunk_repo.list_by_file_id(session, user_id, file_id)
                assert len(chunks) >= 1
                chat = Chat(user_id=user_id, title="Чат по памятке")
                session.add(chat)
                await session.flush()
                msg = Message(
                    chat_id=chat.id,
                    user_id=user_id,
                    role="assistant",
                    content="Ответ со ссылкой.",
                )
                session.add(msg)
                await session.flush()
                citation = MessageCitation(
                    message_id=msg.id,
                    user_id=user_id,
                    chunk_id=chunks[0].id,
                    label="memo.txt",
                    position=1,
                )
                session.add(citation)
                await session.flush()
                citation_id = citation.id

            del_resp = await client.delete(f"/api/files/{file_id}", headers=csrf_headers)
            assert del_resp.status_code == 204
            assert (await client.get(f"/api/files/{file_id}")).status_code == 404

    content_repo = FileContentRepository()
    async with session_factory() as session, session.begin():
        await set_rls_user(session, user_id)
        assert await content_repo.get_by_file_id(session, user_id, file_id) is None
        assert await chunk_repo.list_by_file_id(session, user_id, file_id) == []
        remaining_citation = (
            await session.execute(select(MessageCitation).where(MessageCitation.id == citation_id))
        ).scalar_one()
        assert remaining_citation.chunk_id is None


async def test_delete_while_processing_discards_result_without_error_logs(
    test_app: FastAPI,
    caplog: pytest.LogCaptureFixture,
) -> None:
    fake_auth: FakeAuthProvider = test_app.state.auth_provider
    session_factory: async_sessionmaker[AsyncSession] = test_app.state.session_factory
    valid_txt = (FILES_DIR / "sample_utf8.txt").read_bytes()

    job_started = asyncio.Event()
    release_job = asyncio.Event()

    async def _before_parse(_job: FileProcessingJob) -> None:
        job_started.set()
        await release_job.wait()

    gated_processor = AsyncFileProcessor(session_factory, before_parse_hook=_before_parse)
    test_app.dependency_overrides[get_file_processor] = lambda: gated_processor
    await gated_processor.start()

    try:
        files_logger = logging.getLogger("app.services.files")
        files_logger.disabled = False

        transport = ASGITransport(app=test_app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            user_id, csrf_headers = await _login_seeded_user(
                client,
                fake_auth,
                "middelete@example.com",
            )

            with caplog.at_level(logging.ERROR, logger="app.services.files"):
                upload_resp = await client.post(
                    "/api/files",
                    headers=csrf_headers,
                    files={"file": ("ephemeral.txt", valid_txt, "text/plain")},
                )
                assert upload_resp.status_code == 202
                file_id = UUID(upload_resp.json()["id"])

                async with asyncio.timeout(5.0):
                    await job_started.wait()

                del_resp = await client.delete(f"/api/files/{file_id}", headers=csrf_headers)
                assert del_resp.status_code == 204

                release_job.set()
                async with asyncio.timeout(15.0):
                    await gated_processor.wait_idle()

            assert caplog.records == []

        content_repo = FileContentRepository()
        chunk_repo = ChunkRepository()
        async with session_factory() as session, session.begin():
            await set_rls_user(session, user_id)
            assert await content_repo.get_by_file_id(session, user_id, file_id) is None
            assert await chunk_repo.list_by_file_id(session, user_id, file_id) == []
    finally:
        await gated_processor.stop()


async def test_replace_file_preserves_old_chunks_while_processing_updates_on_success_and_keeps_old_on_error(  # noqa: E501
    test_app: FastAPI,
) -> None:
    fake_auth: FakeAuthProvider = test_app.state.auth_provider
    session_factory: async_sessionmaker[AsyncSession] = test_app.state.session_factory
    txt_bytes = (FILES_DIR / "sample_utf8.txt").read_bytes()
    docx_bytes = (FILES_DIR / "sample_doc.docx").read_bytes()
    scan_bytes = (FILES_DIR / "sample_scan.pdf").read_bytes()

    pause_replace = False
    replace_started = asyncio.Event()
    release_replace = asyncio.Event()

    async def _before_parse(job: FileProcessingJob) -> None:
        if pause_replace and job.mode == "replace":
            replace_started.set()
            await release_replace.wait()

    gated_processor = AsyncFileProcessor(session_factory, before_parse_hook=_before_parse)
    test_app.dependency_overrides[get_file_processor] = lambda: gated_processor
    await gated_processor.start()

    try:
        transport = ASGITransport(app=test_app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            user_id, csrf_headers = await _login_seeded_user(
                client,
                fake_auth,
                "replace@example.com",
            )

            # 1. Initial upload (TXT)
            up_resp = await client.post(
                "/api/files",
                headers=csrf_headers,
                files={"file": ("v1.txt", txt_bytes, "text/plain")},
            )
            assert up_resp.status_code == 202
            file_id = UUID(up_resp.json()["id"])
            async with asyncio.timeout(15.0):
                await gated_processor.wait_idle()

            content_repo = FileContentRepository()
            chunk_repo = ChunkRepository()
            async with session_factory() as session, session.begin():
                await set_rls_user(session, user_id)
                old_content = await content_repo.get_by_file_id(session, user_id, file_id)
                old_chunks = await chunk_repo.list_by_file_id(session, user_id, file_id)
                assert old_content is not None
                assert "Внутренняя памятка" in old_content.markdown
                old_chunk_ids = {c.id for c in old_chunks}
                assert len(old_chunk_ids) >= 1

            # 2. Replace with DOCX while paused mid-processing
            pause_replace = True
            rep_resp = await client.post(
                f"/api/files/{file_id}/replace",
                headers=csrf_headers,
                files={"file": ("v2.docx", docx_bytes, "application/octet-stream")},
            )
            assert rep_resp.status_code == 202
            assert rep_resp.json()["status"] == "ready"
            assert rep_resp.json()["replace_status"] == "processing"

            async with asyncio.timeout(5.0):
                await replace_started.wait()

            # Old chunks and content remain untouched while replacement is processing
            async with session_factory() as session, session.begin():
                await set_rls_user(session, user_id)
                mid_content = await content_repo.get_by_file_id(session, user_id, file_id)
                mid_chunks = await chunk_repo.list_by_file_id(session, user_id, file_id)
                assert mid_content is not None
                assert "Внутренняя памятка" in mid_content.markdown
                assert {c.id for c in mid_chunks} == old_chunk_ids

            # Concurrent replace while one is already in progress -> 409
            dup_resp = await client.post(
                f"/api/files/{file_id}/replace",
                headers=csrf_headers,
                files={"file": ("v3.txt", txt_bytes, "text/plain")},
            )
            assert dup_resp.status_code == 409
            assert dup_resp.json()["code"] == "replace_in_progress"

            # Release replacement and await completion
            release_replace.set()
            async with asyncio.timeout(15.0):
                await gated_processor.wait_idle()

            after_ok = (await client.get(f"/api/files/{file_id}")).json()
            assert after_ok["status"] == "ready"
            assert after_ok["title"] == "v2.docx"
            assert after_ok["format"] == "docx"
            assert after_ok["size_bytes"] == len(docx_bytes)
            assert after_ok["replace_status"] is None
            assert after_ok["replace_error_message"] is None

            async with session_factory() as session, session.begin():
                await set_rls_user(session, user_id)
                new_content = await content_repo.get_by_file_id(session, user_id, file_id)
                new_chunks = await chunk_repo.list_by_file_id(session, user_id, file_id)
                assert new_content is not None
                assert "Регламент работы с документами" in new_content.markdown
                new_chunk_ids = {c.id for c in new_chunks}
                assert len(new_chunk_ids) >= 1
                assert new_chunk_ids.isdisjoint(old_chunk_ids)

            # 3. Replace with scan PDF (fails with no_text) -> old DOCX version stays intact
            pause_replace = False
            fail_rep = await client.post(
                f"/api/files/{file_id}/replace",
                headers=csrf_headers,
                files={"file": ("broken_scan.pdf", scan_bytes, "application/pdf")},
            )
            assert fail_rep.status_code == 202
            async with asyncio.timeout(15.0):
                await gated_processor.wait_idle()

            after_err = (await client.get(f"/api/files/{file_id}")).json()
            assert after_err["status"] == "ready"
            assert after_err["title"] == "v2.docx"
            assert after_err["format"] == "docx"
            assert after_err["replace_status"] == "error"
            assert after_err["replace_error_message"] == "no_text"

            async with session_factory() as session, session.begin():
                await set_rls_user(session, user_id)
                kept_content = await content_repo.get_by_file_id(session, user_id, file_id)
                kept_chunks = await chunk_repo.list_by_file_id(session, user_id, file_id)
                assert kept_content is not None
                assert "Регламент работы с документами" in kept_content.markdown
                assert {c.id for c in kept_chunks} == new_chunk_ids
    finally:
        await gated_processor.stop()


async def test_startup_recovery_marks_interrupted_processing_files_as_error(
    test_app: FastAPI,
) -> None:
    fake_auth: FakeAuthProvider = test_app.state.auth_provider
    session_factory: async_sessionmaker[AsyncSession] = test_app.state.session_factory

    transport = ASGITransport(app=test_app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        user_id, _ = await _login_seeded_user(client, fake_auth, "restart@example.com")

        # Seed files left in processing before a simulated server restart
        col_repo = CollectionRepository()
        file_repo = FileRepository()
        async with session_factory() as session, session.begin():
            await set_rls_user(session, user_id)
            default_col = await col_repo.get_default(session, user_id)
            assert default_col is not None

            stuck_upload = await file_repo.create(
                session,
                user_id,
                collection_id=default_col.id,
                title="stuck_upload.pdf",
                fmt="pdf",
                size_bytes=512,
                status="processing",
            )
            stuck_replace = await file_repo.create(
                session,
                user_id,
                collection_id=default_col.id,
                title="stuck_replace.txt",
                fmt="txt",
                size_bytes=256,
                status="ready",
            )
            await file_repo.mark_replace_processing(session, user_id, stuck_replace.id)
            upload_id = stuck_upload.id
            replace_id = stuck_replace.id

        # Simulate server restart via lifespan startup
        async with test_app.router.lifespan_context(test_app):
            r1 = await client.get(f"/api/files/{upload_id}")
            assert r1.status_code == 200
            assert r1.json()["status"] == "error"
            assert r1.json()["error_message"] == PROCESSING_INTERRUPTED_CODE

            r2 = await client.get(f"/api/files/{replace_id}")
            assert r2.status_code == 200
            assert r2.json()["status"] == "ready"
            assert r2.json()["replace_status"] == "error"
            assert r2.json()["replace_error_message"] == PROCESSING_INTERRUPTED_CODE


async def test_list_files_returns_used_limit_and_filters_by_collection_id(
    test_app: FastAPI,
) -> None:
    fake_auth: FakeAuthProvider = test_app.state.auth_provider
    processor: AsyncFileProcessor = test_app.state.file_processor
    session_factory: async_sessionmaker[AsyncSession] = test_app.state.session_factory
    valid_txt = (FILES_DIR / "sample_utf8.txt").read_bytes()

    async with test_app.router.lifespan_context(test_app):
        transport = ASGITransport(app=test_app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            user_id, csrf_headers = await _login_seeded_user(
                client,
                fake_auth,
                "listfilter@example.com",
            )

            async with session_factory() as session, session.begin():
                await set_rls_user(session, user_id)
                contracts_col = Collection(
                    user_id=user_id,
                    name="Договоры",
                    is_default=False,
                )
                session.add(contracts_col)
                await session.flush()
                contracts_col_id = contracts_col.id

            # Upload 1 file to default collection and 1 file to "Договоры"
            r_default = await client.post(
                "/api/files",
                headers=csrf_headers,
                files={"file": ("personal.txt", valid_txt, "text/plain")},
            )
            assert r_default.status_code == 202

            r_contracts = await client.post(
                "/api/files",
                headers=csrf_headers,
                data={"collection_id": str(contracts_col_id)},
                files={"file": ("contract.txt", valid_txt, "text/plain")},
            )
            assert r_contracts.status_code == 202

            async with asyncio.timeout(15.0):
                await processor.wait_idle()

            all_resp = await client.get("/api/files")
            assert all_resp.status_code == 200
            all_payload = all_resp.json()
            assert all_payload["used"] == 2
            assert all_payload["limit"] == MAX_FILES_PER_USER
            assert {item["title"] for item in all_payload["items"]} == {
                "personal.txt",
                "contract.txt",
            }

            filtered_resp = await client.get(
                "/api/files",
                params={"collection_id": str(contracts_col_id)},
            )
            assert filtered_resp.status_code == 200
            filtered_payload = filtered_resp.json()
            assert filtered_payload["used"] == 2
            assert filtered_payload["limit"] == MAX_FILES_PER_USER
            assert [item["title"] for item in filtered_payload["items"]] == ["contract.txt"]


async def test_multipart_upload_and_replace_without_csrf_return_403_and_leave_db_untouched(
    test_app: FastAPI,
) -> None:
    fake_auth: FakeAuthProvider = test_app.state.auth_provider
    processor: AsyncFileProcessor = test_app.state.file_processor
    valid_txt = (FILES_DIR / "sample_utf8.txt").read_bytes()
    valid_docx = (FILES_DIR / "sample_doc.docx").read_bytes()

    async with test_app.router.lifespan_context(test_app):
        transport = ASGITransport(app=test_app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            _, csrf_headers = await _login_seeded_user(
                client,
                fake_auth,
                "csrfcheck@example.com",
            )

            # 1. POST /api/files multipart without X-CSRF-Token header and without csrf_token field
            upload_no_csrf = await client.post(
                "/api/files",
                files={"file": ("blocked.txt", valid_txt, "text/plain")},
            )
            assert upload_no_csrf.status_code == 403
            assert upload_no_csrf.json()["code"] == "csrf_invalid"

            list_after_blocked_upload = await client.get("/api/files")
            assert list_after_blocked_upload.status_code == 200
            assert list_after_blocked_upload.json()["items"] == []
            assert list_after_blocked_upload.json()["used"] == 0

            # 2. Upload a file with CSRF, then try POST /api/files/{id}/replace without CSRF
            ok_upload = await client.post(
                "/api/files",
                headers=csrf_headers,
                files={"file": ("original.txt", valid_txt, "text/plain")},
            )
            assert ok_upload.status_code == 202
            file_id = ok_upload.json()["id"]
            async with asyncio.timeout(15.0):
                await processor.wait_idle()

            replace_no_csrf = await client.post(
                f"/api/files/{file_id}/replace",
                files={"file": ("blocked_v2.docx", valid_docx, "application/octet-stream")},
            )
            assert replace_no_csrf.status_code == 403
            assert replace_no_csrf.json()["code"] == "csrf_invalid"

            file_after = (await client.get(f"/api/files/{file_id}")).json()
            assert file_after["title"] == "original.txt"
            assert file_after["format"] == "txt"
            assert file_after["status"] == "ready"
            assert file_after["replace_status"] is None
            assert (await client.get("/api/files")).json()["used"] == 1


async def test_upload_exact_9mb_file_is_accepted_and_9mb_plus_1_byte_is_rejected(
    test_app: FastAPI,
) -> None:
    fake_auth: FakeAuthProvider = test_app.state.auth_provider
    processor: AsyncFileProcessor = test_app.state.file_processor
    base_pdf = (FILES_DIR / "sample_3pages_with_image.pdf").read_bytes()
    assert len(base_pdf) < MAX_FILE_SIZE_BYTES

    # Pad PDF with a valid trailing PDF comment to exact 9 MB (9 437 184 bytes)
    pad_len = MAX_FILE_SIZE_BYTES - len(base_pdf)
    exact_9mb_pdf = base_pdf + b"%" + (b"0" * (pad_len - 1))
    assert len(exact_9mb_pdf) == 9_437_184

    over_9mb_pdf = exact_9mb_pdf + b"0"
    assert len(over_9mb_pdf) == 9_437_185

    async with test_app.router.lifespan_context(test_app):
        transport = ASGITransport(app=test_app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            _, csrf_headers = await _login_seeded_user(client, fake_auth, "exact9mb@example.com")

            # 9 MB + 1 byte -> 413
            rej = await client.post(
                "/api/files",
                headers=csrf_headers,
                files={"file": ("over9mb.pdf", over_9mb_pdf, "application/pdf")},
            )
            assert rej.status_code == 413
            assert rej.json()["code"] == "file_too_large"

            # Exact 9 MB -> 202 accepted, stored with size_bytes=9_437_184, parses to ready
            ok = await client.post(
                "/api/files",
                headers=csrf_headers,
                files={"file": ("exact9mb.pdf", exact_9mb_pdf, "application/pdf")},
            )
            assert ok.status_code == 202
            file_id = ok.json()["id"]
            assert ok.json()["size_bytes"] == 9_437_184

            async with asyncio.timeout(15.0):
                await processor.wait_idle()

            after = (await client.get(f"/api/files/{file_id}")).json()
            assert after["status"] == "ready"
            assert after["size_bytes"] == 9_437_184
