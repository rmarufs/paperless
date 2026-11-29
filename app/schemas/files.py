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
    last_opened_from: str | None = None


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


class RecentFileItemResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    title: str
    format: str
    size_bytes: int
    status: str
    replace_status: str | None = None
    collection_id: UUID
    collection_name: str
    collection_is_default: bool = False
    created_at: datetime
    last_opened_at: datetime | None = None
    last_opened_from: str | None = None


class RecentFileListResponse(BaseModel):
    items: list[RecentFileItemResponse]


class FileContentPartResponse(BaseModel):
    part: int
    total_parts: int
    html: str
    page_from: int | None = None
    page_to: int | None = None
