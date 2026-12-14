from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, Field


class TableMatchedSpan(BaseModel):
    chunk_id: UUID
    hl_start: int
    hl_end: int


class SearchHit(BaseModel):
    chunk_id: UUID
    file_id: UUID
    file_title: str
    file_format: str
    content: str
    locator: dict[str, Any]
    rank: float
    label: str
    hl_start: int | None = None
    hl_end: int | None = None
    sibling_spans: list[TableMatchedSpan] = Field(default_factory=list)


class SearchResult(BaseModel):
    hits: list[SearchHit] = Field(default_factory=list)
    total_found: int = 0
    shown: int = 0
    mode: Literal["hybrid", "relaxed_or", "relaxed_fuzzy", "none"] = "none"


class TableColumnHint(BaseModel):
    value: str
    count: int


class TableStructureSummary(BaseModel):
    sheet: str | None = None
    caption: str | None = None
    columns: list[str] = Field(default_factory=list)
    row_count: int = 0
    transposed: bool = False
    header_rows: int = 1
    sample_rows: list[dict[str, Any]] = Field(default_factory=list)
    column_hints: dict[str, list[TableColumnHint]] = Field(default_factory=dict)


class FileStructureItem(BaseModel):
    file_id: UUID
    title: str
    format: str
    kind: Literal["tabular", "document"] = "document"
    page_count: int = 1
    headings: list[str] = Field(default_factory=list)
    tables: list[TableStructureSummary] = Field(default_factory=list)


class FileStructureResponse(BaseModel):
    files: list[FileStructureItem] = Field(default_factory=list)
    total_files: int = 0
    shown_files: int = 0
    note: str | None = None


TableFilterOp = Literal[
    "eq",
    "neq",
    "contains",
    "not_contains",
    "is_empty",
    "not_empty",
    "in",
    "gt",
    "gte",
    "lt",
    "lte",
]


class TableFilter(BaseModel):
    column: str
    op: TableFilterOp = "contains"
    value: str | int | float | None = None
    values: list[str | int | float] | None = None


class TableQueryRow(BaseModel):
    row_num: int
    sheet: str | None = None
    values: dict[str, str] = Field(default_factory=dict)
    chunk_id: UUID | None = None
    file_id: UUID
    file_title: str
    file_format: str
    locator: dict[str, Any] = Field(default_factory=dict)
    label: str = ""
    char_start: int | None = None
    char_end: int | None = None


class TableQueryResult(BaseModel):
    file_id: UUID | None = None
    file_title: str = ""
    sheet: str | None = None
    available_sheets: list[str] = Field(default_factory=list)
    columns: list[str] = Field(default_factory=list)
    total_rows_in_table: int = 0
    total_matched: int = 0
    shown: int = 0
    offset: int = 0
    rows: list[TableQueryRow] = Field(default_factory=list)
    all_matched_spans: list[TableMatchedSpan] = Field(default_factory=list)
    matched_filters: list[str] = Field(default_factory=list)
    hints: list[str] = Field(default_factory=list)
    error: str | None = None
