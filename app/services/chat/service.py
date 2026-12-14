import asyncio
import json
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.i18n import t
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
from app.repositories.file_contents import FileContentRepository
from app.repositories.files import FileRepository
from app.repositories.guests import GuestDailyUsageRepository
from app.repositories.llm_usage import LLMUsageRepository
from app.schemas.search import SearchHit
from app.services.chat.prompts import (
    CHAT_TOOLS,
    _looks_like_not_found,
    build_no_relevant_fragments_notice,
    build_premature_refusal_nudge,
    build_system_prompt,
)
from app.services.chat.rendering import (
    make_chat_preview,
    make_chat_title,
    render_chat_answer_html,
    verify_and_clean_citations,
)
from app.services.chat.sse import _iter_llm_with_disconnect, format_sse_event
from app.services.chat.tools import (
    CitationKey,
    _tool_signature,
    build_tool_status_event,
    execute_tool_call,
)
from app.services.chat.types import (
    HISTORY_CONTEXT_LIMIT,
    MAX_CHAT_TITLE_LENGTH,
    MAX_CHATS_PER_USER,
    MAX_PREMATURE_REFUSAL_NUDGES,
    MAX_QUESTION_LENGTH,
    MAX_TOOL_CALLS_PER_ANSWER,
    MIN_SEARCHES_BEFORE_NOT_FOUND,
    ChatConcurrencyGuard,
    ChatErrorCode,
    ChatQuotaInfo,
    ChatServiceError,
    PreparedTurn,
    VerifiedCitation,
)
from app.services.search import SearchService

logger = logging.getLogger(__name__)

_chat_repo = ChatRepository()
_content_repo = FileContentRepository()
_file_repo = FileRepository()
_usage_repo = LLMUsageRepository()
_guest_daily_repo = GuestDailyUsageRepository()


def _utc_day_bounds(now: datetime | None = None) -> tuple[datetime, datetime]:
    current = (now or datetime.now(UTC)).astimezone(UTC)
    day_start = current.replace(hour=0, minute=0, second=0, microsecond=0)
    day_end = day_start + timedelta(days=1)
    return day_start, day_end


