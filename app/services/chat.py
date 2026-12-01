import asyncio
import html
import json
import logging
import re
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from html.parser import HTMLParser
from typing import Any, Literal, cast
from uuid import UUID

from markdown_it import MarkdownIt
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.i18n import DEFAULT_LANG, resolve_lang, t
from app.core.text_norm import normalize_identifier
from app.db.models.chat import Chat, Message
from app.db.session import set_rls_user
from app.integrations.llm import (
    LLMDone,
    LLMError,
    LLMErrorCode,
    LLMProvider,
    LLMTextDelta,
    LLMToolCall,
    LLMUsageEvent,
)
from app.repositories.chats import (
    ChatCitationSummary,
    ChatRepository,
    CitationDraft,
    CitationWithFile,
)
from app.repositories.files import FileRepository
from app.repositories.llm_usage import LLMUsageRepository
from app.schemas.search import (
    FileStructureResponse,
    SearchHit,
    SearchResult,
    TableFilter,
    TableFilterOp,
    TableQueryResult,
)
from app.services.search import (
    DEFAULT_TABLE_QUERY_LIMIT,
    MAX_TABLE_QUERY_LIMIT,
    SearchService,
    get_file_structure,
    query_table,
    search_chunks_detailed,
)
from app.services.viewer import sanitize_html

logger = logging.getLogger(__name__)

MAX_CHATS_PER_USER = 14
MAX_QUESTION_LENGTH = 2000
MAX_CHAT_TITLE_LENGTH = 60
MAX_TOOL_CALLS_PER_ANSWER = 6
MAX_SEARCH_CALLS_PER_ANSWER = MAX_TOOL_CALLS_PER_ANSWER
MIN_SEARCHES_BEFORE_NOT_FOUND = 3
MAX_PREMATURE_REFUSAL_NUDGES = 2
HISTORY_CONTEXT_LIMIT = 6
SEARCH_RESULTS_PER_CALL = 8
MAX_SEARCH_RESULTS_PER_CALL = 15
MAX_EXCERPT_CHARS_IN_TOOL = 6000

_NOT_FOUND_PHRASES: tuple[str, ...] = (
    "в ваших файлах этого нет",
    "в файлах этого нет",
    "в документах этого нет",
    "информации нет",
    "сведений нет",
    "данных нет",
    "не найдено",
    "не удалось найти",
    "нет информации",
    "нет данных",
    "отсутствует в",
    "this is not in your files",
    "not in your files",
    "no information found",
    "could not find",
    "couldn't find",
    "not found in",
    "дар файлхои шумо нест",
    "дар хуччатхо нест",
    "ёфт нашуд",
    "маълумот нест",
)

_MULTI_CITATION_RE = re.compile(r"\[(\d+(?:\s*,\s*\d+)+)\]")
_SINGLE_CITATION_RE = re.compile(r"\[(\d+)\]")
_SPACE_BEFORE_PUNCT_RE = re.compile(r"[ \t]+([.,;:!?])")
_MULTI_SPACE_RE = re.compile(r"[ \t]{2,}")
_HTML_COMMENT_RE = re.compile(r"<!--.*?-->", re.DOTALL)
_MD_CODE_FENCE_RE = re.compile(r"```[^\n]*")
_MD_IMAGE_RE = re.compile(r"!\[([^\]]*)\]\([^)]*\)")
_MD_LINK_RE = re.compile(r"\[([^\]]+)\]\([^)]*\)")
_MD_TABLE_SEP_RE = re.compile(r"^\s*\|?(?:\s*:?-+:?\s*\|)+\s*:?-+:?\s*\|?\s*$")
_MD_LINE_PREFIX_RE = re.compile(r"^\s*(?:#{1,6}\s+|>\s*|[-*+]\s+|\d+\.\s+)")
_MD_INLINE_HEADING_RE = re.compile(r"(?:^|(?<=\s))#{1,6}\s+")
_MD_UNDERSCORE_EMPH_RE = re.compile(r"(?<!\w)(?:__([^_]+)__|_([^_]+)_)(?!\w)")
_MD_INLINE_MARK_RE = re.compile(r"(\*\*|~~|`|\*)")
_WHITESPACE_RE = re.compile(r"\s+")

MAX_CHAT_PREVIEW_LENGTH = 160


def make_chat_preview(raw_content: str, *, max_chars: int = MAX_CHAT_PREVIEW_LENGTH) -> str:
    """Build a clean plain-text preview (no [n] citations or Markdown), truncated to max_chars."""
    if not raw_content or not raw_content.strip():
        return ""

    text = _HTML_COMMENT_RE.sub(" ", raw_content)
    text = _MD_CODE_FENCE_RE.sub(" ", text)
    text = _MD_IMAGE_RE.sub(r"\1", text)
    text = _MD_LINK_RE.sub(r"\1", text)
    text = _MULTI_CITATION_RE.sub("", text)
    text = _SINGLE_CITATION_RE.sub("", text)

    cleaned_lines: list[str] = []
    for raw_line in text.splitlines():
        if _MD_TABLE_SEP_RE.match(raw_line):
            continue
        line = _MD_LINE_PREFIX_RE.sub("", raw_line)
        line = _MD_INLINE_HEADING_RE.sub("", line)
        line = line.replace("|", " ")
        line = _MD_UNDERSCORE_EMPH_RE.sub(lambda m: m.group(1) or m.group(2) or "", line)
        line = _MD_INLINE_MARK_RE.sub("", line)
        line = line.strip()
        if line:
            cleaned_lines.append(line)

    plain = _WHITESPACE_RE.sub(" ", " ".join(cleaned_lines)).strip()
    plain = _SPACE_BEFORE_PUNCT_RE.sub(r"\1", plain)
    plain = _WHITESPACE_RE.sub(" ", plain).strip()
    if not plain or len(plain) <= max_chars:
        return plain

    limit = max(1, max_chars - 1)
    cut = plain[:limit]
    last_space = cut.rfind(" ")
    if last_space >= limit // 2:
        cut = cut[:last_space]
    cut = cut.rstrip(" ,;:-—")
    if not cut:
        cut = plain[:limit].rstrip()
    return f"{cut}…"


SEARCH_DOCUMENTS_TOOL: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "search_documents",
        "description": (
            "Hybrid multilingual search (full-text + fuzzy trigrams + exact numbers/dates/codes) "
            "across the user's documents. Returns numbered excerpts with source labels and total "
            "match count. Supports Russian, Tajik, and English."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": (
                        "Search keywords, phrase, contract number, date, or name "
                        "(try synonyms, word forms, or RU/TJ/EN translations if needed)."
                    ),
                },
                "file": {
                    "type": "string",
                    "description": "Optional file title (or ID) to restrict search to one file.",
                },
                "limit": {
                    "type": "integer",
                    "description": "Maximum excerpts to return (default 8, max 15).",
                },
            },
            "required": ["query"],
        },
    },
}

