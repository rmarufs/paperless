from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Literal, TypedDict

from app.core.config import settings
from app.core.i18n import DEFAULT_LANG, t

DocumentFormat = Literal["pdf", "doc", "docx", "txt", "xls", "xlsx", "csv"]

SUPPORTED_FORMATS: frozenset[str] = frozenset({"pdf", "doc", "docx", "txt", "xls", "xlsx", "csv"})

MAX_FILE_SIZE_BYTES: int = settings.MAX_FILE_SIZE_BYTES  # 9 MB (9 437 184 bytes)
MAX_ZIP_UNCOMPRESSED_BYTES = 100 * 1024 * 1024  # 100 MB ZIP-bomb guard
MAX_MARKDOWN_CHARS = 2_000_000
DOC_PARSE_TIMEOUT_SECONDS = 30

# Document content marker required by product specification (always Russian).
IMAGE_MARKER = "*Изображение*"


class IngestionErrorCode(StrEnum):
    UNSUPPORTED_FORMAT = "unsupported_format"
    FILE_TOO_LARGE = "file_too_large"
    TOO_MUCH_TEXT = "too_much_text"
    NO_TEXT = "no_text"
    CORRUPTED = "corrupted"
    PARSE_TIMEOUT = "parse_timeout"


class IngestionError(Exception):
    def __init__(self, code: IngestionErrorCode, detail: str = "") -> None:
        super().__init__(detail or str(code))
        self.code = code
        self.detail = detail

    @property
    def i18n_key(self) -> str:
        return f"ingestion.error.{self.code.value}"

    def user_message(self, lang: str = DEFAULT_LANG) -> str:
        return t(self.i18n_key, lang)


def get_ingestion_error_message(code: IngestionErrorCode, lang: str = DEFAULT_LANG) -> str:
    return t(f"ingestion.error.{code.value}", lang)


class OutlineItem(TypedDict):
    level: int
    title: str
    char_start: int


@dataclass(frozen=True, slots=True)
class TableRowMeta:
    row_num: int  # 1-based original row number (Excel row, CSV line, or transposed record index)
    char_start: int
    char_end: int
    values: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class TableMeta:
    kind: Literal["sheet", "csv"]
    sheet_name: str | None
    section_heading: str | None  # e.g. "## Лист: Продажи" for sheets
    header_line: str
    separator_line: str
    col_start: int  # 1-based column index
    col_end: int  # 1-based column index
    header_row_num: int  # 1-based original row number of header
    section_char_start: int
    header_char_end: int
    data_rows: tuple[TableRowMeta, ...]
    headers: tuple[str, ...] = ()
    caption: str | None = None
    transposed: bool = False
    orig_row_start: int = 1
    orig_row_end: int = 1


@dataclass(frozen=True, slots=True)
class ParsedDocument:
    markdown: str
    outline: list[OutlineItem]
    format: DocumentFormat
    page_count: int
    tables: tuple[TableMeta, ...] = ()
    structure: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class ChunkDraft:
    position: int
    content: str
    locator: dict[str, Any]
