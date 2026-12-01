from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Computed,
    DateTime,
    ForeignKeyConstraint,
    Index,
    Integer,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, TSVECTOR
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.config import settings
from app.db.models.base import APP_SCHEMA, Base


class Collection(Base):
    __tablename__ = "collections"
    __table_args__ = (
        UniqueConstraint("id", "user_id", name="uq_collections_id_user_id"),
        UniqueConstraint("user_id", "name", name="uq_collections_user_id_name"),
        Index("ix_collections_user_id", "user_id"),
        Index(
            "ix_collections_user_id_default",
            "user_id",
            unique=True,
            postgresql_where=text("is_default = true"),
        ),
        {"schema": APP_SCHEMA},
    )

    id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        primary_key=True,
        default=uuid4,
        server_default=text("gen_random_uuid()"),
    )
    user_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    is_default: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default=text("false"),
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )


class File(Base):
    __tablename__ = "files"
    __table_args__ = (
        UniqueConstraint("id", "user_id", name="uq_files_id_user_id"),
        ForeignKeyConstraint(
            ["collection_id", "user_id"],
            [f"{APP_SCHEMA}.collections.id", f"{APP_SCHEMA}.collections.user_id"],
            name="fk_files_collection_id_user_id",
            ondelete="RESTRICT",
        ),
        CheckConstraint(
            "format IN ('pdf', 'doc', 'docx', 'txt', 'xls', 'xlsx', 'csv')",
            name="ck_files_format",
        ),
        CheckConstraint(
            f"size_bytes >= 1 AND size_bytes <= {settings.MAX_FILE_SIZE_BYTES}",
            name="ck_files_size_bytes",
        ),
        CheckConstraint(
            "status IN ('processing', 'ready', 'error')",
            name="ck_files_status",
        ),
        CheckConstraint(
            "replace_status IS NULL OR replace_status IN ('processing', 'error')",
            name="ck_files_replace_status",
        ),
        CheckConstraint(
            "last_opened_from IS NULL OR last_opened_from IN ('files', 'chat')",
            name="ck_files_last_opened_from",
        ),
        Index("ix_files_user_id", "user_id"),
        Index("ix_files_user_id_collection_id", "user_id", "collection_id"),
        Index(
            "ix_files_title_trgm",
            "title",
            postgresql_using="gin",
            postgresql_ops={"title": "gin_trgm_ops"},
        ),
        {"schema": APP_SCHEMA},
    )

    id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        primary_key=True,
        default=uuid4,
        server_default=text("gen_random_uuid()"),
    )
    user_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    collection_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    title: Mapped[str] = mapped_column(Text, nullable=False)
    format: Mapped[str] = mapped_column(Text, nullable=False)
    size_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        default="processing",
        server_default=text("'processing'"),
    )
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    replace_status: Mapped[str | None] = mapped_column(Text, nullable=True)
    replace_error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    last_opened_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    last_opened_from: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )


class FileContent(Base):
    __tablename__ = "file_contents"
    __table_args__ = (
        ForeignKeyConstraint(
            ["file_id", "user_id"],
            [f"{APP_SCHEMA}.files.id", f"{APP_SCHEMA}.files.user_id"],
            name="fk_file_contents_file_id_user_id",
            ondelete="CASCADE",
        ),
        CheckConstraint(
            "char_length(markdown) <= 2000000",
            name="ck_file_contents_markdown_length",
        ),
        Index("ix_file_contents_user_id", "user_id"),
        {"schema": APP_SCHEMA},
    )

    file_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        primary_key=True,
    )
    user_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    markdown: Mapped[str] = mapped_column(Text, nullable=False)
    outline: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB,
        nullable=False,
        default=list,
        server_default=text("'[]'::jsonb"),
    )
    structure: Mapped[dict[str, Any]] = mapped_column(
        JSONB,
        nullable=False,
        default=dict,
        server_default=text("'{}'::jsonb"),
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )


class Chunk(Base):
    __tablename__ = "chunks"
    __table_args__ = (
        ForeignKeyConstraint(
            ["file_id", "user_id"],
            [f"{APP_SCHEMA}.files.id", f"{APP_SCHEMA}.files.user_id"],
            name="fk_chunks_file_id_user_id",
            ondelete="CASCADE",
        ),
        Index("ix_chunks_user_id", "user_id"),
        Index("ix_chunks_file_id", "file_id"),
        Index("ix_chunks_tsv", "tsv", postgresql_using="gin"),
        Index(
            "ix_chunks_normalized_content_trgm",
            "normalized_content",
            postgresql_using="gin",
            postgresql_ops={"normalized_content": "gin_trgm_ops"},
        ),
        {"schema": APP_SCHEMA},
    )

    id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        primary_key=True,
        default=uuid4,
        server_default=text("gen_random_uuid()"),
    )
    user_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    file_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    position: Mapped[int] = mapped_column(Integer, nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    normalized_content: Mapped[str] = mapped_column(
        Text,
        Computed(
            "app.normalize_search_text(coalesce(content, ''))",
            persisted=True,
        ),
        nullable=False,
    )
    locator: Mapped[dict[str, Any]] = mapped_column(
        JSONB,
        nullable=False,
        default=dict,
        server_default=text("'{}'::jsonb"),
    )
    tsv: Mapped[Any] = mapped_column(
        TSVECTOR,
        Computed(
            "to_tsvector('russian', coalesce(content, '')) || "
            "to_tsvector('english', coalesce(content, '')) || "
            "to_tsvector('simple', app.normalize_search_text(coalesce(content, '')))",
            persisted=True,
        ),
        nullable=False,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
