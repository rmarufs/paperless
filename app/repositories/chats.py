from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Literal
from uuid import UUID

from sqlalchemy import and_, delete, func, select, update
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.chat import Chat, Message, MessageCitation
from app.db.models.file import Chunk, File


@dataclass(frozen=True, slots=True)
class CitationDraft:
    chunk_id: UUID
    label: str
    position: int
    hl_start: int | None = None
    hl_end: int | None = None


@dataclass(frozen=True, slots=True)
class CitationWithFile:
    message_id: UUID
    position: int
    chunk_id: UUID | None
    file_id: UUID | None
    label: str
    hl_start: int | None = None
    hl_end: int | None = None

    @property
    def unavailable(self) -> bool:
        return self.chunk_id is None


@dataclass(frozen=True, slots=True)
class MessageFileCitation:
    chunk_id: UUID
    chunk_locator: dict[str, Any]
    hl_start: int | None
    hl_end: int | None
    position: int


@dataclass(frozen=True, slots=True)
class ChatCitationSummary:
    sources_count: int
    formats: list[str]
    preview: str = ""


class ChatRepository:
    async def count_by_user(
        self,
        session: AsyncSession,
        user_id: UUID,
    ) -> int:
        stmt = select(func.count(Chat.id)).where(Chat.user_id == user_id)
        result = await session.execute(stmt)
        return int(result.scalar_one())

    async def list_by_user(
        self,
        session: AsyncSession,
        user_id: UUID,
        *,
        collection_id: UUID | None = None,
    ) -> list[Chat]:
        stmt = select(Chat).where(Chat.user_id == user_id)
        if collection_id is not None:
            has_collection_source = (
                select(MessageCitation.id)
                .join(
                    Message,
                    and_(
                        Message.id == MessageCitation.message_id,
                        Message.user_id == user_id,
                    ),
                )
                .join(
                    Chunk,
                    and_(
                        Chunk.id == MessageCitation.chunk_id,
                        Chunk.user_id == user_id,
                    ),
                )
                .join(
                    File,
                    and_(
                        File.id == Chunk.file_id,
                        File.user_id == user_id,
                    ),
                )
                .where(
                    MessageCitation.user_id == user_id,
                    Message.chat_id == Chat.id,
                    File.collection_id == collection_id,
                )
                .exists()
            )
            stmt = stmt.where(has_collection_source)
        stmt = stmt.order_by(Chat.updated_at.desc(), Chat.created_at.desc(), Chat.id.desc())
        result = await session.execute(stmt)
        return list(result.scalars().all())

    async def list_citation_summaries(
        self,
        session: AsyncSession,
        user_id: UUID,
        chat_ids: Sequence[UUID],
    ) -> dict[UUID, ChatCitationSummary]:
        if not chat_ids:
            return {}
        stmt = (
            select(
                Message.chat_id,
                Chunk.file_id,
                File.format,
                MessageCitation.label,
            )
            .join(
                Message,
                and_(
                    Message.id == MessageCitation.message_id,
                    Message.user_id == user_id,
                ),
            )
            .outerjoin(
                Chunk,
                and_(
                    Chunk.id == MessageCitation.chunk_id,
                    Chunk.user_id == user_id,
                ),
            )
            .outerjoin(
                File,
                and_(
                    File.id == Chunk.file_id,
                    File.user_id == user_id,
                ),
            )
            .where(
                MessageCitation.user_id == user_id,
                Message.chat_id.in_(list(chat_ids)),
            )
            .order_by(
                Message.chat_id.asc(),
                Message.created_at.asc(),
                MessageCitation.position.asc(),
            )
        )
        result = await session.execute(stmt)
        seen_sources: dict[UUID, set[str]] = {}
        formats_by_chat: dict[UUID, list[str]] = {}
        seen_formats: dict[UUID, set[str]] = {}
        for chat_id, file_id, file_fmt, label in result.all():
            source_key = (
                f"f:{file_id}"
                if file_id is not None
                else f"u:{str(label).split(', ', 1)[0].strip()}"
            )
            seen_sources.setdefault(chat_id, set()).add(source_key)
            if file_fmt is not None:
                fmt_str = str(file_fmt).lower()
                chat_seen_fmts = seen_formats.setdefault(chat_id, set())
                if fmt_str not in chat_seen_fmts:
                    chat_seen_fmts.add(fmt_str)
                    formats_by_chat.setdefault(chat_id, []).append(fmt_str)

        return {
            cid: ChatCitationSummary(
                sources_count=len(seen_sources.get(cid, set())),
                formats=formats_by_chat.get(cid, []),
            )
            for cid in chat_ids
        }

    async def list_last_assistant_contents(
        self,
        session: AsyncSession,
        user_id: UUID,
        chat_ids: Sequence[UUID],
    ) -> dict[UUID, str]:
        if not chat_ids:
            return {}
        stmt = (
            select(Message.chat_id, Message.content)
            .ext(distinct_on(Message.chat_id))
            .where(
                Message.user_id == user_id,
                Message.role == "assistant",
                Message.chat_id.in_(list(chat_ids)),
            )
            .order_by(
                Message.chat_id.asc(),
                Message.created_at.desc(),
                Message.id.desc(),
            )
        )
        result = await session.execute(stmt)
        return {chat_id: str(content or "") for chat_id, content in result.all()}

    async def get_by_id(
        self,
        session: AsyncSession,
        user_id: UUID,
        chat_id: UUID,
    ) -> Chat | None:
        stmt = select(Chat).where(
            Chat.user_id == user_id,
            Chat.id == chat_id,
        )
        result = await session.execute(stmt)
        return result.scalar_one_or_none()

    async def create(
        self,
        session: AsyncSession,
        user_id: UUID,
        *,
        title: str,
    ) -> Chat:
        chat = Chat(user_id=user_id, title=title)
        session.add(chat)
        await session.flush()
        await session.refresh(chat)
        return chat

    async def touch_updated_at(
        self,
        session: AsyncSession,
        user_id: UUID,
        chat_id: UUID,
    ) -> None:
        stmt = (
            update(Chat)
            .where(Chat.user_id == user_id, Chat.id == chat_id)
            .values(updated_at=func.now())
        )
        await session.execute(stmt)

    async def update_title(
        self,
        session: AsyncSession,
        user_id: UUID,
        chat_id: UUID,
        *,
        title: str,
    ) -> Chat | None:
        # Preserve updated_at explicitly so SQLAlchemy's onupdate=func.now() does not fire.
        stmt = (
            update(Chat)
            .where(Chat.user_id == user_id, Chat.id == chat_id)
            .values(title=title, updated_at=Chat.updated_at)
            .returning(Chat)
        )
        result = await session.execute(stmt)
        return result.scalar_one_or_none()

    async def delete_by_id(
        self,
        session: AsyncSession,
        user_id: UUID,
        chat_id: UUID,
    ) -> bool:
        stmt = delete(Chat).where(Chat.user_id == user_id, Chat.id == chat_id).returning(Chat.id)
        result = await session.execute(stmt)
        return result.scalar_one_or_none() is not None

    async def list_messages(
        self,
        session: AsyncSession,
        user_id: UUID,
        chat_id: UUID,
    ) -> list[Message]:
        stmt = (
            select(Message)
            .where(
                Message.user_id == user_id,
                Message.chat_id == chat_id,
            )
            .order_by(Message.created_at.asc(), Message.id.asc())
        )
        result = await session.execute(stmt)
        return list(result.scalars().all())

    async def list_recent_messages(
        self,
        session: AsyncSession,
        user_id: UUID,
        chat_id: UUID,
        *,
        limit: int = 6,
    ) -> list[Message]:
        stmt = (
            select(Message)
            .where(
                Message.user_id == user_id,
                Message.chat_id == chat_id,
            )
            .order_by(Message.created_at.desc(), Message.id.desc())
            .limit(limit)
        )
        result = await session.execute(stmt)
        newest_first = list(result.scalars().all())
        newest_first.reverse()
        return newest_first

    async def create_message(
        self,
        session: AsyncSession,
        user_id: UUID,
        chat_id: UUID,
        *,
        role: Literal["user", "assistant"],
        content: str,
    ) -> Message:
        msg = Message(
            chat_id=chat_id,
            user_id=user_id,
            role=role,
            content=content,
        )
        session.add(msg)
        await session.flush()
        await session.refresh(msg)
        return msg

    async def delete_message_by_id(
        self,
        session: AsyncSession,
        user_id: UUID,
        message_id: UUID,
    ) -> bool:
        stmt = (
            delete(Message)
            .where(Message.user_id == user_id, Message.id == message_id)
            .returning(Message.id)
        )
        result = await session.execute(stmt)
        return result.scalar_one_or_none() is not None

    async def count_messages_in_chat(
        self,
        session: AsyncSession,
        user_id: UUID,
        chat_id: UUID,
    ) -> int:
        stmt = select(func.count(Message.id)).where(
            Message.user_id == user_id,
            Message.chat_id == chat_id,
        )
        result = await session.execute(stmt)
        return int(result.scalar_one())

    async def create_citations(
        self,
        session: AsyncSession,
        user_id: UUID,
        message_id: UUID,
        drafts: Sequence[CitationDraft],
    ) -> list[MessageCitation]:
        if not drafts:
            return []
        rows = [
            MessageCitation(
                message_id=message_id,
                user_id=user_id,
                chunk_id=d.chunk_id,
                label=d.label,
                position=d.position,
                hl_start=d.hl_start,
                hl_end=d.hl_end,
            )
            for d in drafts
        ]
        session.add_all(rows)
        await session.flush()
        return rows

    async def list_citations_for_messages(
        self,
        session: AsyncSession,
        user_id: UUID,
        message_ids: Sequence[UUID],
    ) -> list[CitationWithFile]:
        if not message_ids:
            return []
        stmt = (
            select(
                MessageCitation.message_id,
                MessageCitation.position,
                MessageCitation.chunk_id,
                Chunk.file_id,
                MessageCitation.label,
                MessageCitation.hl_start,
                MessageCitation.hl_end,
            )
            .outerjoin(
                Chunk,
                and_(
                    Chunk.id == MessageCitation.chunk_id,
                    Chunk.user_id == MessageCitation.user_id,
                ),
            )
            .where(
                MessageCitation.user_id == user_id,
                MessageCitation.message_id.in_(list(message_ids)),
            )
            .order_by(
                MessageCitation.message_id.asc(),
                MessageCitation.position.asc(),
                MessageCitation.hl_start.asc().nulls_first(),
                MessageCitation.id.asc(),
            )
        )
        result = await session.execute(stmt)
        return [
            CitationWithFile(
                message_id=row[0],
                position=int(row[1]),
                chunk_id=row[2],
                file_id=row[3],
                label=str(row[4]),
                hl_start=row[5],
                hl_end=row[6],
            )
            for row in result.all()
        ]

    async def list_citations_for_message_and_file(
        self,
        session: AsyncSession,
        user_id: UUID,
        message_id: UUID,
        file_id: UUID,
    ) -> list[MessageFileCitation]:
        stmt = (
            select(
                MessageCitation.chunk_id,
                Chunk.locator,
                MessageCitation.hl_start,
                MessageCitation.hl_end,
                MessageCitation.position,
            )
            .join(
                Chunk,
                and_(
                    Chunk.id == MessageCitation.chunk_id,
                    Chunk.user_id == user_id,
                ),
            )
            .where(
                MessageCitation.user_id == user_id,
                MessageCitation.message_id == message_id,
                Chunk.file_id == file_id,
            )
            .order_by(
                MessageCitation.position.asc(),
                MessageCitation.hl_start.asc().nulls_first(),
                MessageCitation.id.asc(),
            )
        )
        result = await session.execute(stmt)
        return [
            MessageFileCitation(
                chunk_id=row[0],
                chunk_locator=row[1] if isinstance(row[1], dict) else {},
                hl_start=row[2],
                hl_end=row[3],
                position=int(row[4]),
            )
            for row in result.all()
            if row[0] is not None
        ]

    async def remap_citations_for_chunks(
        self,
        session: AsyncSession,
        user_id: UUID,
        old_to_new: dict[UUID, UUID],
    ) -> int:
        if not old_to_new:
            return 0
        updated_total = 0
        for old_id, new_id in old_to_new.items():
            if old_id == new_id:
                continue
            stmt = (
                update(MessageCitation)
                .where(
                    MessageCitation.user_id == user_id,
                    MessageCitation.chunk_id == old_id,
                )
                .values(chunk_id=new_id)
                .returning(MessageCitation.id)
            )
            res = await session.execute(stmt)
            updated_total += len(res.all())
        return updated_total
