import asyncio
from pathlib import Path
from uuid import UUID, uuid4

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.cookies import CSRF_COOKIE_NAME
from app.core.csrf import CSRF_HEADER_NAME
from app.db.models.file import File
from app.db.session import set_rls_user
from app.integrations.auth.fake import FakeAuthProvider
from app.repositories.chunks import ChunkRepository
from app.repositories.collections import CollectionRepository
from app.repositories.file_contents import FileContentRepository
from app.repositories.files import FileRepository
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


async def test_viewer_access_isolation_redirects_highlights_and_last_opened(
    test_app: FastAPI,
) -> None:
    fake_auth: FakeAuthProvider = test_app.state.auth_provider
    processor: AsyncFileProcessor = test_app.state.file_processor
    session_factory: async_sessionmaker[AsyncSession] = test_app.state.session_factory
    pdf_bytes = (FILES_DIR / "sample_3pages_with_image.pdf").read_bytes()
    docx_bytes = (FILES_DIR / "sample_doc.docx").read_bytes()
    scan_bytes = (FILES_DIR / "sample_scan.pdf").read_bytes()

    async with test_app.router.lifespan_context(test_app):
        transport = ASGITransport(app=test_app)
        async with (
            AsyncClient(transport=transport, base_url="http://test") as client_a,
            AsyncClient(transport=transport, base_url="http://test") as client_b,
        ):
            user_a, csrf_a = await _login_user(client_a, fake_auth, "viewer_a@example.com")
            user_b, csrf_b = await _login_user(client_b, fake_auth, "viewer_b@example.com")

            # Upload PDF + DOCX + scan PDF for user A; DOCX for user B
            up_pdf = await client_a.post(
                "/api/files",
                headers=csrf_a,
                files={"file": ("contract.pdf", pdf_bytes, "application/pdf")},
            )
            assert up_pdf.status_code == 202
            pdf_id = UUID(up_pdf.json()["id"])

            up_docx = await client_a.post(
                "/api/files",
                headers=csrf_a,
                files={"file": ("memo.docx", docx_bytes, "application/octet-stream")},
            )
            assert up_docx.status_code == 202
            docx_id = UUID(up_docx.json()["id"])

            up_scan = await client_a.post(
                "/api/files",
                headers=csrf_a,
                files={"file": ("scan.pdf", scan_bytes, "application/pdf")},
            )
            assert up_scan.status_code == 202
            scan_id = UUID(up_scan.json()["id"])

            up_b = await client_b.post(
                "/api/files",
                headers=csrf_b,
                files={"file": ("other.docx", docx_bytes, "application/octet-stream")},
            )
            assert up_b.status_code == 202
            file_b_id = UUID(up_b.json()["id"])

            async with asyncio.timeout(15.0):
                await processor.wait_idle()

            # Seed a processing file row for user A
            col_repo = CollectionRepository()
            file_repo = FileRepository()
            chunk_repo = ChunkRepository()
            async with session_factory() as session, session.begin():
                await set_rls_user(session, user_a)
                default_col = await col_repo.get_default(session, user_a)
                assert default_col is not None
                proc_row = await file_repo.create(
                    session,
                    user_a,
                    collection_id=default_col.id,
                    title="still_processing.txt",
                    fmt="txt",
                    size_bytes=200,
                    status="processing",
                )
                proc_id = proc_row.id
                pdf_chunks = await chunk_repo.list_by_file_id(session, user_a, pdf_id)
                docx_chunks = await chunk_repo.list_by_file_id(session, user_a, docx_id)
                assert len(pdf_chunks) >= 1
                assert len(docx_chunks) >= 1
                pdf_chunk_id = pdf_chunks[0].id
                docx_chunk_id = docx_chunks[0].id

            async with session_factory() as session, session.begin():
                await set_rls_user(session, user_b)
                b_chunks = await chunk_repo.list_by_file_id(session, user_b, file_b_id)
                assert len(b_chunks) >= 1
                b_chunk_id = b_chunks[0].id

            # 1. Own ready file returns 200 and updates last_opened_at & last_opened_from='files'
            view_resp = await client_a.get(f"/files/{pdf_id}")
            assert view_resp.status_code == 200
            assert "contract.pdf" in view_resp.text
            assert 'data-page="1"' in view_resp.text
            assert '<div class="doc-img">Изображение</div>' in view_resp.text
            assert '<mark class="hl"' not in view_resp.text

            meta_after_files = (await client_a.get(f"/api/files/{pdf_id}")).json()
            assert meta_after_files["last_opened_at"] is not None
            assert meta_after_files["last_opened_from"] == "files"

            # 2. Opening with ?from=chat updates last_opened_from='chat'
            chat_view = await client_a.get(f"/files/{pdf_id}?from=chat&chunk={pdf_chunk_id}")
            assert chat_view.status_code == 200
            assert '<mark class="hl"' in chat_view.text
            meta_after_chat = (await client_a.get(f"/api/files/{pdf_id}")).json()
            assert meta_after_chat["last_opened_from"] == "chat"

            # 3. Foreign chunk ID & chunk from another own file are silently ignored
            foreign_chunk_view = await client_a.get(
                f"/files/{pdf_id}",
                params=[
                    ("chunk", str(b_chunk_id)),
                    ("chunk", str(docx_chunk_id)),
                    ("chunk", "not-a-uuid"),
                ],
            )
            assert foreign_chunk_view.status_code == 200
            assert '<mark class="hl"' not in foreign_chunk_view.text

            # 4. File in processing or error status redirects to /files
            proc_resp = await client_a.get(f"/files/{proc_id}", follow_redirects=False)
            assert proc_resp.status_code == 303
            assert proc_resp.headers["location"] == "/files"

            err_resp = await client_a.get(f"/files/{scan_id}", follow_redirects=False)
            assert err_resp.status_code == 303
            assert err_resp.headers["location"] == "/files"

            # 5. Another user's file, missing UUID, and invalid UUID return styled 404 page
            for bad_target in (str(pdf_id), str(uuid4()), "not-a-uuid"):
                nf = await client_b.get(f"/files/{bad_target}")
                assert nf.status_code == 404
                assert "text/html" in nf.headers["content-type"]
                assert "Файл не найден" in nf.text

            # 6. File in replace_status='processing' still opens old version with "Обновляется"
            async with session_factory() as session, session.begin():
                await set_rls_user(session, user_a)
                await file_repo.mark_replace_processing(session, user_a, docx_id)

            updating_resp = await client_a.get(f"/files/{docx_id}")
            assert updating_resp.status_code == 200
            assert "Обновляется" in updating_resp.text


