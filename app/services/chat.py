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
from typing import Any
from uuid import UUID

from markdown_it import MarkdownIt
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.i18n import DEFAULT_LANG, resolve_lang, t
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
from app.schemas.search import SearchHit
from app.services.search import search_chunks
from app.services.viewer import sanitize_html

logger = logging.getLogger(__name__)

MAX_CHATS_PER_USER = 14
MAX_QUESTION_LENGTH = 2000
MAX_CHAT_TITLE_LENGTH = 60
MAX_SEARCH_CALLS_PER_ANSWER = 3
HISTORY_CONTEXT_LIMIT = 6
SEARCH_RESULTS_PER_CALL = 8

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
            "Search the user's uploaded documents by keywords and return numbered excerpts "
            "with source labels. Call this tool before answering factual questions."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": (
                        "Search keywords or phrase (use synonyms or word forms if needed)."
                    ),
                }
            },
            "required": ["query"],
        },
    },
}

_SYSTEM_PROMPT_RU = (
    "Ты помощник по личным документам пользователя в Paperless.\n"
    "Правила:\n"
    "1. Отвечай строго и только на основе фрагментов, полученных через инструмент "
    "search_documents. Ничего не придумывай и не используй внешние знания.\n"
    "2. Каждое фактическое утверждение помечай номером фрагмента в квадратных скобках, "
    "например [1] или [2]. Используй только номера фрагментов из текущего ответа.\n"
    "3. Если в найденных фрагментах нет сведений для ответа, честно ответь: "
    "«В ваших файлах этого нет.» (на языке вопроса).\n"
    "4. Отвечай на языке вопроса пользователя.\n"
    "5. Если первый поиск не дал нужных сведений, попробуй другие формы слов, синонимы "
    "или более короткий запрос (у тебя до 3 поисков за ответ)."
)

_SYSTEM_PROMPT_EN = (
    "You are an assistant for the user's personal documents in Paperless.\n"
    "Rules:\n"
    "1. Answer strictly and solely based on excerpts returned by the search_documents tool. "
    "Never invent facts or rely on outside knowledge.\n"
    "2. Mark every factual statement with its excerpt number in square brackets, "
    "for example [1] or [2]. Only use excerpt numbers from the current answer.\n"
    "3. If the excerpts do not contain the answer, honestly state: "
    '"This is not in your files." (in the language of the question).\n'
    "4. Reply in the language of the user's question.\n"
    "5. If the first search does not find enough details, retry with different word forms, "
    "synonyms, or shorter keywords (you have up to 3 searches per answer)."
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


def _format_tool_hits(
    hits: list[SearchHit],
    found_by_number: dict[int, SearchHit],
    chunk_to_number: dict[UUID, int],
    *,
    lang: str,
) -> str:
    if not hits:
        return "No matching excerpts found." if resolve_lang(lang) == "en" else "Ничего не найдено."

    blocks: list[str] = []
    for hit in hits:
        num = chunk_to_number.get(hit.chunk_id)
        if num is None:
            num = len(found_by_number) + 1
            found_by_number[num] = hit
            chunk_to_number[hit.chunk_id] = num
        blocks.append(f"[{num}] {hit.label}\n{hit.content}")
    return "\n\n".join(blocks)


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
    raw_query = tool_call.arguments.get("query")
    if isinstance(raw_query, str):
        return raw_query.strip()
    return ""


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

            found_by_number: dict[int, SearchHit] = {}
            chunk_to_number: dict[UUID, int] = {}
            searches_used = 0
            total_prompt_tokens = 0
            total_completion_tokens = 0
            total_calls = 0
            last_model = "unknown"
            final_text_parts: list[str] = []

            # Up to MAX_SEARCH_CALLS_PER_ANSWER tool rounds + 1 forced final answer without tools.
            for _step_idx in range(MAX_SEARCH_CALLS_PER_ANSWER + 1):
                if await is_disconnected():
                    raise asyncio.CancelledError

                allow_tools = searches_used < MAX_SEARCH_CALLS_PER_ANSWER
                tools_param = [SEARCH_DOCUMENTS_TOOL] if allow_tools else None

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
                    final_text_parts = turn_text_parts
                    break

                # Append assistant tool_calls message for OpenAI-compatible conversation history.
                executed_calls = turn_tool_calls[: MAX_SEARCH_CALLS_PER_ANSWER - searches_used]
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

                    if tc.name != "search_documents":
                        tool_result = "Unsupported tool. Use search_documents."
                    else:
                        searches_used += 1
                        query = _extract_search_query(tc)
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
                                hits = await search_chunks(
                                    search_session,
                                    user_id,
                                    query,
                                    limit=SEARCH_RESULTS_PER_CALL,
                                    lang=lang,
                                )
                            tool_result = _format_tool_hits(
                                hits,
                                found_by_number,
                                chunk_to_number,
                                lang=lang,
                            )
                        else:
                            tool_result = _format_tool_hits(
                                [],
                                found_by_number,
                                chunk_to_number,
                                lang=lang,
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
