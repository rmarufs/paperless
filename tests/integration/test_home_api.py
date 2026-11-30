from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import settings
from app.core.cookies import ACCESS_COOKIE_NAME, CSRF_COOKIE_NAME
from app.core.csrf import CSRF_HEADER_NAME, generate_csrf_token
from app.db.models.chat import Chat, Message, MessageCitation
from app.db.models.file import Chunk, Collection, File
from app.db.models.profile import Profile
from app.db.session import set_rls_user
from app.integrations.auth.fake import FakeAuthProvider


async def _seed_user_and_default_collection(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    email: str,
    first_name: str = "Маруф",
) -> tuple[UUID, UUID]:
    user_id = uuid4()
    async with session_factory() as session, session.begin():
        await set_rls_user(session, user_id)
        session.add(
            Profile(
                id=user_id,
                first_name=first_name,
                last_name="Иванов",
                profession="Инженер",
                email=email,
            )
        )
        default_col = Collection(user_id=user_id, name="Личное", is_default=True)
        session.add(default_col)
        await session.flush()
        col_id = default_col.id
    return user_id, col_id


def _auth_cookies(app: FastAPI, user_id: UUID) -> dict[str, str]:
    provider: FakeAuthProvider = app.state.auth_provider
    return {ACCESS_COOKIE_NAME: provider.issue_access_token(user_id)}


async def test_recent_files_ordering_statuses_collection_and_isolation(
    test_app: FastAPI,
) -> None:
    session_factory: async_sessionmaker[AsyncSession] = test_app.state.session_factory
    user_a, col_default = await _seed_user_and_default_collection(
        session_factory, email="recent-a@example.com"
    )
    user_b, col_b = await _seed_user_and_default_collection(
        session_factory, email="recent-b@example.com"
    )

    now = datetime.now(UTC)
    async with session_factory() as session, session.begin():
        await set_rls_user(session, user_a)
        col_contracts = Collection(user_id=user_a, name="Договоры", is_default=False)
        session.add(col_contracts)
        await session.flush()

        # Uploaded files (no last_opened_at yet):
        f_old = File(
            user_id=user_a,
            collection_id=col_default,
            title="old.txt",
            format="txt",
            size_bytes=100,
            status="ready",
            created_at=now - timedelta(hours=3),
        )
        f_mid = File(
            user_id=user_a,
            collection_id=col_contracts.id,
            title="contract.pdf",
            format="pdf",
            size_bytes=200,
            status="ready",
            replace_status="processing",  # ready file in replacement -> MUST be included
            created_at=now - timedelta(hours=2),
        )
        f_new = File(
            user_id=user_a,
            collection_id=col_default,
            title="newest.docx",
            format="docx",
            size_bytes=300,
            status="ready",
            created_at=now - timedelta(hours=1),
        )
        f_processing = File(
            user_id=user_a,
            collection_id=col_default,
            title="in_progress.pdf",
            format="pdf",
            size_bytes=400,
            status="processing",
            created_at=now,
        )
        f_error = File(
            user_id=user_a,
            collection_id=col_default,
            title="broken.pdf",
            format="pdf",
            size_bytes=400,
            status="error",
            error_message="no_text",
            created_at=now,
        )
        session.add_all([f_old, f_mid, f_new, f_processing, f_error])
        await session.flush()
        f_old_id, f_mid_id, f_new_id = f_old.id, f_mid.id, f_new.id
        col_contracts_id = col_contracts.id

    async with session_factory() as session, session.begin():
        await set_rls_user(session, user_b)
        session.add(
            File(
                user_id=user_b,
                collection_id=col_b,
                title="foreign.pdf",
                format="pdf",
                size_bytes=500,
                status="ready",
                last_opened_at=now,
                last_opened_from="chat",
            )
        )

    transport = ASGITransport(app=test_app)
    async with AsyncClient(
        transport=transport,
        base_url="http://test",
        cookies=_auth_cookies(test_app, user_a),
    ) as client:
        # 1. Without any opened files -> 2 most recently uploaded ready/replacing files.
        resp1 = await client.get("/api/files/recent")
        assert resp1.status_code == 200
        items1 = resp1.json()["items"]
        assert [item["id"] for item in items1] == [str(f_new_id), str(f_mid_id)]
        assert items1[1]["collection_name"] == "Договоры"
        assert items1[1]["replace_status"] == "processing"

        # 1b. Mark only 1 file as opened -> returns [opened, newest_uploaded] without duplicates.
        async with session_factory() as session, session.begin():
            await set_rls_user(session, user_a)
            await session.execute(
                update(File)
                .where(File.id == f_old_id)
                .values(last_opened_at=now - timedelta(minutes=5), last_opened_from="chat")
            )

        resp_mixed = await client.get("/api/files/recent")
        assert resp_mixed.status_code == 200
        items_mixed = resp_mixed.json()["items"]
        assert [item["id"] for item in items_mixed] == [str(f_old_id), str(f_new_id)]
        assert items_mixed[0]["last_opened_at"] is not None
        assert items_mixed[0]["last_opened_from"] == "chat"
        assert items_mixed[1]["last_opened_at"] is None

        # 2. Mark second file as opened -> returns those 2 ordered by last_opened_at DESC.
        async with session_factory() as session, session.begin():
            await set_rls_user(session, user_a)
            await session.execute(
                update(File)
                .where(File.id == f_mid_id)
                .values(last_opened_at=now - timedelta(minutes=1), last_opened_from="files")
            )

        resp2 = await client.get("/api/files/recent")
        assert resp2.status_code == 200
        items2 = resp2.json()["items"]
        assert [item["id"] for item in items2] == [str(f_mid_id), str(f_old_id)]
        assert items2[0]["last_opened_from"] == "files"
        assert items2[1]["last_opened_from"] == "chat"

        # 3. Filter by collection_id -> only files from that collection.
        resp3 = await client.get(f"/api/files/recent?collection_id={col_contracts_id}")
        assert resp3.status_code == 200
        items3 = resp3.json()["items"]
        assert [item["id"] for item in items3] == [str(f_mid_id)]

        # 4. Never leaks foreign user's files.
        titles = {item["title"] for item in items1 + items2 + items3}
        assert "foreign.pdf" not in titles
        assert "in_progress.pdf" not in titles
        assert "broken.pdf" not in titles


