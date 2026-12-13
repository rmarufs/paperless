import re
from dataclasses import dataclass
from typing import Literal

from app.core.text_norm import normalize_identifier

_NUMBER_RE = re.compile(r"^[+-]?\d+(?:[\s\u00a0]\d{3})*(?:[.,]\d+)?%?$")
_DATE_RE = re.compile(
    r"^(?:\d{1,2}[./-]\d{1,2}[./-]\d{2,4}|\d{4}-\d{1,2}-\d{1,2})"
    r"(?:\s+\d{1,2}:\d{2}(?::\d{2})?)?$"
)
_BOOL_VALUES: frozenset[str] = frozenset(
    {"true", "false", "да", "нет", "yes", "no", "ха", "не", "+", "-"}
)
_CODE_RE = re.compile(
    r"^(?:№\s*)?[a-zа-яёӣӯҳҷқғ]{0,6}[-/#]?\d[\w./-]*$", re.IGNORECASE | re.UNICODE
)
_YEAR_RE = re.compile(r"^(?:19|20)\d{2}$")

_GENERIC_KV_KEY_HEADERS: frozenset[str] = frozenset(
    {
        "параметр",
        "показатель",
        "поле",
        "характеристика",
        "атрибут",
        "наименование показателя",
        "реквизит",
        "parameter",
        "metric",
        "field",
        "key",
        "attribute",
        "property",
        "нишондиханда",
    }
)
_GENERIC_KV_VALUE_HEADERS: frozenset[str] = frozenset(
    {
        "значение",
        "данные",
        "содержание",
        "описание",
        "информация",
        "value",
        "data",
        "details",
        "маълумот",
        "кимат",
    }
)

# Common normalized attribute labels found in column 0 of transposed tables (RU / TJ / EN).
_ATTRIBUTE_LABEL_HINTS: frozenset[str] = frozenset(
    {
        "фио",
        "ф.и.о.",
        "ф.и.о",
        "имя",
        "фамилия",
        "студент",
        "сотрудник",
        "клиент",
        "группа",
        "факультет",
        "курс",
        "специальность",
        "договор",
        "договор №",
        "номер договора",
        "номер",
        "дата",
        "дата рождения",
        "дата оплаты",
        "сумма",
        "сумма оплаты",
        "сумма долга",
        "долг",
        "задолженность",
        "оплата",
        "статус",
        "статус оплаты",
        "телефон",
        "email",
        "адрес",
        "должность",
        "отдел",
        "организация",
        "компания",
        "инн",
        "итого",
        "выручка",
        "расходы",
        "прибыль",
        "бюджет",
        "комментарий",
        "примечание",
        "возраст",
        "пол",
        "name",
        "full name",
        "student",
        "employee",
        "group",
        "faculty",
        "contract",
        "contract no",
        "date",
        "amount",
        "payment",
        "payment status",
        "status",
        "debt",
        "phone",
        "address",
        "department",
        "position",
        "total",
        "revenue",
        "expenses",
        "profit",
        "note",
        "comment",
        "ному насаб",
        "ном",
        "насаб",
        "донишчу",
        "гурух",
        "факултет",
        "шартнома",
        "раками шартнома",
        "сана",
        "маблаг",
        "пардохт",
        "холат",
        "карз",
        "сурога",
        "вазифа",
        "шуъба",
        "эзох",
    }
)

MAX_HEADER_ROWS = 3
MAX_SAMPLE_ROWS = 3
MAX_LOW_CARDINALITY_DISTINCT = 20
MAX_COLUMN_HINT_ITEMS = 15


@dataclass(frozen=True, slots=True)
class MergedRange:
    min_row: int  # 1-based inclusive
    min_col: int  # 1-based inclusive
    max_row: int  # 1-based inclusive
    max_col: int  # 1-based inclusive


@dataclass(frozen=True, slots=True)
class NormalizedTable:
    kind: Literal["sheet", "csv", "markdown"]
    sheet_name: str | None
    caption: str | None
    headers: tuple[str, ...]
    rows: tuple[tuple[int, tuple[str, ...]], ...]  # (1-based original row or record index, cells)
    col_start: int  # 1-based start column
    col_end: int  # 1-based end column
    header_row_num: int  # 1-based start row of header
    header_row_end: int  # 1-based end row of header
    transposed: bool = False
    orig_row_start: int = 1
    orig_row_end: int = 1


@dataclass(frozen=True, slots=True)
class ParsedMarkdownTable:
    sheet_name: str | None
    caption: str | None
    headers: tuple[str, ...]
    rows: tuple[tuple[int, tuple[str, ...]], ...]  # (row_num, cell values)
    section_char_start: int
    header_char_end: int
    row_char_spans: tuple[tuple[int, int], ...]  # (char_start, char_end) per row


def col_index_to_letter(col_idx: int) -> str:
    """Convert 1-based column index to Excel column letters (1 -> A, 27 -> AA)."""
    letters: list[str] = []
    n = col_idx
    while n > 0:
        n, remainder = divmod(n - 1, 26)
        letters.append(chr(ord("A") + remainder))
    return "".join(reversed(letters))


def _classify_cell(val: str) -> str:
    cleaned = val.strip()
    if not cleaned:
        return "empty"
    if _DATE_RE.match(cleaned):
        return "date"
    if _NUMBER_RE.match(cleaned):
        return "number"
    norm = normalize_identifier(cleaned)
    if norm in _BOOL_VALUES:
        return "bool"
    if any(ch.isdigit() for ch in cleaned) and _CODE_RE.match(cleaned):
        return "code"
    return "text"


def _looks_like_attribute_label(val: str) -> bool:
    norm = normalize_identifier(val).rstrip(":.")
    if not norm:
        return False
    if norm in _ATTRIBUTE_LABEL_HINTS:
        return True
    # Match compound labels like "оплата / статус" or "номер договора"
    for part in re.split(r"[/,:()]+", norm):
        token = part.strip()
        if token in _ATTRIBUTE_LABEL_HINTS:
            return True
    return False
