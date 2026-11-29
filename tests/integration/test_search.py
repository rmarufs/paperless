import asyncio
import io
from collections import Counter
from typing import Any
from uuid import UUID, uuid4

import openpyxl
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.api.files import get_file_processor
from app.core.cookies import CSRF_COOKIE_NAME
from app.core.csrf import CSRF_HEADER_NAME
from app.db.models import Chunk, Collection, File, Profile
from app.db.session import set_rls_user
from app.integrations.auth.fake import FakeAuthProvider
from app.services.files import (
    MAX_FILES_PER_USER,
    AsyncFileProcessor,
    FileProcessingJob,
)
from app.services.search import format_hit_label, search_chunks, search_files_by_title
from tests.fixtures.make_files import build_minimal_pdf


async def _seed_user_with_collection(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    email_prefix: str = "search",
) -> tuple[UUID, UUID]:
    user_id = uuid4()
    col_id = uuid4()
    async with session_factory() as session, session.begin():
        await set_rls_user(session, user_id)
        session.add(
            Profile(
                id=user_id,
                first_name="Иван",
                last_name="Тестов",
                profession="Аналитик",
                email=f"{email_prefix}-{user_id}@example.com",
                language="ru",
                theme="system",
            )
        )
        session.add(
            Collection(
                id=col_id,
                user_id=user_id,
                name="Личное",
                is_default=True,
            )
        )
    return user_id, col_id


async def _add_file_with_chunks(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    user_id: UUID,
    collection_id: UUID,
    title: str,
    fmt: str = "txt",
    status: str = "ready",
    chunks: list[tuple[str, dict[str, Any]]] | None = None,
) -> UUID:
    file_id = uuid4()
    async with session_factory() as session, session.begin():
        await set_rls_user(session, user_id)
        session.add(
            File(
                id=file_id,
                user_id=user_id,
                collection_id=collection_id,
                title=title,
                format=fmt,
                size_bytes=512,
                status=status,
            )
        )
        await session.flush()
        for pos, (content, locator) in enumerate(chunks or []):
            session.add(
                Chunk(
                    user_id=user_id,
                    file_id=file_id,
                    position=pos,
                    content=content,
                    locator=locator,
                )
            )
    return file_id


async def _fetch_csrf_headers(client: AsyncClient) -> dict[str, str]:
    resp = await client.get("/health")
    assert resp.status_code == 200
    token = client.cookies.get(CSRF_COOKIE_NAME)
    assert token
    return {CSRF_HEADER_NAME: token}


async def _login_user(
    client: AsyncClient,
    fake_auth: FakeAuthProvider,
    email: str,
) -> tuple[UUID, dict[str, str]]:
    user = fake_auth.seed_confirmed_user(
        email=email,
        password="password123",
        first_name="Анна",
        last_name="Смирнова",
        profession="Менеджер",
    )
    csrf_headers = await _fetch_csrf_headers(client)
    resp = await client.post(
        "/auth/login",
        headers=csrf_headers,
        json={"email": email, "password": "password123"},
    )
    assert resp.status_code == 200
    return user.user_id, csrf_headers


def _build_students_xlsx() -> bytes:
    wb = openpyxl.Workbook()
    ws = wb.active
    assert ws is not None
    ws.title = "Оценки"
    ws.append(["Студент", "Математика", "Физика", "История", "Итоговая оценка"])
    ws.append(["Иванов И.", 4, 5, 4, 4])
    ws.append(["Саламов А.", 5, 5, 5, 5])
    ws.append(["Петрова М.", 5, 4, 5, 5])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


async def test_word_forms_russian_english_and_exact_codes(
    app_session_maker: async_sessionmaker[AsyncSession],
) -> None:
    user_id, col_id = await _seed_user_with_collection(app_session_maker, email_prefix="forms")
    ru_file = await _add_file_with_chunks(
        app_session_maker,
        user_id=user_id,
        collection_id=col_id,
        title="Договор_45.pdf",
        fmt="pdf",
        chunks=[
            (
                "Настоящий договор поставки №45 заключён на 2026 год по счёту INV-1043.",
                {"kind": "pdf", "page_from": 1, "page_to": 1, "char_start": 0, "char_end": 70},
            )
        ],
    )
    en_file = await _add_file_with_chunks(
        app_session_maker,
        user_id=user_id,
        collection_id=col_id,
        title="Master_Contract.docx",
        fmt="docx",
        chunks=[
            (
                "This master service contract defines enterprise deliverables and milestones.",
                {"kind": "section", "heading": "Scope", "char_start": 0, "char_end": 75},
            )
        ],
    )

    async with app_session_maker() as session, session.begin():
        hits_plural = await search_chunks(session, user_id, "договоры")
        assert [h.file_id for h in hits_plural] == [ru_file]

        hits_instrumental = await search_chunks(session, user_id, "договорами")
        assert [h.file_id for h in hits_instrumental] == [ru_file]

        hits_en = await search_chunks(session, user_id, "contracts")
        assert [h.file_id for h in hits_en] == [en_file]

        for exact_query in ("№45", "2026", "INV-1043"):
            code_hits = await search_chunks(session, user_id, exact_query)
            assert [h.file_id for h in code_hits] == [ru_file], f"Failed for {exact_query}"


