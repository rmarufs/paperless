from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict


class FileItemResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    title: str
    format: str
    size_bytes: int
    status: str
    error_message: str | None
    replace_status: str | None
    replace_error_message: str | None
    collection_id: UUID
    created_at: datetime
    updated_at: datetime
    last_opened_at: datetime | None


class FileAcceptedResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    title: str
    format: str
    size_bytes: int
    status: str
    replace_status: str | None = None
    collection_id: UUID


class FileUpdateRequest(BaseModel):
    collection_id: UUID


class FileListResponse(BaseModel):
    items: list[FileItemResponse]
    used: int
    limit: int
