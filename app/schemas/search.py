from typing import Any
from uuid import UUID

from pydantic import BaseModel


class SearchHit(BaseModel):
    chunk_id: UUID
    file_id: UUID
    file_title: str
    file_format: str
    content: str
    locator: dict[str, Any]
    rank: float
    label: str