async def test_product_scenario_salamov_xlsx_grades_and_pdf_order(test_app: FastAPI) -> None:
    fake_auth: FakeAuthProvider = test_app.state.auth_provider
    processor: AsyncFileProcessor = test_app.state.file_processor
    session_factory: async_sessionmaker[AsyncSession] = test_app.state.session_factory

    xlsx_bytes = _build_students_xlsx()
    pdf_bytes = build_minimal_pdf(
        [
            (["Учебный отдел университета. Вводная страница и оглавление приказа."], False),
            (
                [
                    "Приказ №128 о назначении повышенной стипендии студенту Саламову А.",
                    "Основание: отличная успеваемость за весенний семестр 2026 года.",
                ],
                False,
            ),
        ]
    )

    async with test_app.router.lifespan_context(test_app):
        transport = ASGITransport(app=test_app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            user_id, csrf_headers = await _login_user(client, fake_auth, "dean@example.com")

            r_xlsx = await client.post(
                "/api/files",
                headers=csrf_headers,
                files={"file": ("Успеваемость.xlsx", xlsx_bytes, "application/octet-stream")},
            )
            assert r_xlsx.status_code == 202
            xlsx_id = UUID(r_xlsx.json()["id"])

            r_pdf = await client.post(
                "/api/files",
                headers=csrf_headers,
                files={"file": ("Приказ.pdf", pdf_bytes, "application/pdf")},
            )
            assert r_pdf.status_code == 202
            pdf_id = UUID(r_pdf.json()["id"])

            async with asyncio.timeout(15.0):
                await processor.wait_idle()

    async with session_factory() as session, session.begin():
        grades_hits = await search_chunks(session, user_id, "Саламов оценки", lang="ru")
        assert len(grades_hits) >= 1
        top_grades = grades_hits[0]
        assert top_grades.file_id == xlsx_id
        assert top_grades.locator["kind"] == "sheet"
        assert top_grades.locator["sheet"] == "Оценки"
        assert top_grades.locator["range"] == "A1:E4"
        assert top_grades.label == "Успеваемость.xlsx, лист Оценки, A1:E4"

        order_hits = await search_chunks(session, user_id, "Саламов приказ", lang="ru")
        assert len(order_hits) >= 1
        top_order = order_hits[0]
        assert top_order.file_id == pdf_id
        assert top_order.locator["kind"] == "pdf"
        assert top_order.locator["page_from"] <= 2 <= top_order.locator["page_to"]
        assert "Приказ.pdf, стр." in top_order.label


async def test_or_fallback_per_file_cap_limit_ranking_and_filters(
    app_session_maker: async_sessionmaker[AsyncSession],
) -> None:
    user_id, col_default = await _seed_user_with_collection(
        app_session_maker,
        email_prefix="ranking",
    )
    col_other = uuid4()
    async with app_session_maker() as session, session.begin():
        await set_rls_user(session, user_id)
        session.add(Collection(id=col_other, user_id=user_id, name="Архив", is_default=False))

    # One long file with 5 chunks matching "бюджет", varying density/relevance
    long_file_id = await _add_file_with_chunks(
        app_session_maker,
        user_id=user_id,
        collection_id=col_default,
        title="Годовой_бюджет.docx",
        fmt="docx",
        chunks=[
            (
                "Краткое упоминание слова бюджет в длинном отвлечённом тексте " + "текст " * 60,
                {"kind": "section", "heading": "Часть 1", "char_start": 0, "char_end": 100},
            ),
            (
                "Бюджет компании: бюджет доходов и бюджет расходов утверждён советом.",
                {"kind": "section", "heading": "Часть 2", "char_start": 100, "char_end": 170},
            ),
            (
                "План исполнения бюджета по кварталам.",
                {"kind": "section", "heading": "Часть 3", "char_start": 170, "char_end": 210},
            ),
            (
                "Отчёт по бюджету за третий квартал.",
                {"kind": "section", "heading": "Часть 4", "char_start": 210, "char_end": 250},
            ),
            (
                "Корректировка бюджета на следующий период.",
                {"kind": "section", "heading": "Часть 5", "char_start": 250, "char_end": 295},
            ),
        ],
    )
    second_file_id = await _add_file_with_chunks(
        app_session_maker,
        user_id=user_id,
        collection_id=col_other,
        title="Налоги_2026.txt",
        fmt="txt",
        chunks=[
            (
                "Бюджет и налоговые отчисления за полугодие.",
                {"kind": "section", "heading": "", "char_start": 0, "char_end": 43},
            ),
            (
                "Командировочные расходы сотрудников отдела.",
                {"kind": "section", "heading": "", "char_start": 44, "char_end": 87},
            ),
        ],
    )
    unrelated_file_id = await _add_file_with_chunks(
        app_session_maker,
        user_id=user_id,
        collection_id=col_other,
        title="Общее.txt",
        fmt="txt",
        chunks=[
            (
                "Обычный текст и описание без совпадений по теме.",
                {"kind": "section", "heading": "", "char_start": 0, "char_end": 48},
            )
        ],
    )

    async with app_session_maker() as session, session.begin():
        # 1. Per-file cap <= 3 and more relevant chunk ranked above noisy long chunk
        hits = await search_chunks(session, user_id, "бюджет", limit=8)
        per_file = Counter(h.file_id for h in hits)
        assert per_file[long_file_id] == 3
        assert per_file[second_file_id] == 1
        assert unrelated_file_id not in per_file
        long_hits = [h for h in hits if h.file_id == long_file_id]
        assert long_hits[0].locator["heading"] == "Часть 2"

        # 2. Respects limit parameter
        limited = await search_chunks(session, user_id, "бюджет", limit=2)
        assert len(limited) == 2

        # 3. Respects collection_id and file_ids filters
        col_hits = await search_chunks(session, user_id, "бюджет", collection_id=col_other)
        assert [h.file_id for h in col_hits] == [second_file_id]

        file_hits = await search_chunks(session, user_id, "бюджет", file_ids=[second_file_id])
        assert [h.file_id for h in file_hits] == [second_file_id]

        # 4. Second-pass OR triggers when strict query finds 0 hits, without matching stop words
        or_hits = await search_chunks(session, user_id, "бюджет и командировочные")
        chunk_ids = [h.chunk_id for h in or_hits]
        assert len(chunk_ids) == len(set(chunk_ids))  # no duplicates
        assert len(or_hits) >= 2
        assert any("командировочные" in h.content.lower() for h in or_hits)
        assert all(h.file_id != unrelated_file_id for h in or_hits)


async def test_excludes_other_users_deleted_processing_error_and_handles_replace(
    test_app: FastAPI,
) -> None:
    fake_auth: FakeAuthProvider = test_app.state.auth_provider
    session_factory: async_sessionmaker[AsyncSession] = test_app.state.session_factory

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
        async with (
            AsyncClient(transport=transport, base_url="http://test") as client_a,
            AsyncClient(transport=transport, base_url="http://test") as client_b,
        ):
            user_a, csrf_a = await _login_user(client_a, fake_auth, "alpha@example.com")
            user_b, _ = await _login_user(client_b, fake_auth, "beta@example.com")

            # Upload valid v1 file for user A
            v1_bytes = (
                "Уникальное слово альфатермин в первой версии документа для поиска.\n"
            ).encode()
            up_resp = await client_a.post(
                "/api/files",
                headers=csrf_a,
                files={"file": ("doc.txt", v1_bytes, "text/plain")},
            )
            assert up_resp.status_code == 202
            file_id = UUID(up_resp.json()["id"])
            col_id = UUID(up_resp.json()["collection_id"])
            async with asyncio.timeout(15.0):
                await gated_processor.wait_idle()

            # Also seed processing & error files for user A (must NEVER appear in search)
            await _add_file_with_chunks(
                session_factory,
                user_id=user_a,
                collection_id=col_id,
                title="in_progress.txt",
                status="processing",
                chunks=[
                    (
                        "Слово альфатермин в незавершённом файле.",
                        {"kind": "section", "heading": "", "char_start": 0, "char_end": 40},
                    )
                ],
            )
            await _add_file_with_chunks(
                session_factory,
                user_id=user_a,
                collection_id=col_id,
                title="failed.txt",
                status="error",
                chunks=[
                    (
                        "Слово альфатермин в файле с ошибкой.",
                        {"kind": "section", "heading": "", "char_start": 0, "char_end": 36},
                    )
                ],
            )

            # User A finds only ready file; user B finds nothing
            async with session_factory() as session, session.begin():
                hits_a = await search_chunks(session, user_a, "альфатермин")
                assert [h.file_id for h in hits_a] == [file_id]

            async with session_factory() as session, session.begin():
                hits_b = await search_chunks(session, user_b, "альфатермин")
                assert hits_b == []

            # Start replacement with v2 while paused: old version MUST remain searchable
            v2_bytes = (
                "Уникальное слово бетатермин во второй обновлённой версии документа.\n"
            ).encode()
            pause_replace = True
            rep_resp = await client_a.post(
                f"/api/files/{file_id}/replace",
                headers=csrf_a,
                files={"file": ("doc_v2.txt", v2_bytes, "text/plain")},
            )
            assert rep_resp.status_code == 202
            async with asyncio.timeout(5.0):
                await replace_started.wait()

            async with session_factory() as session, session.begin():
                mid_old = await search_chunks(session, user_a, "альфатермин")
                mid_new = await search_chunks(session, user_a, "бетатермин")
                assert [h.file_id for h in mid_old] == [file_id]
                assert mid_new == []

            # Finish replacement: new version searchable, old version gone
            release_replace.set()
            async with asyncio.timeout(15.0):
                await gated_processor.wait_idle()

            async with session_factory() as session, session.begin():
                after_old = await search_chunks(session, user_a, "альфатермин")
                after_new = await search_chunks(session, user_a, "бетатермин")
                assert after_old == []
                assert [h.file_id for h in after_new] == [file_id]

            # Delete file: immediately excluded from search
            del_resp = await client_a.delete(f"/api/files/{file_id}", headers=csrf_a)
            assert del_resp.status_code == 204
            async with session_factory() as session, session.begin():
                assert await search_chunks(session, user_a, "бетатермин") == []
    finally:
        await gated_processor.stop()


def test_format_hit_label_ru_and_en() -> None:
    assert (
        format_hit_label("Договор.pdf", {"kind": "pdf", "page_from": 12, "page_to": 12}, lang="ru")
        == "Договор.pdf, стр. 12"
    )
    assert (
        format_hit_label("Contract.pdf", {"kind": "pdf", "page_from": 12, "page_to": 12}, lang="en")
        == "Contract.pdf, p. 12"
    )
    assert (
        format_hit_label("Договор.pdf", {"kind": "pdf", "page_from": 3, "page_to": 4}, lang="ru")
        == "Договор.pdf, стр. 3–4"
    )
    assert (
        format_hit_label("Contract.pdf", {"kind": "pdf", "page_from": 3, "page_to": 4}, lang="en")
        == "Contract.pdf, pp. 3–4"
    )
    assert (
        format_hit_label(
            "Склад.xlsx",
            {"kind": "sheet", "sheet": "Продажи", "range": "A32:E61"},
            lang="ru",
        )
        == "Склад.xlsx, лист Продажи, A32:E61"
    )
    assert (
        format_hit_label(
            "Stock.xlsx",
            {"kind": "sheet", "sheet": "Sales", "range": "A32:E61"},
            lang="en",
        )
        == "Stock.xlsx, sheet Sales, A32:E61"
    )
    assert (
        format_hit_label("Отчёт.csv", {"kind": "rows", "row_from": 10, "row_to": 40}, lang="ru")
        == "Отчёт.csv, строки 10–40"
    )
    assert (
        format_hit_label("Report.csv", {"kind": "rows", "row_from": 10, "row_to": 40}, lang="en")
        == "Report.csv, rows 10–40"
    )
    assert (
        format_hit_label("Регламент.docx", {"kind": "section", "heading": "Оплата"}, lang="ru")
        == "Регламент.docx, раздел «Оплата»"
    )
    assert (
        format_hit_label("Policy.docx", {"kind": "section", "heading": "Payment"}, lang="en")
        == 'Policy.docx, section "Payment"'
    )
    assert format_hit_label("Записка.txt", {"kind": "section", "heading": ""}, lang="ru") == (
        "Записка.txt"
    )


async def test_edge_case_queries_return_safely_without_errors(
    app_session_maker: async_sessionmaker[AsyncSession],
) -> None:
    user_id, col_id = await _seed_user_with_collection(app_session_maker, email_prefix="edge")
    await _add_file_with_chunks(
        app_session_maker,
        user_id=user_id,
        collection_id=col_id,
        title="Sample.txt",
        chunks=[
            (
                "В этом документе есть слова и, в, на, the, and, of, договор.",
                {"kind": "section", "heading": "", "char_start": 0, "char_end": 60},
            )
        ],
    )

    edge_queries = [
        "",
        "     ",
        "и в на о",
        "the and of in",
        '"""((())) & | ! :* \\ % _ ???',
        "слово " * 300,  # > 500 chars -> truncated cleanly
    ]

    async with app_session_maker() as session, session.begin():
        for q in edge_queries:
            result = await search_chunks(session, user_id, q)
            assert isinstance(result, list)
            if q.strip() in {"", "и в на о", "the and of in", '"""((())) & | ! :* \\ % _ ???'}:
                assert result == []


async def test_title_search_typo_case_substring_escaping_and_api_endpoint(
    test_app: FastAPI,
) -> None:
    fake_auth: FakeAuthProvider = test_app.state.auth_provider
    session_factory: async_sessionmaker[AsyncSession] = test_app.state.session_factory

    transport = ASGITransport(app=test_app)
    async with (
        AsyncClient(transport=transport, base_url="http://test") as client_a,
        AsyncClient(transport=transport, base_url="http://test") as client_b,
    ):
        user_a, _ = await _login_user(client_a, fake_auth, "titles_a@example.com")
        user_b, _ = await _login_user(client_b, fake_auth, "titles_b@example.com")

        # Lookup default collections and seed files with varied titles
        from app.repositories.collections import CollectionRepository

        col_repo = CollectionRepository()
        async with session_factory() as session, session.begin():
            await set_rls_user(session, user_a)
            col_a = await col_repo.get_default(session, user_a)
            assert col_a is not None
            col_a_id = col_a.id
        async with session_factory() as session, session.begin():
            await set_rls_user(session, user_b)
            col_b = await col_repo.get_default(session, user_b)
            assert col_b is not None
            col_b_id = col_b.id

        for title in (
            "Договор поставки №45.pdf",
            "Скидка 50%.xlsx",
            "отчёт_2026.csv",
            "Записка.txt",
        ):
            await _add_file_with_chunks(
                session_factory,
                user_id=user_a,
                collection_id=col_a_id,
                title=title,
                fmt=title.rsplit(".", 1)[1],
            )

        # User B also has a matching title — must never leak to User A
        await _add_file_with_chunks(
            session_factory,
            user_id=user_b,
            collection_id=col_b_id,
            title="Договор чужого пользователя.pdf",
            fmt="pdf",
        )

        # Direct service checks: typo, case-insensitive, substring, escaping % and _
        async with session_factory() as session, session.begin():
            typo_res = await search_files_by_title(session, user_a, "дговор")
            assert [f.title for f in typo_res] == ["Договор поставки №45.pdf"]

            case_res = await search_files_by_title(session, user_a, "ДОГОВОР")
            assert [f.title for f in case_res] == ["Договор поставки №45.pdf"]

            part_res = await search_files_by_title(session, user_a, "поставк")
            assert [f.title for f in part_res] == ["Договор поставки №45.pdf"]

            percent_res = await search_files_by_title(session, user_a, "%")
            assert [f.title for f in percent_res] == ["Скидка 50%.xlsx"]

            underscore_res = await search_files_by_title(session, user_a, "_")
            assert [f.title for f in underscore_res] == ["отчёт_2026.csv"]

        # GET /api/files?q=... filters matches, keeps total used/limit, and isolates users
        api_typo = await client_a.get("/api/files", params={"q": "дговор"})
        assert api_typo.status_code == 200
        payload = api_typo.json()
        assert [item["title"] for item in payload["items"]] == ["Договор поставки №45.pdf"]
        assert payload["used"] == 4
        assert payload["limit"] == MAX_FILES_PER_USER

        api_b = await client_b.get("/api/files", params={"q": "дговор"})
        assert api_b.status_code == 200
        payload_b = api_b.json()
        assert [item["title"] for item in payload_b["items"]] == ["Договор чужого пользователя.pdf"]
        assert payload_b["used"] == 1
        assert payload_b["limit"] == MAX_FILES_PER_USER