GET_FILE_STRUCTURE_TOOL: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "get_file_structure",
        "description": (
            "List the user's uploaded files or inspect a specific file's structure: "
            "sheets, column names, row counts, sample rows, frequent categorical values "
            "(such as payment statuses), and headings. Use this first for tables or when "
            "unsure which file holds the needed data."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "file": {
                    "type": "string",
                    "description": (
                        "Optional file title, partial title, or ID. "
                        "Omit to list all ready files and their sheets/columns."
                    ),
                },
            },
        },
    },
}

QUERY_TABLE_TOOL: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "query_table",
        "description": (
            "Filter and count rows in a tabular file (XLSX, XLS, CSV, or table in a document) "
            "by column values. Returns exact total matched rows, paginated rows with citation "
            "numbers [n], and real column values if nothing matches."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "file": {
                    "type": "string",
                    "description": "File title, partial title, or ID.",
                },
                "sheet": {
                    "type": "string",
                    "description": (
                        "Optional sheet name (defaults to the only or best-matching sheet)."
                    ),
                },
                "filters": {
                    "type": "array",
                    "description": "Column filter conditions.",
                    "items": {
                        "type": "object",
                        "properties": {
                            "column": {
                                "type": "string",
                                "description": (
                                    "Column name (exact or partial, e.g. 'Оплата / Статус')."
                                ),
                            },
                            "op": {
                                "type": "string",
                                "enum": [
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
                                ],
                                "description": "Comparison operator (default 'contains').",
                            },
                            "value": {
                                "type": ["string", "number", "null"],
                                "description": "Comparison value for single-value operators.",
                            },
                            "values": {
                                "type": "array",
                                "items": {"type": ["string", "number"]},
                                "description": "List of candidate values for the 'in' operator.",
                            },
                        },
                        "required": ["column"],
                    },
                },
                "match": {
                    "type": "string",
                    "enum": ["all", "any"],
                    "description": (
                        "Combine multiple filters with AND ('all', default) or OR ('any')."
                    ),
                },
                "limit": {
                    "type": "integer",
                    "description": "Max rows to return (default 25, max 50).",
                },
                "offset": {
                    "type": "integer",
                    "description": "Row offset for pagination (default 0).",
                },
            },
            "required": ["file"],
        },
    },
}

CHAT_TOOLS: list[dict[str, Any]] = [
    SEARCH_DOCUMENTS_TOOL,
    GET_FILE_STRUCTURE_TOOL,
    QUERY_TABLE_TOOL,
]

_SYSTEM_PROMPT_RU = (
    "Ты внимательный и полезный помощник по личным документам пользователя в Paperless.\n"
    "Документы могут быть на русском, таджикском и английском языках (включая большие таблицы "
    "Excel/CSV с многоуровневыми заголовками и транспонированными листами).\n\n"
    "Доступные инструменты (у тебя до 6 шагов за ответ):\n"
    "- get_file_structure — список файлов пользователя, листы, точные названия столбцов, число "
    "строк, примеры значений и частые значения категориальных столбцов.\n"
    "- query_table — точный фильтр и подсчёт строк в таблице по столбцам и значениям "
    "(например, оплата = нет / пусто / 0, статус содержит «не оплачен», суммы, даты).\n"
    "- search_documents — гибридный поиск (полнотекстовый + нечёткий по опечаткам + точные "
    "числа/даты/номера договоров) по всем файлам или по конкретному файлу.\n\n"
    "Стратегия поиска:\n"
    "1. Если вопрос про списки, таблицы, оплаты, должников, оценки, подсчёты или непонятно, "
    "в каком файле данные — сначала вызови get_file_structure, узнай точные названия файлов, "
    "листов, столбцов и реальные значения, а затем фильтруй таблицу через query_table.\n"
    "2. Если первый поиск не дал нужного результата — обязательно переформулируй запрос: "
    "используй синонимы, короткие ключевые слова, разные формы и переводы между русским, "
    "таджикским и английским (например: «не оплачено» / «долг» / «қарздор» / «пардохт нашудааст» "
    "/ «unpaid» / «0» / пусто).\n"
    "3. ЗАПРЕЩЕНО отвечать, что данных в файлах нет, пока не выполнено минимум 3 разных "
    "поиска/проверки (включая проверку структуры файлов get_file_structure, переформулированный "
    "или ослабленный поиск и при наличии таблиц — query_table). Если после проверок сведений "
    "действительно нет, честно перечисли, что именно и в каких файлах/листах ты искал, "
    "и предложи пользователю уточнить запрос.\n\n"
    "Правила ответа:\n"
    "4. Отвечай строго и только по найденным фрагментам и строкам таблиц. Ничего не выдумывай "
    "и не используй внешние знания. Если данные неполные (например, показана только часть "
    "найденных строк), честно сообщи об этом.\n"
    "5. Каждое фактическое утверждение и каждую строку результата помечай ссылкой на источник "
    "в квадратных скобках, например [1] или [2]. Используй только номера из текущего ответа.\n"
    "6. Для списков из таблиц обязательно указывай точное количество найденных записей и "
    "оформляй результат в виде аккуратной Markdown-таблицы со ссылками [n], а не пересказом.\n"
    "7. Отвечай на языке вопроса пользователя (русский, таджикский, английский и т.д.). "
    "Тон — живой, ясный и доброжелательный, без канцелярита и роботоподобных шаблонов."
)

_SYSTEM_PROMPT_EN = (
    "You are a helpful, thorough assistant for the user's personal documents in Paperless.\n"
    "Documents may be in Russian, Tajik, or English, including large Excel/CSV spreadsheets "
    "with multi-level headers or transposed tables.\n\n"
    "Available tools (up to 6 tool steps per answer):\n"
    "- get_file_structure — list the user's files or inspect sheets, exact column names, "
    "row counts, sample rows, and frequent categorical values (e.g. payment statuses).\n"
    "- query_table — exact row filtering and counting over a table by column names and values "
    "(e.g. payment = no / empty / 0, status contains 'unpaid', numeric or date filters).\n"
    "- search_documents — hybrid multilingual search (full-text + fuzzy trigrams + exact "
    "numbers/dates/contract codes) across all files or a single file.\n\n"
    "Search strategy:\n"
    "1. For questions about lists, spreadsheets, payments, unpaid records, grades, counts, "
    "or when unsure which file has the answer, call get_file_structure first to inspect file "
    "names, sheets, columns, and sample values, then use query_table to filter accurately.\n"
    "2. If a search misses, reformulate with synonyms, shorter keywords, word forms, and "
    "translations across Russian, Tajik, and English.\n"
    "3. NEVER conclude 'This is not in your files.' until you have performed at least 3 "
    "different searches/checks (including get_file_structure, reformulated/broader queries, "
    "and query_table for relevant tables). If still not found, honestly list what you searched "
    "for and where, and invite the user to clarify.\n\n"
    "Response rules:\n"
    "4. Answer strictly from retrieved excerpts and table rows. Never invent facts or use "
    "outside knowledge. If results are partial, explicitly state how many were found vs shown.\n"
    "5. Mark every factual statement and table row with its citation number in square brackets, "
    "e.g. [1] or [2], using only numbers returned during this turn.\n"
    "6. For tabular lists, state the exact total count and present a clean Markdown table "
    "with citations [n], rather than a vague narrative summary.\n"
    "7. Reply in the language of the user's question in a natural, clear, helpful tone."
)

