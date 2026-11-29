from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict


class ChatMessageSendRequest(BaseModel):
    chat_id: UUID | None = None
    text: str


class ChatListItemResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    title: str
    updated_at: datetime


class ChatListResponse(BaseModel):
    items: list[ChatListItemResponse]
    total: int
    limit: int


class CitationResponse(BaseModel):
    position: int
    chunk_id: UUID | None
    file_id: UUID | None
    label: str
    unavailable: bool


class MessageResponse(BaseModel):
    id: UUID
    role: Literal["user", "assistant"]
    content: str
    html: str = ""
    created_at: datetime
    citations: list[CitationResponse]


class ChatDetailResponse(BaseModel):
    id: UUID
    title: str
    created_at: datetime
    updated_at: datetime
    messages: list[MessageResponse]


class ChatQuotaResponse(BaseModel):
    used: int
    limit: int
    resets_at: datetime
    free_tier: bool = True