async def test_chats_list_collection_filter_sources_count_and_formats(
    test_app: FastAPI,
) -> None:
    session_factory: async_sessionmaker[AsyncSession] = test_app.state.session_factory
    user_a, col_default = await _seed_user_and_default_collection(
        session_factory, email="chats-home-a@example.com"
    )
    user_b, col_b = await _seed_user_and_default_collection(
        session_factory, email="chats-home-b@example.com"
    )

    async with session_factory() as session, session.begin():
        await set_rls_user(session, user_a)
        col_contracts = Collection(user_id=user_a, name="Договоры", is_default=False)
        session.add(col_contracts)
        await session.flush()

        f_pdf = File(
            user_id=user_a,
            collection_id=col_contracts.id,
            title="dogovor.pdf",
            format="pdf",
            size_bytes=120,
            status="ready",
        )
        f_xlsx = File(
            user_id=user_a,
            collection_id=col_default,
            title="staff.xlsx",
            format="xlsx",
            size_bytes=120,
            status="ready",
        )
        f_pdf2 = File(
            user_id=user_a,
            collection_id=col_contracts.id,
            title="act.pdf",
            format="pdf",
            size_bytes=120,
            status="ready",
        )
        session.add_all([f_pdf, f_xlsx, f_pdf2])
        await session.flush()

        ch_pdf = Chunk(
            file_id=f_pdf.id,
            user_id=user_a,
            position=0,
            content="Срок оплаты 10 дней",
            locator={"kind": "page", "page": 1},
        )
        ch_xlsx = Chunk(
            file_id=f_xlsx.id,
            user_id=user_a,
            position=0,
            content="Иванов Сергей Петрович",
            locator={"kind": "sheet", "sheet": "Октябрь", "range": "A1:B2"},
        )
        ch_pdf2 = Chunk(
            file_id=f_pdf2.id,
            user_id=user_a,
            position=0,
            content="Акт подписан",
            locator={"kind": "page", "page": 1},
        )
        session.add_all([ch_pdf, ch_xlsx, ch_pdf2])
        await session.flush()

        # Chat 1 cites f_xlsx + f_pdf + f_pdf2 -> 3 distinct files, 2 unique formats ["xlsx", "pdf"]
        chat1 = Chat(user_id=user_a, title="Иванов в договоре")
        # Chat 2 cites only f_xlsx (col_default) -> 1 source, ["xlsx"]
        chat2 = Chat(user_id=user_a, title="Список сотрудников")
        # Chat 3 has no citations -> 0 sources, []
        chat3 = Chat(user_id=user_a, title="Пустой поиск")
        session.add_all([chat1, chat2, chat3])
        await session.flush()

        m1 = Message(
            chat_id=chat1.id, user_id=user_a, role="assistant", content="Ответ [1] [2] [3]"
        )
        m2 = Message(chat_id=chat2.id, user_id=user_a, role="assistant", content="Ответ [1]")
        m3 = Message(chat_id=chat3.id, user_id=user_a, role="assistant", content="Нет в файлах")
        session.add_all([m1, m2, m3])
        await session.flush()

        session.add_all(
            [
                MessageCitation(
                    message_id=m1.id,
                    user_id=user_a,
                    chunk_id=ch_xlsx.id,
                    label="staff.xlsx, лист Октябрь",
                    position=1,
                ),
                MessageCitation(
                    message_id=m1.id,
                    user_id=user_a,
                    chunk_id=ch_pdf.id,
                    label="dogovor.pdf, стр. 1",
                    position=2,
                ),
                MessageCitation(
                    message_id=m1.id,
                    user_id=user_a,
                    chunk_id=ch_pdf2.id,
                    label="act.pdf, стр. 1",
                    position=3,
                ),
                MessageCitation(
                    message_id=m2.id,
                    user_id=user_a,
                    chunk_id=ch_xlsx.id,
                    label="staff.xlsx, лист Октябрь",
                    position=1,
                ),
            ]
        )
        col_contracts_id = col_contracts.id
        chat1_id, chat2_id, chat3_id = chat1.id, chat2.id, chat3.id

    # Seed foreign user's chat to verify RLS isolation.
    async with session_factory() as session, session.begin():
        await set_rls_user(session, user_b)
        session.add(Chat(user_id=user_b, title="Чужой чат"))

    transport = ASGITransport(app=test_app)
    async with AsyncClient(
        transport=transport,
        base_url="http://test",
        cookies=_auth_cookies(test_app, user_a),
    ) as client:
        resp_all = await client.get("/api/chats")
        assert resp_all.status_code == 200
        body_all = resp_all.json()
        assert body_all["total"] == 3
        assert body_all["total_all"] == 3
        assert body_all["limit"] == 14

        by_id = {item["id"]: item for item in body_all["items"]}
        assert by_id[str(chat1_id)]["sources_count"] == 3
        assert by_id[str(chat1_id)]["formats"] == ["xlsx", "pdf"]
        assert by_id[str(chat2_id)]["sources_count"] == 1
        assert by_id[str(chat2_id)]["formats"] == ["xlsx"]
        assert by_id[str(chat3_id)]["sources_count"] == 0
        assert by_id[str(chat3_id)]["formats"] == []

        resp_filtered = await client.get(f"/api/chats?collection_id={col_contracts_id}")
        assert resp_filtered.status_code == 200
        body_filtered = resp_filtered.json()
        assert [item["id"] for item in body_filtered["items"]] == [str(chat1_id)]
        assert body_filtered["total"] == 1
        assert body_filtered["total_all"] == 3


