from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict


class CollectionCreateRequest(BaseModel):
    name: str


class CollectionUpdateRequest(BaseModel):
    name: str


class CollectionItemResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    name: str
    is_default: bool
    file_count: int
    created_at: datetime


class CollectionListResponse(BaseModel):
    items: list[CollectionItemResponse]
    total: int
    limit: int
