from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal
from uuid import UUID

from sqlalchemy import and_, delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.chat import Chat, Message, MessageCitation
from app.db.models.file import Chunk


@dataclass(frozen=True, slots=True)
class CitationDraft:
    chunk_id: UUID
    label: str
    position: int


@dataclass(frozen=True, slots=True)
class CitationWithFile:
    message_id: UUID
    position: int
    chunk_id: UUID | None
    file_id: UUID | None
    label: str

    @property
    def unavailable(self) -> bool:
        return self.chunk_id is None


class ChatRepository:
    async def list_by_user(
        self,
        session: AsyncSession,
        user_id: UUID,
    ) -> list[Chat]:
        stmt = (
            select(Chat)
            .where(Chat.user_id == user_id)
            .order_by(Chat.updated_at.desc(), Chat.created_at.desc(), Chat.id.desc())
        )
        result = await session.execute(stmt)
        return list(result.scalars().all())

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
            .order_by(MessageCitation.message_id.asc(), MessageCitation.position.asc())
        )
        result = await session.execute(stmt)
        return [
            CitationWithFile(
                message_id=row[0],
                position=int(row[1]),
                chunk_id=row[2],
                file_id=row[3],
                label=str(row[4]),
            )
            for row in result.all()
        ]