async def test_patch_chat_rename_validation_csrf_isolation_and_preserves_updated_at(
    test_app: FastAPI,
) -> None:
    session_factory: async_sessionmaker[AsyncSession] = test_app.state.session_factory
    user_a, _ = await _seed_user_and_default_collection(
        session_factory, email="rename-a@example.com"
    )
    user_b, _ = await _seed_user_and_default_collection(
        session_factory, email="rename-b@example.com"
    )

    old_ts = datetime.now(UTC) - timedelta(hours=3)
    new_ts = datetime.now(UTC) - timedelta(minutes=5)
    async with session_factory() as session, session.begin():
        await set_rls_user(session, user_a)
        chat_older = Chat(
            user_id=user_a,
            title="Старый чат",
            created_at=old_ts,
            updated_at=old_ts,
        )
        chat_newer = Chat(
            user_id=user_a,
            title="Новый чат",
            created_at=new_ts,
            updated_at=new_ts,
        )
        session.add_all([chat_older, chat_newer])
        await session.flush()
        older_id, newer_id = chat_older.id, chat_newer.id

    csrf_token = generate_csrf_token(settings.SECRET_KEY)
    cookies_a = {**_auth_cookies(test_app, user_a), CSRF_COOKIE_NAME: csrf_token}
    cookies_b = {**_auth_cookies(test_app, user_b), CSRF_COOKIE_NAME: csrf_token}
    headers = {CSRF_HEADER_NAME: csrf_token}

    transport = ASGITransport(app=test_app)
    async with AsyncClient(
        transport=transport,
        base_url="http://test",
        cookies=cookies_a,
    ) as client:
        # Missing CSRF -> 403
        resp_no_csrf = await client.patch(
            f"/api/chats/{older_id}",
            json={"title": "Без токена"},
        )
        assert resp_no_csrf.status_code == 403

        # Empty / whitespace -> 422
        resp_empty = await client.patch(
            f"/api/chats/{older_id}",
            headers=headers,
            json={"title": "   "},
        )
        assert resp_empty.status_code == 422
        assert "от 1 до 60" in resp_empty.json()["detail"]

        # 61 chars -> 422
        resp_long = await client.patch(
            f"/api/chats/{older_id}",
            headers=headers,
            json={"title": "а" * 61},
        )
        assert resp_long.status_code == 422
        assert "от 1 до 60" in resp_long.json()["detail"]

        # Valid rename (trims spaces, preserves updated_at & list order)
        resp_ok = await client.patch(
            f"/api/chats/{older_id}",
            headers=headers,
            json={"title": "  Договор №45 — итог  "},
        )
        assert resp_ok.status_code == 200
        body = resp_ok.json()
        assert body["title"] == "Договор №45 — итог"
        assert datetime.fromisoformat(body["updated_at"]) == old_ts

        # Chat order in GET /api/chats must remain unchanged (newer still first).
        list_resp = await client.get("/api/chats")
        assert list_resp.status_code == 200
        assert [item["id"] for item in list_resp.json()["items"]] == [
            str(newer_id),
            str(older_id),
        ]

    # Foreign user -> 404
    async with AsyncClient(
        transport=transport,
        base_url="http://test",
        cookies=cookies_b,
    ) as client_b:
        resp_foreign = await client_b.patch(
            f"/api/chats/{older_id}",
            headers=headers,
            json={"title": "Чужое переименование"},
        )
        assert resp_foreign.status_code == 404


