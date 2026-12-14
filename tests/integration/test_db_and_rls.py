import asyncio
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from sqlalchemy import delete, func, select, text, update
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.core.config import settings
from app.db.models import (
    Chat,
    Chunk,
    Collection,
    File,
    FileContent,
    LLMUsage,
    Message,
    MessageCitation,
    Profile,
)
from app.db.session import user_db_session
from tests.fixtures.db import run_alembic_command


async def _populate_full_user_graph(
    session_factory: async_sessionmaker[AsyncSession],
    user_id: UUID,
) -> dict[str, UUID]:
    col_id = uuid4()
    file_id = uuid4()
    chunk_id = uuid4()
    chat_id = uuid4()
    msg_id = uuid4()
    cit_id = uuid4()

    async with user_db_session(user_id, session_factory) as session:
        session.add(
            Profile(
                id=user_id,
                first_name="Ivan",
                last_name="Petrov",
                profession="Engineer",
                email=f"{user_id}@example.com",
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
        await session.flush()

        session.add(
            File(
                id=file_id,
                user_id=user_id,
                collection_id=col_id,
                title="Договор.pdf",
                format="pdf",
                size_bytes=2048,
                status="ready",
            )
        )
        await session.flush()

        session.add(
            FileContent(
                file_id=file_id,
                user_id=user_id,
                markdown="# Договор\nТекст документа",
                outline=[{"title": "Договор", "level": 1}],
            )
        )
        session.add(
            Chunk(
                id=chunk_id,
                user_id=user_id,
                file_id=file_id,
                position=1,
                content="Текст фрагмента договора",
                locator={"page": 1},
            )
        )
        session.add(
            Chat(
                id=chat_id,
                user_id=user_id,
                title="Обсуждение договора",
            )
        )
        await session.flush()

        session.add(
            Message(
                id=msg_id,
                chat_id=chat_id,
                user_id=user_id,
                role="assistant",
                content="Сумма договора указана на странице 1.",
            )
        )
        await session.flush()

        session.add(
            MessageCitation(
                id=cit_id,
                message_id=msg_id,
                user_id=user_id,
                chunk_id=chunk_id,
                label="Договор.pdf, стр. 1",
                position=1,
            )
        )

    return {
        "profile_id": user_id,
        "collection_id": col_id,
        "file_id": file_id,
        "chunk_id": chunk_id,
        "chat_id": chat_id,
        "message_id": msg_id,
        "citation_id": cit_id,
    }


async def test_migrations_upgrade_downgrade_upgrade() -> None:
    await asyncio.to_thread(run_alembic_command, "upgrade", "head")
    await asyncio.to_thread(run_alembic_command, "downgrade", "base")

    owner_engine = create_async_engine(settings.TEST_MIGRATION_DATABASE_URL, poolclass=NullPool)
    try:
        async with owner_engine.connect() as conn:
            schema_row = (
                await conn.execute(
                    text(
                        "SELECT schema_name FROM information_schema.schemata "
                        "WHERE schema_name = 'app'"
                    )
                )
            ).first()
            assert schema_row is None
    finally:
        await owner_engine.dispose()

    await asyncio.to_thread(run_alembic_command, "upgrade", "head")

    owner_engine = create_async_engine(settings.TEST_MIGRATION_DATABASE_URL, poolclass=NullPool)
    try:
        async with owner_engine.connect() as conn:
            tables = (
                (
                    await conn.execute(
                        text("SELECT tablename FROM pg_tables WHERE schemaname = 'app'")
                    )
                )
                .scalars()
                .all()
            )
            assert set(tables) == {
                "profiles",
                "collections",
                "files",
                "file_contents",
                "chunks",
                "chats",
                "messages",
                "message_citations",
                "llm_usage",
                "guest_signups",
                "guest_daily_usage",
            }
    finally:
        await owner_engine.dispose()


# These tables intentionally have no RLS:
# - guest_signups: stores only a salted IP hash and timestamp before any user exists.
# - guest_daily_usage: stores only an aggregate per-UTC-day counter across all guests,
#   with no user_id and no user data.
_TABLES_WITHOUT_RLS = frozenset({"guest_signups", "guest_daily_usage"})


async def test_all_app_tables_have_forced_rls_except_explicit_exceptions(
    migrated_test_db: None,
) -> None:
    _ = migrated_test_db
    owner_engine = create_async_engine(settings.TEST_MIGRATION_DATABASE_URL, poolclass=NullPool)
    try:
        async with owner_engine.connect() as conn:
            rows = (
                await conn.execute(
                    text(
                        "SELECT c.relname, c.relrowsecurity, c.relforcerowsecurity "
                        "FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
                        "WHERE n.nspname = 'app' AND c.relkind = 'r'"
                    )
                )
            ).all()
    finally:
        await owner_engine.dispose()

    assert rows
    for relname, rls_enabled, rls_forced in rows:
        if relname in _TABLES_WITHOUT_RLS:
            assert rls_enabled is False, relname
            continue
        assert rls_enabled is True, relname
        assert rls_forced is True, relname


async def test_migrations_pass_when_app_role_already_exists() -> None:
    await asyncio.to_thread(run_alembic_command, "upgrade", "head")
    await asyncio.to_thread(run_alembic_command, "downgrade", "base")

    owner_engine = create_async_engine(settings.TEST_MIGRATION_DATABASE_URL, poolclass=NullPool)
    try:
        async with owner_engine.connect() as conn:
            role_exists = (
                await conn.execute(text("SELECT 1 FROM pg_roles WHERE rolname = 'paperless_app'"))
            ).scalar()
            assert role_exists == 1
    finally:
        await owner_engine.dispose()

    # Re-applying all migrations when paperless_app already exists exercises the ELSE branch in 0002
    await asyncio.to_thread(run_alembic_command, "upgrade", "head")

    owner_engine = create_async_engine(settings.TEST_MIGRATION_DATABASE_URL, poolclass=NullPool)
    try:
        async with owner_engine.connect() as conn:
            role_row = (
                await conn.execute(
                    text(
                        "SELECT rolcanlogin, rolsuper, rolbypassrls "
                        "FROM pg_roles WHERE rolname = 'paperless_app'"
                    )
                )
            ).first()
            assert role_row == (True, False, False)
    finally:
        await owner_engine.dispose()


async def test_paperless_app_role_has_no_superuser_no_bypassrls_and_no_ddl(
    app_session_maker: async_sessionmaker[AsyncSession],
) -> None:
    async with app_session_maker() as session, session.begin():
        current_role = (await session.execute(text("SELECT current_user"))).scalar_one()
        assert current_role == "paperless_app"

        role_info = (
            await session.execute(
                text(
                    "SELECT rolsuper, rolbypassrls, rolcanlogin, rolcreatedb, rolcreaterole "
                    "FROM pg_roles WHERE rolname = 'paperless_app'"
                )
            )
        ).one()
        assert role_info.rolsuper is False
        assert role_info.rolbypassrls is False
        assert role_info.rolcanlogin is True
        assert role_info.rolcreatedb is False
        assert role_info.rolcreaterole is False

    with pytest.raises(DBAPIError):
        async with app_session_maker() as session, session.begin():
            await session.execute(text("CREATE TABLE app.hack_attempt (id int)"))


async def test_rls_isolation_between_users_and_without_user_id(
    app_session_maker: async_sessionmaker[AsyncSession],
) -> None:
    user_a = uuid4()
    user_b = uuid4()
    ids_a = await _populate_full_user_graph(app_session_maker, user_a)
    ids_b = await _populate_full_user_graph(app_session_maker, user_b)

    all_models = (
        Profile,
        Collection,
        File,
        FileContent,
        Chunk,
        Chat,
        Message,
        MessageCitation,
    )

    # Without app.user_id set, nothing is visible
    async with app_session_maker() as session, session.begin():
        for model in all_models:
            rows = (await session.execute(select(model))).scalars().all()
            assert rows == []

    # With empty app.user_id, nothing is visible
    async with app_session_maker() as session, session.begin():
        await session.execute(text("SELECT set_config('app.user_id', '', true)"))
        for model in all_models:
            rows = (await session.execute(select(model))).scalars().all()
            assert rows == []

    # User B only sees User B's rows and cannot update or delete User A's rows
    async with user_db_session(user_b, app_session_maker) as session:
        assert (await session.execute(select(Profile))).scalars().one().id == user_b
        assert (await session.execute(select(Collection))).scalars().one().id == ids_b[
            "collection_id"
        ]
        assert (await session.execute(select(File))).scalars().one().id == ids_b["file_id"]
        assert (await session.execute(select(FileContent))).scalars().one().file_id == ids_b[
            "file_id"
        ]
        assert (await session.execute(select(Chunk))).scalars().one().id == ids_b["chunk_id"]
        assert (await session.execute(select(Chat))).scalars().one().id == ids_b["chat_id"]
        assert (await session.execute(select(Message))).scalars().one().id == ids_b["message_id"]
        assert (await session.execute(select(MessageCitation))).scalars().one().id == ids_b[
            "citation_id"
        ]

        # Attempt to UPDATE User A's rows as User B
        await session.execute(
            update(Profile).where(Profile.id == user_a).values(first_name="Hacked")
        )
        await session.execute(
            update(Collection).where(Collection.id == ids_a["collection_id"]).values(name="Hacked")
        )
        await session.execute(
            update(File).where(File.id == ids_a["file_id"]).values(title="Hacked.pdf")
        )
        await session.execute(
            update(FileContent)
            .where(FileContent.file_id == ids_a["file_id"])
            .values(markdown="Hacked")
        )
        await session.execute(
            update(Chunk).where(Chunk.id == ids_a["chunk_id"]).values(content="Hacked")
        )
        await session.execute(
            update(Chat).where(Chat.id == ids_a["chat_id"]).values(title="Hacked")
        )
        await session.execute(
            update(Message).where(Message.id == ids_a["message_id"]).values(content="Hacked")
        )
        await session.execute(
            update(MessageCitation)
            .where(MessageCitation.id == ids_a["citation_id"])
            .values(label="Hacked")
        )

        # Attempt to DELETE User A's rows as User B
        await session.execute(
            delete(MessageCitation).where(MessageCitation.id == ids_a["citation_id"])
        )
        await session.execute(delete(Message).where(Message.id == ids_a["message_id"]))
        await session.execute(delete(Chat).where(Chat.id == ids_a["chat_id"]))
        await session.execute(delete(Chunk).where(Chunk.id == ids_a["chunk_id"]))
        await session.execute(delete(FileContent).where(FileContent.file_id == ids_a["file_id"]))
        await session.execute(delete(File).where(File.id == ids_a["file_id"]))
        await session.execute(delete(Collection).where(Collection.id == ids_a["collection_id"]))
        await session.execute(delete(Profile).where(Profile.id == user_a))

    # Verify User A's rows are untouched
    async with user_db_session(user_a, app_session_maker) as session:
        profile_a = (await session.execute(select(Profile))).scalars().one()
        assert profile_a.first_name == "Ivan"
        file_a = (await session.execute(select(File))).scalars().one()
        assert file_a.title == "Договор.pdf"
        citation_a = (await session.execute(select(MessageCitation))).scalars().one()
        assert citation_a.label == "Договор.pdf, стр. 1"

    # Inserting a row with foreign user_id (User A) while authenticated as User B is rejected
    foreign_rows = [
        Profile(
            id=user_a,
            first_name="Fake",
            last_name="User",
            profession="None",
            email="fake@example.com",
        ),
        Collection(user_id=user_a, name="Чужая", is_default=False),
        File(
            user_id=user_a,
            collection_id=ids_a["collection_id"],
            title="Alien.pdf",
            format="pdf",
            size_bytes=100,
            status="ready",
        ),
        FileContent(file_id=ids_a["file_id"], user_id=user_a, markdown="Alien"),
        Chunk(
            user_id=user_a,
            file_id=ids_a["file_id"],
            position=2,
            content="Alien",
            locator={},
        ),
        Chat(user_id=user_a, title="Alien chat"),
        Message(
            chat_id=ids_a["chat_id"],
            user_id=user_a,
            role="user",
            content="Alien msg",
        ),
        MessageCitation(
            message_id=ids_a["message_id"],
            user_id=user_a,
            chunk_id=ids_a["chunk_id"],
            label="Alien, p. 1",
            position=1,
        ),
    ]
    for row in foreign_rows:
        with pytest.raises(DBAPIError):
            async with user_db_session(user_b, app_session_maker) as session:
                session.add(row)


async def test_cannot_reference_other_user_objects(
    app_session_maker: async_sessionmaker[AsyncSession],
) -> None:
    user_a = uuid4()
    user_b = uuid4()
    ids_a = await _populate_full_user_graph(app_session_maker, user_a)
    ids_b = await _populate_full_user_graph(app_session_maker, user_b)

    # 1. File referencing another user's collection
    with pytest.raises(IntegrityError):
        async with user_db_session(user_b, app_session_maker) as session:
            session.add(
                File(
                    user_id=user_b,
                    collection_id=ids_a["collection_id"],
                    title="CrossUser.pdf",
                    format="pdf",
                    size_bytes=512,
                    status="ready",
                )
            )

    # 2. FileContent referencing another user's file
    with pytest.raises(IntegrityError):
        async with user_db_session(user_b, app_session_maker) as session:
            session.add(
                FileContent(
                    file_id=ids_a["file_id"],
                    user_id=user_b,
                    markdown="Cross-user content",
                )
            )

    # 3. Chunk referencing another user's file
    with pytest.raises(IntegrityError):
        async with user_db_session(user_b, app_session_maker) as session:
            session.add(
                Chunk(
                    user_id=user_b,
                    file_id=ids_a["file_id"],
                    position=1,
                    content="Cross-user chunk",
                    locator={},
                )
            )

    # 4. Message referencing another user's chat
    with pytest.raises(IntegrityError):
        async with user_db_session(user_b, app_session_maker) as session:
            session.add(
                Message(
                    chat_id=ids_a["chat_id"],
                    user_id=user_b,
                    role="user",
                    content="Cross-user message",
                )
            )

    # 5. MessageCitation referencing another user's message
    with pytest.raises(IntegrityError):
        async with user_db_session(user_b, app_session_maker) as session:
            session.add(
                MessageCitation(
                    message_id=ids_a["message_id"],
                    user_id=user_b,
                    chunk_id=ids_b["chunk_id"],
                    label="Договор.pdf, стр. 1",
                    position=1,
                )
            )

    # 6. MessageCitation referencing another user's chunk
    with pytest.raises(IntegrityError):
        async with user_db_session(user_b, app_session_maker) as session:
            session.add(
                MessageCitation(
                    message_id=ids_b["message_id"],
                    user_id=user_b,
                    chunk_id=ids_a["chunk_id"],
                    label="Чужой фрагмент, стр. 1",
                    position=2,
                )
            )


async def test_files_limit_100_per_user(
    app_session_maker: async_sessionmaker[AsyncSession],
) -> None:
    user_a = uuid4()
    user_b = uuid4()
    col_a = uuid4()
    col_b = uuid4()

    async with user_db_session(user_a, app_session_maker) as session:
        session.add(Collection(id=col_a, user_id=user_a, name="Личное", is_default=True))
        await session.flush()
        for idx in range(100):
            session.add(
                File(
                    user_id=user_a,
                    collection_id=col_a,
                    title=f"file_{idx}.txt",
                    format="txt",
                    size_bytes=128,
                    status="ready",
                )
            )

    with pytest.raises(DBAPIError, match="File limit exceeded"):
        async with user_db_session(user_a, app_session_maker) as session:
            session.add(
                File(
                    user_id=user_a,
                    collection_id=col_a,
                    title="file_101.txt",
                    format="txt",
                    size_bytes=128,
                    status="ready",
                )
            )

    # Another user can still insert files
    async with user_db_session(user_b, app_session_maker) as session:
        session.add(Collection(id=col_b, user_id=user_b, name="Личное", is_default=True))
        await session.flush()
        session.add(
            File(
                user_id=user_b,
                collection_id=col_b,
                title="user_b.txt",
                format="txt",
                size_bytes=128,
                status="ready",
            )
        )


async def test_chats_limit_14_deletes_oldest_with_cascade(
    app_session_maker: async_sessionmaker[AsyncSession],
) -> None:
    user_id = uuid4()
    base_time = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)
    chat_ids: list[UUID] = []

    async with user_db_session(user_id, app_session_maker) as session:
        for idx in range(14):
            chat_id = uuid4()
            chat_ids.append(chat_id)
            ts = base_time + timedelta(minutes=idx)
            session.add(
                Chat(
                    id=chat_id,
                    user_id=user_id,
                    title=f"Chat {idx}",
                    created_at=ts,
                    updated_at=ts,
                )
            )
        await session.flush()

        oldest_msg_id = uuid4()
        session.add(
            Message(
                id=oldest_msg_id,
                chat_id=chat_ids[0],
                user_id=user_id,
                role="user",
                content="Сообщение в самом старом чате",
            )
        )
        await session.flush()

        session.add(
            MessageCitation(
                message_id=oldest_msg_id,
                user_id=user_id,
                chunk_id=None,
                label="Старый источник",
                position=1,
            )
        )

    newest_chat_id = uuid4()
    async with user_db_session(user_id, app_session_maker) as session:
        ts_15 = base_time + timedelta(minutes=14)
        session.add(
            Chat(
                id=newest_chat_id,
                user_id=user_id,
                title="Chat 14",
                created_at=ts_15,
                updated_at=ts_15,
            )
        )

    async with user_db_session(user_id, app_session_maker) as session:
        remaining_chat_ids = (
            (await session.execute(select(Chat.id).order_by(Chat.created_at.asc()))).scalars().all()
        )
        assert len(remaining_chat_ids) == 14
        assert chat_ids[0] not in remaining_chat_ids
        assert list(remaining_chat_ids) == [*chat_ids[1:], newest_chat_id]

        remaining_messages = (await session.execute(select(Message))).scalars().all()
        assert remaining_messages == []
        remaining_citations = (await session.execute(select(MessageCitation))).scalars().all()
        assert remaining_citations == []


async def test_constraints_and_default_collection_uniqueness(
    app_session_maker: async_sessionmaker[AsyncSession],
) -> None:
    user_id = uuid4()
    col_id = uuid4()
    valid_file_id = uuid4()

    async with user_db_session(user_id, app_session_maker) as session:
        session.add(Collection(id=col_id, user_id=user_id, name="Личное", is_default=True))
        await session.flush()
        session.add(
            File(
                id=valid_file_id,
                user_id=user_id,
                collection_id=col_id,
                title="Valid.pdf",
                format="pdf",
                size_bytes=1024,
                status="ready",
            )
        )

    # Second default collection for the same user is rejected
    with pytest.raises(IntegrityError):
        async with user_db_session(user_id, app_session_maker) as session:
            session.add(Collection(user_id=user_id, name="Другая дефолтная", is_default=True))

    # Duplicate collection name for the same user is rejected
    with pytest.raises(IntegrityError):
        async with user_db_session(user_id, app_session_maker) as session:
            session.add(Collection(user_id=user_id, name="Личное", is_default=False))

    # File of exact 9 MB (9_437_184 bytes) is accepted
    async with user_db_session(user_id, app_session_maker) as session:
        session.add(
            File(
                user_id=user_id,
                collection_id=col_id,
                title="Exact9MB.pdf",
                format="pdf",
                size_bytes=9_437_184,
                status="ready",
            )
        )

    # File larger than 9 MB (9_437_185 bytes) is rejected
    with pytest.raises(IntegrityError):
        async with user_db_session(user_id, app_session_maker) as session:
            session.add(
                File(
                    user_id=user_id,
                    collection_id=col_id,
                    title="TooBig.pdf",
                    format="pdf",
                    size_bytes=9_437_185,
                    status="ready",
                )
            )

    # File with invalid format is rejected
    with pytest.raises(IntegrityError):
        async with user_db_session(user_id, app_session_maker) as session:
            session.add(
                File(
                    user_id=user_id,
                    collection_id=col_id,
                    title="Archive.zip",
                    format="zip",
                    size_bytes=100,
                    status="ready",
                )
            )

    # File with invalid status is rejected
    with pytest.raises(IntegrityError):
        async with user_db_session(user_id, app_session_maker) as session:
            session.add(
                File(
                    user_id=user_id,
                    collection_id=col_id,
                    title="Unknown.pdf",
                    format="pdf",
                    size_bytes=100,
                    status="deleted",
                )
            )

    # Markdown longer than 2_000_000 chars is rejected
    with pytest.raises(IntegrityError):
        async with user_db_session(user_id, app_session_maker) as session:
            session.add(
                FileContent(
                    file_id=valid_file_id,
                    user_id=user_id,
                    markdown="x" * 2_000_001,
                )
            )


async def test_cascades_on_file_and_chat_delete(
    app_session_maker: async_sessionmaker[AsyncSession],
) -> None:
    user_id = uuid4()
    ids = await _populate_full_user_graph(app_session_maker, user_id)

    # Deleting collection with existing files is restricted
    with pytest.raises(IntegrityError):
        async with user_db_session(user_id, app_session_maker) as session:
            await session.execute(delete(Collection).where(Collection.id == ids["collection_id"]))

    # Deleting file cascades to file_contents and chunks, and sets citation.chunk_id = NULL
    async with user_db_session(user_id, app_session_maker) as session:
        await session.execute(delete(File).where(File.id == ids["file_id"]))

    async with user_db_session(user_id, app_session_maker) as session:
        assert (await session.execute(select(FileContent))).scalars().all() == []
        assert (await session.execute(select(Chunk))).scalars().all() == []

        citation = (await session.execute(select(MessageCitation))).scalars().one()
        assert citation.id == ids["citation_id"]
        assert citation.chunk_id is None

    # Deleting chat cascades to messages and message_citations
    async with user_db_session(user_id, app_session_maker) as session:
        await session.execute(delete(Chat).where(Chat.id == ids["chat_id"]))

    async with user_db_session(user_id, app_session_maker) as session:
        assert (await session.execute(select(Message))).scalars().all() == []
        assert (await session.execute(select(MessageCitation))).scalars().all() == []


async def test_full_text_search_russian_and_english(
    app_session_maker: async_sessionmaker[AsyncSession],
) -> None:
    user_id = uuid4()
    col_id = uuid4()
    file_id = uuid4()
    ru_chunk_id = uuid4()
    en_chunk_id = uuid4()

    async with user_db_session(user_id, app_session_maker) as session:
        session.add(Collection(id=col_id, user_id=user_id, name="Личное", is_default=True))
        await session.flush()
        session.add(
            File(
                id=file_id,
                user_id=user_id,
                collection_id=col_id,
                title="Notes.txt",
                format="txt",
                size_bytes=512,
                status="ready",
            )
        )
        await session.flush()
        session.add_all(
            [
                Chunk(
                    id=ru_chunk_id,
                    user_id=user_id,
                    file_id=file_id,
                    position=1,
                    content="Мы заключили долгосрочный договор поставки оборудования.",
                    locator={"line": 1},
                ),
                Chunk(
                    id=en_chunk_id,
                    user_id=user_id,
                    file_id=file_id,
                    position=2,
                    content="The company signed several software maintenance contracts.",
                    locator={"line": 2},
                ),
            ]
        )

    async with user_db_session(user_id, app_session_maker) as session:
        ru_matches = (
            (
                await session.execute(
                    select(Chunk.id).where(
                        Chunk.tsv.op("@@")(func.websearch_to_tsquery("russian", "договоры"))
                    )
                )
            )
            .scalars()
            .all()
        )
        assert list(ru_matches) == [ru_chunk_id]

        en_matches = (
            (
                await session.execute(
                    select(Chunk.id).where(
                        Chunk.tsv.op("@@")(func.websearch_to_tsquery("english", "contract"))
                    )
                )
            )
            .scalars()
            .all()
        )
        assert list(en_matches) == [en_chunk_id]


async def test_llm_usage_rls_and_cross_user_message_rejection(
    app_session_maker: async_sessionmaker[AsyncSession],
) -> None:
    user_a = uuid4()
    user_b = uuid4()
    ids_a = await _populate_full_user_graph(app_session_maker, user_a)
    ids_b = await _populate_full_user_graph(app_session_maker, user_b)

    async with user_db_session(user_a, app_session_maker) as session:
        session.add(
            LLMUsage(
                user_id=user_a,
                message_id=ids_a["message_id"],
                model="test/model",
                prompt_tokens=100,
                completion_tokens=20,
                calls=1,
            )
        )

    # Without app.user_id, llm_usage is invisible
    async with app_session_maker() as session, session.begin():
        assert (await session.execute(select(LLMUsage))).scalars().all() == []

    # User B cannot see User A's llm_usage
    async with user_db_session(user_b, app_session_maker) as session:
        assert (await session.execute(select(LLMUsage))).scalars().all() == []

    # User B cannot attach User A's message_id to User B's llm_usage
    with pytest.raises(IntegrityError):
        async with user_db_session(user_b, app_session_maker) as session:
            session.add(
                LLMUsage(
                    user_id=user_b,
                    message_id=ids_a["message_id"],
                    model="test/model",
                    prompt_tokens=10,
                    completion_tokens=5,
                    calls=1,
                )
            )

    # Deleting User A's message sets llm_usage.message_id = NULL without deleting usage row
    async with user_db_session(user_a, app_session_maker) as session:
        await session.execute(delete(Message).where(Message.id == ids_a["message_id"]))
    async with user_db_session(user_a, app_session_maker) as session:
        usage = (await session.execute(select(LLMUsage))).scalars().one()
        assert usage.message_id is None
        assert ids_b["message_id"] != usage.message_id
