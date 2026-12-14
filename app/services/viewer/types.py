from dataclasses import dataclass

from app.db.models.file import File

LONG_DOCUMENT_THRESHOLD = 200_000
TARGET_PART_CHARS = 100_000
MAX_HIGHLIGHT_FRAGMENTS = 200

_SHEET_HEADING_PREFIX = "Лист: "


class ViewerNotFoundError(Exception):
    pass


class ViewerFileNotReadyError(Exception):
    pass


@dataclass(frozen=True, slots=True)
class HighlightSpan:
    index: int
    char_start: int
    char_end: int


@dataclass(frozen=True, slots=True)
class DocumentPart:
    index: int
    char_start: int
    char_end: int
    page_from: int | None
    page_to: int | None
    table_header_prefix: str | None = None


@dataclass(frozen=True, slots=True)
class ViewerOutlineItem:
    index: int
    level: int
    title: str
    anchor_id: str
    part: int
    page_num: int | None = None
    sheet_name: str | None = None


@dataclass(frozen=True, slots=True)
class ViewerFragment:
    index: int
    chunk_id: str
    part: int
    page_from: int | None = None
    page_to: int | None = None
    sheet: str | None = None


@dataclass(frozen=True, slots=True)
class RenderedPart:
    part: int
    total_parts: int
    html: str
    page_from: int | None
    page_to: int | None


@dataclass(frozen=True, slots=True)
class ViewerDocument:
    file: File
    total_pages: int | None
    initial_page: int | None
    initial_sheet: str | None
    total_parts: int
    initial_part: int
    initial_html: str
    outline: list[ViewerOutlineItem]
    fragments: list[ViewerFragment]
    chunk_ids: list[str]
    is_updating: bool
    hl_start: int | None = None
    hl_end: int | None = None
    message_id: str | None = None
