from typing import Literal

from pydantic import BaseModel


class HealthResponse(BaseModel):
    status: Literal["ok", "error"]
    database: Literal["ok", "unavailable"]


class HealthzResponse(BaseModel):
    status: Literal["ok", "error"]