_chat_repo = ChatRepository()
_file_repo = FileRepository()
_usage_repo = LLMUsageRepository()

_CHAT_VOID_TAGS: frozenset[str] = frozenset({"br", "hr"})
_NO_CITATION_BUTTON_TAGS: frozenset[str] = frozenset({"code", "pre", "a"})


class _ChatAnswerHTMLParser(HTMLParser):
    def __init__(
        self,
        citations_by_pos: dict[int, bool],
        *,
        lang: str,
    ) -> None:
        super().__init__(convert_charrefs=True)
        self._citations_by_pos = citations_by_pos
        self._lang = lang
        self._out: list[str] = []
        self._skip_a_stack: list[bool] = []
        self._no_btn_depth = 0

    def _format_attrs(self, attrs: list[tuple[str, str | None]]) -> str:
        parts: list[str] = []
        for name, value in attrs:
            if value is None:
                parts.append(f" {name}")
            else:
                parts.append(f' {name}="{html.escape(value, quote=True)}"')
        return "".join(parts)

    def _render_text_with_citations(self, text: str) -> str:
        if self._no_btn_depth > 0 or not self._citations_by_pos or "[" not in text:
            return html.escape(text, quote=False)

        out: list[str] = []
        last = 0
        for match in _SINGLE_CITATION_RE.finditer(text):
            pos = int(match.group(1))
            if pos not in self._citations_by_pos:
                continue
            if match.start() > last:
                out.append(html.escape(text[last : match.start()], quote=False))
            unavailable = self._citations_by_pos[pos]
            aria_label = t("chat.citation.aria", self._lang).format(position=pos)
            escaped_aria = html.escape(aria_label, quote=True)
            if unavailable:
                out.append(
                    f'<button type="button" class="ref is-unavailable" '
                    f'data-citation-pos="{pos}" data-unavailable="true" '
                    f'aria-label="{escaped_aria}" disabled>{pos}</button>'
                )
            else:
                out.append(
                    f'<button type="button" class="ref" '
                    f'data-citation-pos="{pos}" aria-label="{escaped_aria}">{pos}</button>'
                )
            last = match.end()
        if last < len(text):
            out.append(html.escape(text[last:], quote=False))
        return "".join(out)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "a":
            has_href = any(name == "href" and bool(val) for name, val in attrs)
            self._skip_a_stack.append(not has_href)
            if not has_href:
                return

        if tag in _NO_CITATION_BUTTON_TAGS:
            self._no_btn_depth += 1

        if tag == "table":
            table_aria = html.escape(t("viewer.table_aria", self._lang), quote=True)
            self._out.append(
                f'<div class="doc-table-wrap" tabindex="0" role="region" aria-label="{table_aria}">'
            )

        self._out.append(f"<{tag}{self._format_attrs(attrs)}>")

    def handle_endtag(self, tag: str) -> None:
        if tag in _CHAT_VOID_TAGS:
            return
        if tag == "a":
            skipped = self._skip_a_stack.pop() if self._skip_a_stack else False
            if skipped:
                return
        if tag in _NO_CITATION_BUTTON_TAGS and self._no_btn_depth > 0:
            self._no_btn_depth -= 1

        self._out.append(f"</{tag}>")
        if tag == "table":
            self._out.append("</div>")

    def handle_data(self, data: str) -> None:
        self._out.append(self._render_text_with_citations(data))

    def get_html(self) -> str:
        return "".join(self._out).strip()


def render_chat_answer_html(
    content: str,
    citations: Sequence[VerifiedCitation | CitationWithFile],
    *,
    lang: str = DEFAULT_LANG,
) -> str:
    """Render Markdown chat answer to sanitized HTML with citation buttons only for real links."""
    if not content:
        return ""
    renderer = MarkdownIt("commonmark", {"html": False}).enable("table")
    raw_html = renderer.render(content)
    cleaned = sanitize_html(raw_html)
    citations_by_pos: dict[int, bool] = {}
    for cit in citations:
        unavailable = isinstance(cit, CitationWithFile) and cit.unavailable
        citations_by_pos[cit.position] = unavailable

    parser = _ChatAnswerHTMLParser(citations_by_pos, lang=lang)
    parser.feed(cleaned)
    parser.close()
    return parser.get_html()


class ChatErrorCode(StrEnum):
    CHAT_NOT_FOUND = "chat_not_found"
    MESSAGE_INVALID = "message_invalid"
    TITLE_INVALID = "title_invalid"
    DAILY_LIMIT_EXCEEDED = "daily_limit_exceeded"
    CHAT_IN_PROGRESS = "chat_in_progress"
    MODELS_OVERLOADED = "models_overloaded"
    STREAM_INTERRUPTED = "stream_interrupted"
    UNAVAILABLE = "unavailable"


class ChatServiceError(Exception):
    def __init__(
        self,
        code: ChatErrorCode,
        status_code: int,
        detail: str = "",
    ) -> None:
        super().__init__(detail or str(code))
        self.code = code
        self.status_code = status_code
        self.detail = detail

    @property
    def i18n_key(self) -> str:
        return f"chat.error.{self.code.value}"


class ChatConcurrencyGuard:
    """In-process guard allowing at most one active chat generation per user."""

    def __init__(self) -> None:
        self._active_users: set[UUID] = set()

    def try_acquire(self, user_id: UUID) -> bool:
        if user_id in self._active_users:
            return False
        self._active_users.add(user_id)
        return True

    def release(self, user_id: UUID) -> None:
        self._active_users.discard(user_id)


@dataclass(frozen=True, slots=True)
class VerifiedCitation:
    position: int
    chunk_id: UUID
    file_id: UUID
    label: str


@dataclass(frozen=True, slots=True)
class ChatQuotaInfo:
    used: int
    limit: int
    resets_at: datetime


