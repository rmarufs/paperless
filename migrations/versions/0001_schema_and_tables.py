"""Create pg_trgm extension, app schema, tables, constraints, and indexes.

Revision ID: 0001_schema_and_tables
Revises:
Create Date: 2026-11-29 18:50:00

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0001_schema_and_tables"
down_revision: str | Sequence[str] | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm")
    op.execute("CREATE SCHEMA IF NOT EXISTS app")

    op.create_table(
        "profiles",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("first_name", sa.Text(), nullable=False),
        sa.Column("last_name", sa.Text(), nullable=False),
        sa.Column("profession", sa.Text(), nullable=False),
        sa.Column("email", sa.Text(), nullable=False),
        sa.Column(
            "language",
            sa.Text(),
            server_default=sa.text("'ru'"),
            nullable=False,
        ),
        sa.Column(
            "theme",
            sa.Text(),
            server_default=sa.text("'system'"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.CheckConstraint("language IN ('ru', 'en')", name="ck_profiles_language"),
        sa.CheckConstraint(
            "theme IN ('light', 'dark', 'system')",
            name="ck_profiles_theme",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_profiles"),
        schema="app",
    )

    op.create_table(
        "collections",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column(
            "is_default",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name="pk_collections"),
        sa.UniqueConstraint("user_id", "name", name="uq_collections_user_id_name"),
        schema="app",
    )
    op.create_index(
        "ix_collections_user_id",
        "collections",
        ["user_id"],
        unique=False,
        schema="app",
    )
    op.create_index(
        "ix_collections_user_id_default",
        "collections",
        ["user_id"],
        unique=True,
        schema="app",
        postgresql_where=sa.text("is_default = true"),
    )

    op.create_table(
        "files",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("collection_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("format", sa.Text(), nullable=False),
        sa.Column("size_bytes", sa.Integer(), nullable=False),
        sa.Column(
            "status",
            sa.Text(),
            server_default=sa.text("'processing'"),
            nullable=False,
        ),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("last_opened_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.CheckConstraint(
            "format IN ('pdf', 'doc', 'docx', 'txt', 'xls', 'xlsx', 'csv')",
            name="ck_files_format",
        ),
        sa.CheckConstraint(
            "size_bytes >= 1 AND size_bytes <= 5242880",
            name="ck_files_size_bytes",
        ),
        sa.CheckConstraint(
            "status IN ('processing', 'ready', 'error')",
            name="ck_files_status",
        ),
        sa.ForeignKeyConstraint(
            ["collection_id"],
            ["app.collections.id"],
            name="fk_files_collection_id",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_files"),
        schema="app",
    )
    op.create_index("ix_files_user_id", "files", ["user_id"], unique=False, schema="app")
    op.create_index(
        "ix_files_user_id_collection_id",
        "files",
        ["user_id", "collection_id"],
        unique=False,
        schema="app",
    )
    op.create_index(
        "ix_files_title_trgm",
        "files",
        ["title"],
        unique=False,
        schema="app",
        postgresql_using="gin",
        postgresql_ops={"title": "gin_trgm_ops"},
    )

    op.create_table(
        "file_contents",
        sa.Column("file_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("markdown", sa.Text(), nullable=False),
        sa.Column(
            "outline",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.CheckConstraint(
            "char_length(markdown) <= 2000000",
            name="ck_file_contents_markdown_length",
        ),
        sa.ForeignKeyConstraint(
            ["file_id"],
            ["app.files.id"],
            name="fk_file_contents_file_id",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("file_id", name="pk_file_contents"),
        schema="app",
    )
    op.create_index(
        "ix_file_contents_user_id",
        "file_contents",
        ["user_id"],
        unique=False,
        schema="app",
    )

    op.create_table(
        "chunks",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("file_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column(
            "locator",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "tsv",
            postgresql.TSVECTOR(),
            sa.Computed(
                "to_tsvector('russian', coalesce(content, '')) || "
                "to_tsvector('english', coalesce(content, '')) || "
                "to_tsvector('simple', coalesce(content, ''))",
                persisted=True,
            ),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["file_id"],
            ["app.files.id"],
            name="fk_chunks_file_id",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_chunks"),
        schema="app",
    )
    op.create_index("ix_chunks_user_id", "chunks", ["user_id"], unique=False, schema="app")
    op.create_index("ix_chunks_file_id", "chunks", ["file_id"], unique=False, schema="app")
    op.create_index(
        "ix_chunks_tsv",
        "chunks",
        ["tsv"],
        unique=False,
        schema="app",
        postgresql_using="gin",
    )

    op.create_table(
        "chats",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name="pk_chats"),
        schema="app",
    )
    op.create_index("ix_chats_user_id", "chats", ["user_id"], unique=False, schema="app")
    op.create_index(
        "ix_chats_user_id_created_at",
        "chats",
        ["user_id", "created_at"],
        unique=False,
        schema="app",
    )

    op.create_table(
        "messages",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("chat_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("role", sa.Text(), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.CheckConstraint("role IN ('user', 'assistant')", name="ck_messages_role"),
        sa.ForeignKeyConstraint(
            ["chat_id"],
            ["app.chats.id"],
            name="fk_messages_chat_id",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_messages"),
        schema="app",
    )
    op.create_index(
        "ix_messages_user_id",
        "messages",
        ["user_id"],
        unique=False,
        schema="app",
    )
    op.create_index(
        "ix_messages_chat_id_created_at",
        "messages",
        ["chat_id", "created_at"],
        unique=False,
        schema="app",
    )

    op.create_table(
        "message_citations",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("message_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("chunk_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("label", sa.Text(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["chunk_id"],
            ["app.chunks.id"],
            name="fk_message_citations_chunk_id",
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["message_id"],
            ["app.messages.id"],
            name="fk_message_citations_message_id",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_message_citations"),
        schema="app",
    )
    op.create_index(
        "ix_message_citations_user_id",
        "message_citations",
        ["user_id"],
        unique=False,
        schema="app",
    )


def downgrade() -> None:
    op.drop_index("ix_message_citations_user_id", table_name="message_citations", schema="app")
    op.drop_table("message_citations", schema="app")

    op.drop_index("ix_messages_chat_id_created_at", table_name="messages", schema="app")
    op.drop_index("ix_messages_user_id", table_name="messages", schema="app")
    op.drop_table("messages", schema="app")

    op.drop_index("ix_chats_user_id_created_at", table_name="chats", schema="app")
    op.drop_index("ix_chats_user_id", table_name="chats", schema="app")
    op.drop_table("chats", schema="app")

    op.drop_index("ix_chunks_tsv", table_name="chunks", schema="app")
    op.drop_index("ix_chunks_file_id", table_name="chunks", schema="app")
    op.drop_index("ix_chunks_user_id", table_name="chunks", schema="app")
    op.drop_table("chunks", schema="app")

    op.drop_index("ix_file_contents_user_id", table_name="file_contents", schema="app")
    op.drop_table("file_contents", schema="app")

    op.drop_index("ix_files_title_trgm", table_name="files", schema="app")
    op.drop_index("ix_files_user_id_collection_id", table_name="files", schema="app")
    op.drop_index("ix_files_user_id", table_name="files", schema="app")
    op.drop_table("files", schema="app")

    op.drop_index("ix_collections_user_id_default", table_name="collections", schema="app")
    op.drop_index("ix_collections_user_id", table_name="collections", schema="app")
    op.drop_table("collections", schema="app")

    op.drop_table("profiles", schema="app")

    op.execute("DROP SCHEMA IF EXISTS app")
    op.execute("DROP EXTENSION IF EXISTS pg_trgm")