async def test_long_document_parts_api_and_isolation(test_app: FastAPI) -> None:
    fake_auth: FakeAuthProvider = test_app.state.auth_provider
    session_factory: async_sessionmaker[AsyncSession] = test_app.state.session_factory

    async with test_app.router.lifespan_context(test_app):
        transport = ASGITransport(app=test_app)
        async with (
            AsyncClient(transport=transport, base_url="http://test") as client_a,
            AsyncClient(transport=transport, base_url="http://test") as client_b,
        ):
            user_a, _ = await _login_user(client_a, fake_auth, "long_a@example.com")
            await _login_user(client_b, fake_auth, "long_b@example.com")

            # Seed a >200,000 char multi-section document directly in DB
            sections: list[str] = []
            outline: list[dict[str, object]] = []
            cursor = 0
            for idx in range(1, 26):
                heading = f"# Раздел {idx}"
                body = f"Уникальный маркер раздела {idx}. " + (
                    "Текст документа для проверки. " * 380
                )
                block = f"{heading}\n\n{body}"
                if sections:
                    cursor += 2
                outline.append({"level": 1, "title": f"Раздел {idx}", "char_start": cursor})
                sections.append(block)
                cursor += len(block)

            long_md = "\n\n".join(sections)
            assert len(long_md) > 200_000

            col_repo = CollectionRepository()
            content_repo = FileContentRepository()
            async with session_factory() as session, session.begin():
                await set_rls_user(session, user_a)
                default_col = await col_repo.get_default(session, user_a)
                assert default_col is not None
                f_row = File(
                    user_id=user_a,
                    collection_id=default_col.id,
                    title="large_book.txt",
                    format="txt",
                    size_bytes=300_000,
                    status="ready",
                )
                session.add(f_row)
                await session.flush()
                file_id = f_row.id
                await content_repo.upsert(
                    session,
                    user_a,
                    file_id,
                    markdown=long_md,
                    outline=outline,
                )

            # Initial viewer page renders part 0 and leaves later parts unloaded
            page_resp = await client_a.get(f"/files/{file_id}")
            assert page_resp.status_code == 200
            assert "Уникальный маркер раздела 1." in page_resp.text
            assert 'data-part="0"' in page_resp.text
            assert 'data-loaded="false"' in page_resp.text

            # GET /api/files/{id}/content?part=1 returns part 1 HTML
            part1_resp = await client_a.get(f"/api/files/{file_id}/content", params={"part": 1})
            assert part1_resp.status_code == 200
            part1 = part1_resp.json()
            assert part1["part"] == 1
            assert part1["total_parts"] >= 2
            assert len(part1["html"]) > 100

            # Out-of-range part -> 404
            oob = await client_a.get(f"/api/files/{file_id}/content", params={"part": 999})
            assert oob.status_code == 404

            # User B cannot read User A's document parts -> 404
            forbidden = await client_b.get(f"/api/files/{file_id}/content", params={"part": 0})
            assert forbidden.status_code == 404
