from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.models.base import APP_SCHEMA, Base


class Chat(Base):
    __tablename__ = "chats"
    __table_args__ = (
        UniqueConstraint("id", "user_id", name="uq_chats_id_user_id"),
        Index("ix_chats_user_id", "user_id"),
        Index("ix_chats_user_id_created_at", "user_id", "created_at"),
        {"schema": APP_SCHEMA},
    )

    id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        primary_key=True,
        default=uuid4,
        server_default=text("gen_random_uuid()"),
    )
    user_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    title: Mapped[str] = mapped_column(Text, nullable=False)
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


class Message(Base):
    __tablename__ = "messages"
    __table_args__ = (
        UniqueConstraint("id", "user_id", name="uq_messages_id_user_id"),
        ForeignKeyConstraint(
            ["chat_id", "user_id"],
            [f"{APP_SCHEMA}.chats.id", f"{APP_SCHEMA}.chats.user_id"],
            name="fk_messages_chat_id_user_id",
            ondelete="CASCADE",
        ),
        CheckConstraint("role IN ('user', 'assistant')", name="ck_messages_role"),
        Index("ix_messages_user_id", "user_id"),
        Index("ix_messages_chat_id_created_at", "chat_id", "created_at"),
        {"schema": APP_SCHEMA},
    )

    id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        primary_key=True,
        default=uuid4,
        server_default=text("gen_random_uuid()"),
    )
    chat_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    user_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    role: Mapped[str] = mapped_column(Text, nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )


class MessageCitation(Base):
    __tablename__ = "message_citations"
    __table_args__ = (
        ForeignKeyConstraint(
            ["message_id", "user_id"],
            [f"{APP_SCHEMA}.messages.id", f"{APP_SCHEMA}.messages.user_id"],
            name="fk_message_citations_message_id_user_id",
            ondelete="CASCADE",
        ),
        CheckConstraint(
            "(hl_start IS NULL AND hl_end IS NULL) OR "
            "(hl_start IS NOT NULL AND hl_end IS NOT NULL AND hl_start >= 0 AND hl_end > hl_start)",
            name="ck_message_citations_hl_span",
        ),
        Index("ix_message_citations_user_id", "user_id"),
        {"schema": APP_SCHEMA},
    )

    id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        primary_key=True,
        default=uuid4,
        server_default=text("gen_random_uuid()"),
    )
    message_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    user_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    chunk_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey(f"{APP_SCHEMA}.chunks.id", ondelete="SET NULL"),
        nullable=True,
    )
    label: Mapped[str] = mapped_column(Text, nullable=False)
    position: Mapped[int] = mapped_column(Integer, nullable=False)
    hl_start: Mapped[int | None] = mapped_column(Integer, nullable=True)
    hl_end: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )


class LLMUsage(Base):
    __tablename__ = "llm_usage"
    __table_args__ = (
        CheckConstraint("prompt_tokens >= 0", name="ck_llm_usage_prompt_tokens"),
        CheckConstraint("completion_tokens >= 0", name="ck_llm_usage_completion_tokens"),
        CheckConstraint("calls >= 1", name="ck_llm_usage_calls"),
        Index("ix_llm_usage_user_id_created_at", "user_id", "created_at"),
        {"schema": APP_SCHEMA},
    )

    id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        primary_key=True,
        default=uuid4,
        server_default=text("gen_random_uuid()"),
    )
    user_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    message_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey(f"{APP_SCHEMA}.messages.id", ondelete="SET NULL"),
        nullable=True,
    )
    model: Mapped[str] = mapped_column(Text, nullable=False)
    prompt_tokens: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default=text("0"),
    )
    completion_tokens: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default=text("0"),
    )
    calls: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=1,
        server_default=text("1"),
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