def should_inject_no_relevant_notice(
    *,
    found_hits_count: int,
    distinct_searches_count: int,
    tool_calls_used: int,
    list_files_used: bool,
    table_query_used: bool,
) -> bool:
    """Decide whether to inject an explicit 'no relevant excerpts' guard into context."""
    if found_hits_count > 0 or list_files_used or table_query_used:
        return False
    return (
        distinct_searches_count >= MIN_SEARCHES_BEFORE_NOT_FOUND
        or tool_calls_used >= MAX_TOOL_CALLS_PER_ANSWER
    )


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
        is_guest: bool = False,
    ) -> ChatQuotaInfo:
        await set_rls_user(session, user_id)
        if is_guest:
            used_total = await _usage_repo.count_total_by_user(session, user_id)
            return ChatQuotaInfo(
                used=used_total,
                limit=daily_limit,
                resets_at=None,
                is_guest=True,
            )
        day_start, day_end = _utc_day_bounds()
        used = await _usage_repo.count_in_window(
            session,
            user_id,
            window_start=day_start,
            window_end=day_end,
        )
        return ChatQuotaInfo(used=used, limit=daily_limit, resets_at=day_end, is_guest=False)

    async def prepare_turn(
        self,
        session: AsyncSession,
        user_id: UUID,
        *,
        chat_id: UUID | None,
        text: str,
        daily_limit: int,
        is_guest: bool = False,
        max_chats: int = MAX_CHATS_PER_USER,
        guest_daily_global_limit: int | None = None,
    ) -> PreparedTurn:
        cleaned = text.strip()
        if not cleaned or len(cleaned) > MAX_QUESTION_LENGTH:
            raise ChatServiceError(ChatErrorCode.MESSAGE_INVALID, 422)

        await set_rls_user(session, user_id)
        await _usage_repo.lock_user_quota(session, user_id)

        guest_usage_date: date | None = None
        if is_guest:
            used_total = await _usage_repo.count_total_by_user(session, user_id)
            if used_total >= daily_limit:
                raise ChatServiceError(
                    ChatErrorCode.GUEST_SESSION_LIMIT_EXCEEDED,
                    429,
                    i18n_params={"limit": daily_limit},
                )
            if chat_id is None:
                chats_count = await _chat_repo.count_by_user(session, user_id)
                if chats_count >= max_chats:
                    raise ChatServiceError(
                        ChatErrorCode.GUEST_CHAT_LIMIT_EXCEEDED,
                        409,
                        i18n_params={"limit": max_chats},
                    )
            if guest_daily_global_limit is not None:
                guest_usage_date = datetime.now(UTC).date()
                reserved = await _guest_daily_repo.reserve_slot(
                    session,
                    guest_usage_date,
                    limit=guest_daily_global_limit,
                )
                if not reserved:
                    raise ChatServiceError(ChatErrorCode.GUEST_DAILY_LIMIT_EXCEEDED, 429)
        else:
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
            is_guest=is_guest,
            guest_usage_date=guest_usage_date,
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
                if prepared.is_guest and prepared.guest_usage_date is not None:
                    await _guest_daily_repo.release_slot(session, prepared.guest_usage_date)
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
                        hl_start=cit.hl_start,
                        hl_end=cit.hl_end,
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
            chunk_to_number: dict[CitationKey, int] = {}
            distinct_search_keys: set[tuple[str, str]] = set()
            tool_calls_used = 0
            nudges_used = 0
            list_files_used = False
            table_query_used = False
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
                    and not list_files_used
                    and not table_query_used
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
                        nudge_msg = build_premature_refusal_nudge(
                            len(distinct_search_keys),
                            remaining_needed,
                            lang=lang,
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
                    if tc.name == "list_files":
                        list_files_used = True
                    elif tc.name == "query_table":
                        table_query_used = True

                    status_payload = build_tool_status_event(tc, lang=lang)
                    if status_payload is not None:
                        yield format_sse_event("status", status_payload)

                    tool_result = await execute_tool_call(
                        tc,
                        session_factory=session_factory,
                        search_service=search_service,
                        user_id=user_id,
                        lang=lang,
                        found_by_number=found_by_number,
                        chunk_to_number=chunk_to_number,
                    )

                    llm_messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": tc.call_id,
                            "content": tool_result,
                        }
                    )

                if llm_messages and llm_messages[-1].get("role") == "tool":
                    if should_inject_no_relevant_notice(
                        found_hits_count=len(found_by_number),
                        distinct_searches_count=len(distinct_search_keys),
                        tool_calls_used=tool_calls_used,
                        list_files_used=list_files_used,
                        table_query_used=table_query_used,
                    ):
                        llm_messages[-1]["content"] = (
                            f"{llm_messages[-1]['content']}\n\n"
                            f"{build_no_relevant_fragments_notice(lang)}"
                        )

            raw_answer = "".join(final_text_parts)
            text_file_ids = list(
                {
                    hit.file_id
                    for hit in found_by_number.values()
                    if hit.hl_start is None
                    and hit.hl_end is None
                    and hit.file_format in ("pdf", "docx", "doc", "txt")
                }
            )
            markdown_by_file: dict[UUID, str] = {}
            if text_file_ids:
                async with session_factory() as md_session:
                    await set_rls_user(md_session, user_id)
                    markdown_by_file = await _content_repo.get_markdown_by_file_ids(
                        md_session,
                        user_id,
                        text_file_ids,
                    )

            clean_text, verified_citations = verify_and_clean_citations(
                raw_answer,
                found_by_number,
                markdown_by_file=markdown_by_file,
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
                            "hl_start": cit.hl_start,
                            "hl_end": cit.hl_end,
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