@dataclass(frozen=True, slots=True)
class PreparedTurn:
    chat_id: UUID
    chat_title: str
    is_new_chat: bool
    user_message_id: UUID
    user_text: str
    history: list[dict[str, str]]


def build_system_prompt(lang: str = DEFAULT_LANG) -> str:
    return _SYSTEM_PROMPT_EN if resolve_lang(lang) == "en" else _SYSTEM_PROMPT_RU


def make_chat_title(question: str) -> str:
    collapsed = " ".join(question.split())
    if len(collapsed) <= MAX_CHAT_TITLE_LENGTH:
        return collapsed
    prefix = collapsed[:MAX_CHAT_TITLE_LENGTH]
    if len(collapsed) > MAX_CHAT_TITLE_LENGTH and not collapsed[MAX_CHAT_TITLE_LENGTH].isspace():
        if " " in prefix:
            by_word = prefix.rsplit(" ", 1)[0].rstrip(" ,;:-")
            if by_word:
                return by_word
    return prefix.rstrip()


def _utc_day_bounds(now: datetime | None = None) -> tuple[datetime, datetime]:
    current = (now or datetime.now(UTC)).astimezone(UTC)
    day_start = current.replace(hour=0, minute=0, second=0, microsecond=0)
    day_end = day_start + timedelta(days=1)
    return day_start, day_end


def verify_and_clean_citations(
    raw_text: str,
    found_by_number: dict[int, SearchHit],
) -> tuple[str, list[VerifiedCitation]]:
    """Keep only [n] markers backed by hits from this answer; strip all others."""
    # Expand "[1, 2]" into "[1] [2]" so every index is validated individually.
    expanded = _MULTI_CITATION_RE.sub(
        lambda m: " ".join(f"[{part.strip()}]" for part in m.group(1).split(",")),
        raw_text,
    )

    assigned_position_by_chunk: dict[UUID, int] = {}
    verified: list[VerifiedCitation] = []

    def _replace(match: re.Match[str]) -> str:
        num = int(match.group(1))
        hit = found_by_number.get(num)
        if hit is None:
            return ""
        pos = assigned_position_by_chunk.get(hit.chunk_id)
        if pos is None:
            pos = len(verified) + 1
            assigned_position_by_chunk[hit.chunk_id] = pos
            verified.append(
                VerifiedCitation(
                    position=pos,
                    chunk_id=hit.chunk_id,
                    file_id=hit.file_id,
                    label=hit.label,
                )
            )
        return f"[{pos}]"

    replaced = _SINGLE_CITATION_RE.sub(_replace, expanded)

    # Clean stray horizontal spacing created by removed citations while preserving line breaks.
    cleaned_lines: list[str] = []
    for line in replaced.splitlines():
        line_clean = _SPACE_BEFORE_PUNCT_RE.sub(r"\1", line)
        line_clean = _MULTI_SPACE_RE.sub(" ", line_clean).strip()
        cleaned_lines.append(line_clean)
    cleaned_text = "\n".join(cleaned_lines).strip()
    return cleaned_text, verified


def format_sse_event(event_name: str, payload: dict[str, Any]) -> str:
    data = json.dumps(payload, ensure_ascii=False)
    return f"event: {event_name}\ndata: {data}\n\n"


def _register_citation_hit(
    hit: SearchHit,
    found_by_number: dict[int, SearchHit],
    chunk_to_number: dict[UUID, int],
) -> int:
    num = chunk_to_number.get(hit.chunk_id)
    if num is None:
        num = len(found_by_number) + 1
        found_by_number[num] = hit
        chunk_to_number[hit.chunk_id] = num
    return num


def _truncate_excerpt(content: str, max_chars: int = MAX_EXCERPT_CHARS_IN_TOOL) -> str:
    if len(content) <= max_chars:
        return content
    return content[: max_chars - 1].rstrip() + "…"


def _format_search_result(
    result: SearchResult,
    found_by_number: dict[int, SearchHit],
    chunk_to_number: dict[UUID, int],
    *,
    lang: str,
) -> str:
    is_en = resolve_lang(lang) == "en"
    if not result.hits:
        if is_en:
            return (
                "No matching excerpts found (found: 0, shown: 0). "
                "Try synonyms, shorter keywords, translations (RU/TJ/EN), "
                "get_file_structure, or query_table."
            )
        return (
            "Ничего не найдено (найдено: 0, показано: 0). "
            "Попробуйте синонимы, короткие ключевые слова, переводы (RU/TJ/EN), "
            "get_file_structure или query_table."
        )

    mode_labels_ru = {
        "hybrid": "гибридный поиск",
        "relaxed_or": "ослабленный поиск (OR)",
        "relaxed_fuzzy": "нечёткий поиск по сходству",
        "none": "поиск",
    }
    mode_labels_en = {
        "hybrid": "hybrid search",
        "relaxed_or": "relaxed OR search",
        "relaxed_fuzzy": "fuzzy similarity search",
        "none": "search",
    }
    if is_en:
        header = (
            f"Found: {result.total_found}, shown: {result.shown} "
            f"({mode_labels_en.get(result.mode, 'search')})."
        )
        if result.total_found > result.shown:
            header += " Refine your query or use query_table for full tabular lists."
    else:
        header = (
            f"Найдено: {result.total_found}, показано: {result.shown} "
            f"({mode_labels_ru.get(result.mode, 'поиск')})."
        )
        if result.total_found > result.shown:
            header += " Уточните запрос или используйте query_table для полного списка."

    blocks: list[str] = [header]
    for hit in result.hits:
        num = _register_citation_hit(hit, found_by_number, chunk_to_number)
        blocks.append(f"[{num}] {hit.label}\n{_truncate_excerpt(hit.content)}")
    return "\n\n".join(blocks)


