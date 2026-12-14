import asyncio
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from sqlalchemy import delete, select, text, update
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.core.config import settings
from app.db.models import GuestSignup, Profile
from app.db.session import user_db_session
from app.repositories.profiles import ProfileRepository
from tests.fixtures.db import run_alembic_command

_profile_repo = ProfileRepository()


async def test_existing_profile_creation_defaults_to_non_guest(
    app_session_maker: async_sessionmaker[AsyncSession],
) -> None:
    user_id = uuid4()
    async with user_db_session(user_id, app_session_maker) as session:
        await _profile_repo.create(
            session,
            user_id,
            first_name="Ivan",
            last_name="Petrov",
            profession="Engineer",
            email="ivan@example.com",
        )

    async with user_db_session(user_id, app_session_maker) as session:
        profile = (await session.execute(select(Profile))).scalars().one()
        assert profile.is_guest is False
        assert profile.last_seen_at is None


async def test_guest_profile_with_empty_identity_fields(
    app_session_maker: async_sessionmaker[AsyncSession],
) -> None:
    user_id = uuid4()
    seen_at = datetime(2026, 12, 14, 12, 0, tzinfo=UTC)
    async with user_db_session(user_id, app_session_maker) as session:
        profile = await _profile_repo.create(
            session,
            user_id,
            first_name="",
            last_name="",
            profession="",
            email="",
            is_guest=True,
        )
        profile.last_seen_at = seen_at

    async with user_db_session(user_id, app_session_maker) as session:
        stored = (await session.execute(select(Profile))).scalars().one()
        assert stored.is_guest is True
        assert stored.email == ""
        assert stored.last_seen_at == seen_at


async def test_guest_profile_is_isolated_by_rls(
    app_session_maker: async_sessionmaker[AsyncSession],
) -> None:
    guest_id = uuid4()
    other_id = uuid4()
    async with user_db_session(guest_id, app_session_maker) as session:
        await _profile_repo.create(
            session,
            guest_id,
            first_name="",
            last_name="",
            profession="",
            email="",
            is_guest=True,
        )

    async with user_db_session(other_id, app_session_maker) as session:
        assert (await session.execute(select(Profile))).scalars().all() == []


async def test_profiles_guest_partial_index_exists(
    app_session_maker: async_sessionmaker[AsyncSession],
) -> None:
    async with app_session_maker() as session, session.begin():
        indexdef = (
            await session.execute(
                text(
                    "SELECT indexdef FROM pg_indexes "
                    "WHERE schemaname = 'app' AND indexname = 'ix_profiles_guest_last_seen'"
                )
            )
        ).scalar_one()
    assert "last_seen_at" in indexdef
    assert "WHERE is_guest" in indexdef


async def test_app_role_can_insert_select_delete_guest_signups(
    app_session_maker: async_sessionmaker[AsyncSession],
) -> None:
    async with app_session_maker() as session, session.begin():
        session.add(GuestSignup(ip_hash="hash-a"))
        session.add(GuestSignup(ip_hash="hash-a"))
        session.add(GuestSignup(ip_hash="hash-b"))

    async with app_session_maker() as session, session.begin():
        rows = (
            (await session.execute(select(GuestSignup).where(GuestSignup.ip_hash == "hash-a")))
            .scalars()
            .all()
        )
        assert len(rows) == 2
        assert all(row.created_at is not None for row in rows)

    async with app_session_maker() as session, session.begin():
        await session.execute(delete(GuestSignup).where(GuestSignup.ip_hash == "hash-a"))

    async with app_session_maker() as session, session.begin():
        remaining = (await session.execute(select(GuestSignup))).scalars().all()
        assert [row.ip_hash for row in remaining] == ["hash-b"]


async def test_app_role_cannot_update_guest_signups(
    app_session_maker: async_sessionmaker[AsyncSession],
) -> None:
    async with app_session_maker() as session, session.begin():
        session.add(GuestSignup(ip_hash="hash-a"))

    with pytest.raises(DBAPIError, match="permission denied"):
        async with app_session_maker() as session, session.begin():
            await session.execute(update(GuestSignup).values(ip_hash="tampered"))


async def test_guest_signups_rejects_empty_ip_hash(
    app_session_maker: async_sessionmaker[AsyncSession],
) -> None:
    with pytest.raises(IntegrityError):
        async with app_session_maker() as session, session.begin():
            session.add(GuestSignup(ip_hash=""))


async def test_guest_migration_downgrade_and_upgrade(migrated_test_db: None) -> None:
    _ = migrated_test_db
    profile_columns_sql = text(
        "SELECT column_name FROM information_schema.columns "
        "WHERE table_schema = 'app' AND table_name = 'profiles'"
    )
    guest_table_sql = text("SELECT to_regclass('app.guest_signups') IS NOT NULL")

    async def _inspect() -> tuple[set[str], bool]:
        owner_engine = create_async_engine(
            settings.TEST_MIGRATION_DATABASE_URL,
            poolclass=NullPool,
        )
        try:
            async with owner_engine.connect() as conn:
                columns = set((await conn.execute(profile_columns_sql)).scalars().all())
                has_table = bool((await conn.execute(guest_table_sql)).scalar_one())
        finally:
            await owner_engine.dispose()
        return columns, has_table

    try:
        await asyncio.to_thread(run_alembic_command, "downgrade", "0011_citation_highlight_span")
        columns, has_table = await _inspect()
        assert "is_guest" not in columns
        assert "last_seen_at" not in columns
        assert has_table is False
    finally:
        await asyncio.to_thread(run_alembic_command, "upgrade", "head")

    columns, has_table = await _inspect()
    assert {"is_guest", "last_seen_at"} <= columns
    assert has_table is True