async def test_chats_list_preview_strips_citations_markdown_truncates_and_empty(
    test_app: FastAPI,
) -> None:
    session_factory: async_sessionmaker[AsyncSession] = test_app.state.session_factory
    user_id, _ = await _seed_user_and_default_collection(
        session_factory, email="preview-home@example.com"
    )

    now = datetime.now(UTC)
    async with session_factory() as session, session.begin():
        await set_rls_user(session, user_id)
        chat_md = Chat(user_id=user_id, title="Markdown и ссылки")
        chat_long = Chat(user_id=user_id, title="Длинный ответ")
        chat_empty = Chat(user_id=user_id, title="Без ответа ассистента")
        session.add_all([chat_md, chat_long, chat_empty])
        await session.flush()

        session.add_all(
            [
                # Earlier assistant message should NOT be used for preview.
                Message(
                    chat_id=chat_md.id,
                    user_id=user_id,
                    role="assistant",
                    content="Старый первый ответ",
                    created_at=now - timedelta(minutes=10),
                ),
                Message(
                    chat_id=chat_md.id,
                    user_id=user_id,
                    role="user",
                    content="Уточни условия",
                    created_at=now - timedelta(minutes=5),
                ),
                Message(
                    chat_id=chat_md.id,
                    user_id=user_id,
                    role="assistant",
                    content=(
                        "## Итоги договора [1]\n\n"
                        "- **Срок оплаты**: 10 рабочих дней [1, 2].\n"
                        "- См. [приложение](https://example.com) и `код_123`."
                    ),
                    created_at=now - timedelta(minutes=1),
                ),
                Message(
                    chat_id=chat_long.id,
                    user_id=user_id,
                    role="assistant",
                    content=(
                        "Согласно пункту 4.2 договора поставки [1], покупатель обязан "
                        "оплатить поставленный товар в течение десяти банковских дней "
                        "с момента подписания акта приёма-передачи без задержек и дополнительных "
                        "уведомлений со стороны поставщика [2]."
                    ),
                    created_at=now,
                ),
                Message(
                    chat_id=chat_empty.id,
                    user_id=user_id,
                    role="user",
                    content="Только вопрос пользователя",
                    created_at=now,
                ),
            ]
        )
        chat_md_id, chat_long_id, chat_empty_id = chat_md.id, chat_long.id, chat_empty.id

    transport = ASGITransport(app=test_app)
    async with AsyncClient(
        transport=transport,
        base_url="http://test",
        cookies=_auth_cookies(test_app, user_id),
    ) as client:
        resp = await client.get("/api/chats")
        assert resp.status_code == 200
        by_id = {item["id"]: item for item in resp.json()["items"]}

        md_preview = by_id[str(chat_md_id)]["preview"]
        assert "Старый первый ответ" not in md_preview
        assert "Итоги договора" in md_preview
        assert "Срок оплаты: 10 рабочих дней." in md_preview
        assert "приложение" in md_preview
        assert "код_123" in md_preview
        assert "[1]" not in md_preview
        assert "[1, 2]" not in md_preview
        assert "**" not in md_preview
        assert "##" not in md_preview
        assert "https://example.com" not in md_preview
        assert "`" not in md_preview

        long_preview = by_id[str(chat_long_id)]["preview"]
        assert len(long_preview) <= 160
        assert long_preview.endswith("…")
        assert "[1]" not in long_preview
        assert "[2]" not in long_preview

        assert by_id[str(chat_empty_id)]["preview"] == ""