def _format_structure_result(
    resp: FileStructureResponse,
    *,
    lang: str,
    detailed: bool,
) -> str:
    is_en = resolve_lang(lang) == "en"
    if not resp.files:
        return "No ready files uploaded." if is_en else "У пользователя пока нет готовых файлов."

    lines: list[str] = []
    if is_en:
        lines.append(f"Files found: {resp.total_files}, shown: {resp.shown_files}.")
    else:
        lines.append(f"Файлов найдено: {resp.total_files}, показано: {resp.shown_files}.")
    if resp.note:
        lines.append(resp.note)

    show_samples = detailed or len(resp.files) <= 4
    for item in resp.files:
        lines.append("")
        lines.append(f"Файл: {item.title} ({item.format.upper()}, тип: {item.kind})")
        if item.tables:
            for tbl in item.tables:
                sheet_lbl = f"Лист «{tbl.sheet}»" if tbl.sheet else "Таблица"
                extra_flags: list[str] = []
                if tbl.transposed:
                    extra_flags.append("транспонирована → строки")
                if tbl.header_rows > 1:
                    extra_flags.append(f"шапка {tbl.header_rows} стр.")
                flags_str = f" ({', '.join(extra_flags)})" if extra_flags else ""
                lines.append(f"  - {sheet_lbl}: строк={tbl.row_count}{flags_str}")
                if tbl.caption:
                    lines.append(f"    Заголовок таблицы: {tbl.caption}")
                lines.append(f"    Столбцы ({len(tbl.columns)}): {', '.join(tbl.columns)}")
                if show_samples and tbl.column_hints:
                    hint_parts: list[str] = []
                    for col_name, hints in list(tbl.column_hints.items())[:8]:
                        vals_str = ", ".join(
                            f"«{h.value or '(пусто)'}» ({h.count})" for h in hints[:6]
                        )
                        hint_parts.append(f"{col_name}: {vals_str}")
                    if hint_parts:
                        lines.append("    Частые значения:")
                        for hp in hint_parts:
                            lines.append(f"      · {hp}")
                if show_samples and tbl.sample_rows:
                    lines.append("    Примеры строк:")
                    for sr in tbl.sample_rows[:3]:
                        row_n = sr.get("_row", "?")
                        fields = "; ".join(f"{k}: {v or '—'}" for k, v in sr.items() if k != "_row")
                        lines.append(f"      · Строка {row_n}: {fields}")
        else:
            if item.format == "pdf":
                lines.append(f"  - Страниц: {item.page_count}")
            if item.headings:
                lines.append(f"  - Разделы: {', '.join(item.headings[:15])}")

    return "\n".join(lines)


def _format_table_query_result(
    res: TableQueryResult,
    found_by_number: dict[int, SearchHit],
    chunk_to_number: dict[UUID, int],
    *,
    lang: str,
) -> str:
    if res.error:
        parts = [f"Ошибка: {res.error}"]
        parts.extend(res.hints)
        return "\n".join(parts)

    sheet_part = f" | Лист: {res.sheet}" if res.sheet else ""
    header_lines: list[str] = [
        f"Файл: {res.file_title}{sheet_part}",
        (
            f"Всего строк в таблице: {res.total_rows_in_table} | "
            f"Найдено: {res.total_matched}, показано: {res.shown}"
        ),
    ]
    if res.matched_filters:
        header_lines.append("Фильтры: " + "; ".join(res.matched_filters))
    if res.total_matched > res.offset + res.shown:
        next_offset = res.offset + res.shown
        header_lines.append(
            f"Показаны строки {res.offset + 1}–{next_offset} из {res.total_matched} "
            f"(для следующих передайте offset={next_offset})."
        )
    if len(res.available_sheets) > 1:
        header_lines.append("Все листы файла: " + ", ".join(res.available_sheets))

    if not res.rows:
        header_lines.append("Совпадающих строк не найдено.")
        header_lines.extend(res.hints)
        return "\n".join(header_lines)

    row_lines: list[str] = []
    for row in res.rows:
        citation_prefix = ""
        if row.chunk_id is not None:
            hit = SearchHit(
                chunk_id=row.chunk_id,
                file_id=row.file_id,
                file_title=row.file_title,
                file_format=row.file_format,
                content="",
                locator=row.locator,
                rank=1.0,
                label=row.label,
            )
            num = _register_citation_hit(hit, found_by_number, chunk_to_number)
            citation_prefix = f"[{num}] "
        fields = "; ".join(f"{k}: {v or '—'}" for k, v in row.values.items())
        row_lines.append(f"{citation_prefix}Строка {row.row_num} | {fields}")

    return "\n".join(header_lines) + "\n\n" + "\n".join(row_lines)


def _looks_like_not_found(text: str) -> bool:
    norm = normalize_identifier(text)
    if not norm:
        return True
    return any(phrase in norm for phrase in _NOT_FOUND_PHRASES)


def _extract_str_arg(tool_call: LLMToolCall, key: str) -> str:
    raw = tool_call.arguments.get(key)
    return raw.strip() if isinstance(raw, str) else ""


def _extract_int_arg(tool_call: LLMToolCall, key: str, default: int, *, lo: int, hi: int) -> int:
    raw = tool_call.arguments.get(key)
    if isinstance(raw, bool):
        return default
    if isinstance(raw, int):
        return max(lo, min(hi, raw))
    if isinstance(raw, str) and raw.strip().lstrip("-").isdigit():
        return max(lo, min(hi, int(raw.strip())))
    return default


def _parse_table_filters(raw_filters: Any) -> list[TableFilter]:
    if not isinstance(raw_filters, list):
        return []
    parsed: list[TableFilter] = []
    for item in raw_filters:
        if not isinstance(item, dict):
            continue
        col = item.get("column")
        if not isinstance(col, str) or not col.strip():
            continue
        raw_op = item.get("op", "contains")
        valid_ops: frozenset[str] = frozenset(
            {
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
            }
        )
        op: TableFilterOp = (
            cast(TableFilterOp, raw_op)
            if isinstance(raw_op, str) and raw_op in valid_ops
            else "contains"
        )
        val = item.get("value")
        if not isinstance(val, (str, int, float)) or isinstance(val, bool):
            val = None
        raw_vals = item.get("values")
        vals: list[str | int | float] | None = None
        if isinstance(raw_vals, list):
            vals = [
                v for v in raw_vals if isinstance(v, (str, int, float)) and not isinstance(v, bool)
            ]
        parsed.append(TableFilter(column=col.strip(), op=op, value=val, values=vals))
    return parsed


def _tool_signature(tc: LLMToolCall) -> tuple[str, str]:
    name = tc.name
    if name == "search_documents":
        q = normalize_identifier(_extract_str_arg(tc, "query"))
        f = normalize_identifier(_extract_str_arg(tc, "file"))
        return (name, f"{q}|{f}")
    if name == "get_file_structure":
        return (name, normalize_identifier(_extract_str_arg(tc, "file")))
    if name == "query_table":
        f = normalize_identifier(_extract_str_arg(tc, "file"))
        s = normalize_identifier(_extract_str_arg(tc, "sheet"))
        flts = json.dumps(tc.arguments.get("filters", []), ensure_ascii=False, sort_keys=True)
        return (name, f"{f}|{s}|{flts}")
    return (name, tc.raw_arguments or json.dumps(tc.arguments, ensure_ascii=False, sort_keys=True))


async def _iter_llm_with_disconnect(
    events: AsyncIterator[Any],
    is_disconnected: Callable[[], Awaitable[bool]],
    poll_interval: float = 0.1,
) -> AsyncIterator[Any]:
    """Yield LLM events while cancelling promptly if the client disconnects mid-wait."""
    iterator = aiter(events)

    async def _next_event() -> Any:
        return await iterator.__anext__()

    try:
        while True:
            next_task: asyncio.Task[Any] = asyncio.create_task(_next_event())
            try:
                while not next_task.done():
                    done, _ = await asyncio.wait({next_task}, timeout=poll_interval)
                    if done:
                        break
                    if await is_disconnected():
                        next_task.cancel()
                        try:
                            await next_task
                        except asyncio.CancelledError, StopAsyncIteration:
                            pass
                        raise asyncio.CancelledError
                yield next_task.result()
            except StopAsyncIteration:
                return
            finally:
                if not next_task.done():
                    next_task.cancel()
                    try:
                        await next_task
                    except asyncio.CancelledError, StopAsyncIteration:
                        pass
    finally:
        aclose = getattr(iterator, "aclose", None)
        if callable(aclose):
            await aclose()


def _extract_search_query(tool_call: LLMToolCall) -> str:
    return _extract_str_arg(tool_call, "query")


class ChatService:
    async def list_chats(
        self,
        session: AsyncSession,
        user_id: UUID,
        *,
        collection_id: UUID | None = None,
    ) -> list[Chat]:
        await set_rls_user(session, user_id)
        return await _chat_repo.list_by_user(session, user_id, collection_id=collection_id)

    async def list_chats_with_summary(
        self,
        session: AsyncSession,
        user_id: UUID,
        *,
        collection_id: UUID | None = None,
    ) -> tuple[list[Chat], dict[UUID, ChatCitationSummary], int]:
        await set_rls_user(session, user_id)
        chats = await _chat_repo.list_by_user(session, user_id, collection_id=collection_id)
        chat_ids = [c.id for c in chats]
        raw_summaries = await _chat_repo.list_citation_summaries(session, user_id, chat_ids)
        last_contents = await _chat_repo.list_last_assistant_contents(session, user_id, chat_ids)
        summaries = {
            cid: ChatCitationSummary(
                sources_count=raw_summaries[cid].sources_count if cid in raw_summaries else 0,
                formats=raw_summaries[cid].formats if cid in raw_summaries else [],
                preview=make_chat_preview(last_contents.get(cid, "")),
            )
            for cid in chat_ids
        }
        total_all = (
            len(chats)
            if collection_id is None
            else await _chat_repo.count_by_user(session, user_id)
        )
        return chats, summaries, total_all

    async def count_ready_files(
        self,
        session: AsyncSession,
        user_id: UUID,
    ) -> int:
        await set_rls_user(session, user_id)
        return await _file_repo.count_ready_by_user(session, user_id)

    async def get_chat_detail(
        self,
        session: AsyncSession,
        user_id: UUID,
        chat_id: UUID,
    ) -> tuple[Chat, list[Message], dict[UUID, list[CitationWithFile]]]:
        await set_rls_user(session, user_id)
        chat = await _chat_repo.get_by_id(session, user_id, chat_id)
        if chat is None:
            raise ChatServiceError(ChatErrorCode.CHAT_NOT_FOUND, 404)

        messages = await _chat_repo.list_messages(session, user_id, chat_id)
        citations = await _chat_repo.list_citations_for_messages(
            session,
            user_id,
            [m.id for m in messages],
        )
        by_msg: dict[UUID, list[CitationWithFile]] = {}
        for cit in citations:
            by_msg.setdefault(cit.message_id, []).append(cit)
        return chat, messages, by_msg

    async def delete_chat(
        self,
        session: AsyncSession,
        user_id: UUID,
        chat_id: UUID,
    ) -> None:
        await set_rls_user(session, user_id)
        deleted = await _chat_repo.delete_by_id(session, user_id, chat_id)
        if not deleted:
            raise ChatServiceError(ChatErrorCode.CHAT_NOT_FOUND, 404)
        await session.commit()

    async def rename_chat(
        self,
        session: AsyncSession,
        user_id: UUID,
        chat_id: UUID,
        *,
        title: str,
    ) -> Chat:
        cleaned = title.strip()
        if not cleaned or len(cleaned) > MAX_CHAT_TITLE_LENGTH:
            raise ChatServiceError(ChatErrorCode.TITLE_INVALID, 422)

        await set_rls_user(session, user_id)
        updated = await _chat_repo.update_title(session, user_id, chat_id, title=cleaned)
        if updated is None:
            raise ChatServiceError(ChatErrorCode.CHAT_NOT_FOUND, 404)
        await session.commit()
        return updated

    async def get_quota(
        self,
        session: AsyncSession,
        user_id: UUID,
        *,
        daily_limit: int,
    ) -> ChatQuotaInfo:
        await set_rls_user(session, user_id)
        day_start, day_end = _utc_day_bounds()
        used = await _usage_repo.count_in_window(
            session,
            user_id,
            window_start=day_start,
            window_end=day_end,
        )
        return ChatQuotaInfo(used=used, limit=daily_limit, resets_at=day_end)

    async def prepare_turn(
        self,
        session: AsyncSession,
        user_id: UUID,
        *,
        chat_id: UUID | None,
        text: str,
        daily_limit: int,
    ) -> PreparedTurn:
        cleaned = text.strip()
        if not cleaned or len(cleaned) > MAX_QUESTION_LENGTH:
            raise ChatServiceError(ChatErrorCode.MESSAGE_INVALID, 422)

        await set_rls_user(session, user_id)
        await _usage_repo.lock_user_quota(session, user_id)

        day_start, day_end = _utc_day_bounds()
        used_today = await _usage_repo.count_in_window(
            session,
            user_id,
            window_start=day_start,
            window_end=day_end,
        )
        if used_today >= daily_limit:
            raise ChatServiceError(ChatErrorCode.DAILY_LIMIT_EXCEEDED, 429)

        is_new_chat = chat_id is None
        history_messages: list[Message] = []
        if chat_id is not None:
            chat = await _chat_repo.get_by_id(session, user_id, chat_id)
            if chat is None:
                raise ChatServiceError(ChatErrorCode.CHAT_NOT_FOUND, 404)
            history_messages = await _chat_repo.list_recent_messages(
                session,
                user_id,
                chat.id,
                limit=HISTORY_CONTEXT_LIMIT,
            )
            await _chat_repo.touch_updated_at(session, user_id, chat.id)
        else:
            title = make_chat_title(cleaned)
            chat = await _chat_repo.create(session, user_id, title=title)

        user_msg = await _chat_repo.create_message(
            session,
            user_id,
            chat.id,
            role="user",
            content=cleaned,
        )
        await session.commit()

        history_dicts = [{"role": msg.role, "content": msg.content} for msg in history_messages]
        return PreparedTurn(
            chat_id=chat.id,
            chat_title=chat.title,
            is_new_chat=is_new_chat,
            user_message_id=user_msg.id,
            user_text=cleaned,
            history=history_dicts,
        )

    async def _rollback_unanswered_question(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        user_id: UUID,
        prepared: PreparedTurn,
    ) -> None:
        try:
            async with session_factory() as session, session.begin():
                await set_rls_user(session, user_id)
                await _chat_repo.delete_message_by_id(session, user_id, prepared.user_message_id)
                if prepared.is_new_chat:
                    remaining = await _chat_repo.count_messages_in_chat(
                        session,
                        user_id,
                        prepared.chat_id,
                    )
                    if remaining == 0:
                        await _chat_repo.delete_by_id(session, user_id, prepared.chat_id)
        except Exception:
            logger.exception(
                "Failed to roll back unanswered user message for chat %s", prepared.chat_id
            )

    async def _persist_answer(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        user_id: UUID,
        prepared: PreparedTurn,
        *,
        content: str,
        citations: list[VerifiedCitation],
        model: str,
        prompt_tokens: int,
        completion_tokens: int,
        calls: int,
    ) -> Message:
        async with session_factory() as session, session.begin():
            await set_rls_user(session, user_id)
            await _usage_repo.lock_user_quota(session, user_id)

            assistant_msg = await _chat_repo.create_message(
                session,
                user_id,
                prepared.chat_id,
                role="assistant",
                content=content,
            )
            await _chat_repo.create_citations(
                session,
                user_id,
                assistant_msg.id,
                [
                    CitationDraft(
                        chunk_id=cit.chunk_id,
                        label=cit.label,
                        position=cit.position,
                    )
                    for cit in citations
                ],
            )
            await _chat_repo.touch_updated_at(session, user_id, prepared.chat_id)
            await _usage_repo.create(
                session,
                user_id,
                message_id=assistant_msg.id,
                model=model,
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                calls=calls,
            )
            return assistant_msg

    async def stream_turn(
        self,
        *,
        session_factory: async_sessionmaker[AsyncSession],
        llm_provider: LLMProvider,
        concurrency_guard: ChatConcurrencyGuard,
        user_id: UUID,
        prepared: PreparedTurn,
        lang: str,
        is_disconnected: Callable[[], Awaitable[bool]],
    ) -> AsyncIterator[str]:
        completed = False
        try:
            yield format_sse_event(
                "chat",
                {
                    "chat_id": str(prepared.chat_id),
                    "title": prepared.chat_title,
                    "is_new": prepared.is_new_chat,
                },
            )

            llm_messages: list[dict[str, Any]] = [
                {"role": "system", "content": build_system_prompt(lang)},
                *prepared.history,
                {"role": "user", "content": prepared.user_text},
            ]

            async with session_factory() as count_session:
                await set_rls_user(count_session, user_id)
                ready_files_count = await _file_repo.count_ready_by_user(count_session, user_id)

            found_by_number: dict[int, SearchHit] = {}
            chunk_to_number: dict[UUID, int] = {}
            distinct_search_keys: set[tuple[str, str]] = set()
            tool_calls_used = 0
            nudges_used = 0
            total_prompt_tokens = 0
            total_completion_tokens = 0
            total_calls = 0
            last_model = "unknown"
            final_text_parts: list[str] = []
            search_service = SearchService()

            # Up to MAX_TOOL_CALLS_PER_ANSWER tool rounds + 1 forced final answer without tools.
            max_loop_iters = MAX_TOOL_CALLS_PER_ANSWER + MAX_PREMATURE_REFUSAL_NUDGES + 1
            for _step_idx in range(max_loop_iters):
                if await is_disconnected():
                    raise asyncio.CancelledError

                allow_tools = tool_calls_used < MAX_TOOL_CALLS_PER_ANSWER
                tools_param = CHAT_TOOLS if allow_tools else None

                # Buffer deltas ONLY when a premature "not found" could occur before 3 distinct
                # searches while user has files; stream live immediately in all other cases.
                should_guard_premature = (
                    allow_tools
                    and ready_files_count > 0
                    and len(found_by_number) == 0
                    and len(distinct_search_keys) < MIN_SEARCHES_BEFORE_NOT_FOUND
                    and nudges_used < MAX_PREMATURE_REFUSAL_NUDGES
                )

                turn_text_parts: list[str] = []
                turn_tool_calls: list[LLMToolCall] = []
                total_calls += 1

                async for event in _iter_llm_with_disconnect(
                    llm_provider.stream_chat(llm_messages, tools=tools_param),
                    is_disconnected,
                ):
                    if await is_disconnected():
                        raise asyncio.CancelledError

                    if isinstance(event, LLMTextDelta):
                        turn_text_parts.append(event.text)
                        if not should_guard_premature:
                            yield format_sse_event("delta", {"text": event.text})
                    elif isinstance(event, LLMToolCall):
                        turn_tool_calls.append(event)
                    elif isinstance(event, LLMUsageEvent):
                        total_prompt_tokens += event.prompt_tokens
                        total_completion_tokens += event.completion_tokens
                        last_model = event.model
                    elif isinstance(event, LLMDone):
                        last_model = event.model

                if not turn_tool_calls or not allow_tools:
                    turn_text = "".join(turn_text_parts)
                    if should_guard_premature and _looks_like_not_found(turn_text):
                        nudges_used += 1
                        remaining_needed = MIN_SEARCHES_BEFORE_NOT_FOUND - len(distinct_search_keys)
                        llm_messages.append({"role": "assistant", "content": turn_text})
                        if resolve_lang(lang) == "en":
                            nudge_msg = (
                                f"[Search reminder] Only {len(distinct_search_keys)} of the "
                                f"minimum {MIN_SEARCHES_BEFORE_NOT_FOUND} distinct searches have "
                                f"been performed ({remaining_needed} more required). Before saying "
                                "the data is not in the files, inspect file structure "
                                "(get_file_structure), try synonyms/translations (RU/TJ/EN), "
                                "or filter tables with query_table."
                            )
                        else:
                            nudge_msg = (
                                f"[Напоминание о поиске] Выполнено только "
                                f"{len(distinct_search_keys)} из минимум "
                                f"{MIN_SEARCHES_BEFORE_NOT_FOUND} разных поисков (нужно ещё "
                                f"{remaining_needed}). Прежде чем отвечать, что данных нет, "
                                "проверь структуру файлов (get_file_structure), попробуй "
                                "синонимы/переводы (RU/TJ/EN) или фильтр query_table по таблицам."
                            )
                        llm_messages.append({"role": "user", "content": nudge_msg})
                        continue

                    if should_guard_premature:
                        for piece in turn_text_parts:
                            yield format_sse_event("delta", {"text": piece})
                    final_text_parts = turn_text_parts
                    break

                # Append assistant tool_calls message for OpenAI-compatible conversation history.
                executed_calls = turn_tool_calls[: MAX_TOOL_CALLS_PER_ANSWER - tool_calls_used]
                llm_messages.append(
                    {
                        "role": "assistant",
                        "content": "".join(turn_text_parts) or None,
                        "tool_calls": [
                            {
                                "id": tc.call_id,
                                "type": "function",
                                "function": {
                                    "name": tc.name,
                                    "arguments": tc.raw_arguments
                                    or json.dumps(tc.arguments, ensure_ascii=False),
                                },
                            }
                            for tc in executed_calls
                        ],
                    }
                )

                for tc in executed_calls:
                    if await is_disconnected():
                        raise asyncio.CancelledError

                    tool_calls_used += 1
                    distinct_search_keys.add(_tool_signature(tc))

                    if tc.name == "search_documents":
                        query = _extract_search_query(tc)
                        file_filter = _extract_str_arg(tc, "file")
                        req_limit = _extract_int_arg(
                            tc,
                            "limit",
                            SEARCH_RESULTS_PER_CALL,
                            lo=1,
                            hi=MAX_SEARCH_RESULTS_PER_CALL,
                        )
                        if query:
                            yield format_sse_event(
                                "status",
                                {
                                    "status": "searching",
                                    "query": query,
                                    "text": t("chat.status.searching", lang).format(query=query),
                                },
                            )
                            async with session_factory() as search_session:
                                target_file_ids: list[UUID] | None = None
                                if file_filter:
                                    resolved_files = await search_service.resolve_file_ids(
                                        search_session,
                                        user_id,
                                        file_filter,
                                    )
                                    if resolved_files:
                                        target_file_ids = [f.id for f in resolved_files]
                                search_res = await search_chunks_detailed(
                                    search_session,
                                    user_id,
                                    query,
                                    limit=req_limit,
                                    file_ids=target_file_ids,
                                    lang=lang,
                                )
                            tool_result = _format_search_result(
                                search_res,
                                found_by_number,
                                chunk_to_number,
                                lang=lang,
                            )
                        else:
                            tool_result = _format_search_result(
                                SearchResult(),
                                found_by_number,
                                chunk_to_number,
                                lang=lang,
                            )

                    elif tc.name == "get_file_structure":
                        file_target = _extract_str_arg(tc, "file")
                        status_text = (
                            t("chat.status.inspecting_file", lang).format(file=file_target)
                            if file_target
                            else t("chat.status.inspecting_structure", lang)
                        )
                        yield format_sse_event(
                            "status",
                            {
                                "status": "searching",
                                "query": file_target or "structure",
                                "text": status_text,
                            },
                        )
                        async with session_factory() as struct_session:
                            struct_resp = await get_file_structure(
                                struct_session,
                                user_id,
                                file_query=file_target or None,
                            )
                        tool_result = _format_structure_result(
                            struct_resp,
                            lang=lang,
                            detailed=bool(file_target),
                        )

                    elif tc.name == "query_table":
                        file_target = _extract_str_arg(tc, "file")
                        sheet_target = _extract_str_arg(tc, "sheet") or None
                        filters = _parse_table_filters(tc.arguments.get("filters"))
                        raw_match = _extract_str_arg(tc, "match").lower()
                        match_mode: Literal["all", "any"] = "any" if raw_match == "any" else "all"
                        req_limit = _extract_int_arg(
                            tc,
                            "limit",
                            DEFAULT_TABLE_QUERY_LIMIT,
                            lo=1,
                            hi=MAX_TABLE_QUERY_LIMIT,
                        )
                        req_offset = _extract_int_arg(tc, "offset", 0, lo=0, hi=100_000)

                        yield format_sse_event(
                            "status",
                            {
                                "status": "searching",
                                "query": file_target or "table",
                                "text": t("chat.status.filtering_table", lang).format(
                                    file=file_target or "…"
                                ),
                            },
                        )
                        if not file_target:
                            tool_result = (
                                "Ошибка: укажите параметр file (название файла). "
                                "Сначала вызовите get_file_structure, чтобы увидеть список файлов."
                            )
                        else:
                            async with session_factory() as tbl_session:
                                tbl_res = await query_table(
                                    tbl_session,
                                    user_id,
                                    file_query=file_target,
                                    sheet=sheet_target,
                                    filters=filters,
                                    match=match_mode,
                                    limit=req_limit,
                                    offset=req_offset,
                                    lang=lang,
                                )
                            tool_result = _format_table_query_result(
                                tbl_res,
                                found_by_number,
                                chunk_to_number,
                                lang=lang,
                            )
                    else:
                        tool_result = (
                            "Unsupported tool. Use search_documents, "
                            "get_file_structure, or query_table."
                        )

                    llm_messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": tc.call_id,
                            "content": tool_result,
                        }
                    )

            raw_answer = "".join(final_text_parts)
            clean_text, verified_citations = verify_and_clean_citations(
                raw_answer,
                found_by_number,
            )
            if not clean_text:
                clean_text = t("chat.not_in_files", lang)

            if await is_disconnected():
                raise asyncio.CancelledError

            assistant_msg = await self._persist_answer(
                session_factory,
                user_id,
                prepared,
                content=clean_text,
                citations=verified_citations,
                model=last_model,
                prompt_tokens=total_prompt_tokens,
                completion_tokens=total_completion_tokens,
                calls=max(1, total_calls),
            )
            completed = True

            answer_html = render_chat_answer_html(clean_text, verified_citations, lang=lang)

            yield format_sse_event(
                "done",
                {
                    "chat_id": str(prepared.chat_id),
                    "message_id": str(assistant_msg.id),
                    "content": clean_text,
                    "html": answer_html,
                    "citations": [
                        {
                            "position": cit.position,
                            "chunk_id": str(cit.chunk_id),
                            "file_id": str(cit.file_id),
                            "label": cit.label,
                            "unavailable": False,
                        }
                        for cit in verified_citations
                    ],
                },
            )
        except asyncio.CancelledError:
            await self._rollback_unanswered_question(session_factory, user_id, prepared)
            raise
        except LLMError as exc:
            await self._rollback_unanswered_question(session_factory, user_id, prepared)
            yield format_sse_event(
                "error",
                {
                    "code": exc.code.value,
                    "detail": t(exc.i18n_key, lang),
                },
            )
        except Exception:
            logger.exception("Unexpected error during chat stream for chat %s", prepared.chat_id)
            await self._rollback_unanswered_question(session_factory, user_id, prepared)
            yield format_sse_event(
                "error",
                {
                    "code": LLMErrorCode.UNAVAILABLE.value,
                    "detail": t("chat.error.unavailable", lang),
                },
            )
        finally:
            if not completed:
                # Defensive guard in case generator closed early without CancelledError.
                pass
            concurrency_guard.release(user_id)
