from typing import Annotated, Literal, cast
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request, Response, status
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.auth import AuthenticatedUser, current_user, get_active_settings
from app.core.i18n import resolve_lang
from app.core.rate_limit import (
    InMemoryRateLimiter,
    get_rate_limiter,
    guest_chat_rate_limit_rules,
)
from app.db.session import get_db_session
from app.integrations.llm import LLMProvider
from app.schemas.chats import (
    ChatDetailResponse,
    ChatListItemResponse,
    ChatListResponse,
    ChatMessageSendRequest,
    ChatQuotaResponse,
    ChatRenameRequest,
    CitationResponse,
    MessageResponse,
)
from app.services.chat import (
    MAX_CHATS_PER_USER,
    ChatConcurrencyGuard,
    ChatErrorCode,
    ChatService,
    ChatServiceError,
    render_chat_answer_html,
)

router = APIRouter(prefix="/api/chats", tags=["chats"])


def get_chat_service() -> ChatService:
    return ChatService()


def get_llm_provider(request: Request) -> LLMProvider:
    provider: LLMProvider | None = getattr(request.app.state, "llm_provider", None)
    if provider is None:
        msg = "LLMProvider is not configured on application state"
        raise RuntimeError(msg)
    return provider


def get_chat_guard(request: Request) -> ChatConcurrencyGuard:
    guard: ChatConcurrencyGuard | None = getattr(request.app.state, "chat_guard", None)
    if guard is None:
        msg = "ChatConcurrencyGuard is not configured on application state"
        raise RuntimeError(msg)
    return guard


def get_session_factory(request: Request) -> async_sessionmaker[AsyncSession]:
    factory: async_sessionmaker[AsyncSession] | None = getattr(
        request.app.state,
        "session_factory",
        None,
    )
    if factory is None:
        msg = "session_factory is not configured on application state"
        raise RuntimeError(msg)
    return factory


@router.get("", response_model=ChatListResponse)
async def list_chats(
    request: Request,
    user: Annotated[AuthenticatedUser, Depends(current_user)],
    db_session: Annotated[AsyncSession, Depends(get_db_session)],
    chat_service: Annotated[ChatService, Depends(get_chat_service)],
    collection_id: Annotated[UUID | None, Query()] = None,
) -> ChatListResponse:
    active_settings = get_active_settings(request)
    chats, summaries, total_all = await chat_service.list_chats_with_summary(
        db_session,
        user.user_id,
        collection_id=collection_id,
    )
    items: list[ChatListItemResponse] = []
    for chat in chats:
        summary = summaries.get(chat.id)
        items.append(
            ChatListItemResponse(
                id=chat.id,
                title=chat.title,
                updated_at=chat.updated_at,
                sources_count=summary.sources_count if summary else 0,
                formats=summary.formats if summary else [],
                preview=summary.preview if summary else "",
            )
        )
    return ChatListResponse(
        items=items,
        total=len(items),
        total_all=total_all,
        limit=active_settings.GUEST_MAX_CHATS if user.is_guest else MAX_CHATS_PER_USER,
    )


@router.get("/quota", response_model=ChatQuotaResponse)
async def get_chat_quota(
    request: Request,
    user: Annotated[AuthenticatedUser, Depends(current_user)],
    db_session: Annotated[AsyncSession, Depends(get_db_session)],
    chat_service: Annotated[ChatService, Depends(get_chat_service)],
) -> ChatQuotaResponse:
    active_settings = get_active_settings(request)
    quota = await chat_service.get_quota(
        db_session,
        user.user_id,
        daily_limit=(
            active_settings.GUEST_CHAT_QUESTIONS_PER_SESSION
            if user.is_guest
            else active_settings.CHAT_DAILY_LIMIT
        ),
        is_guest=user.is_guest,
    )
    return ChatQuotaResponse(
        used=quota.used,
        limit=quota.limit,
        resets_at=quota.resets_at,
        free_tier=True,
        is_guest=quota.is_guest,
    )


@router.post("/messages")
async def send_chat_message(
    payload: ChatMessageSendRequest,
    request: Request,
    user: Annotated[AuthenticatedUser, Depends(current_user)],
    db_session: Annotated[AsyncSession, Depends(get_db_session)],
    chat_service: Annotated[ChatService, Depends(get_chat_service)],
    llm_provider: Annotated[LLMProvider, Depends(get_llm_provider)],
    chat_guard: Annotated[ChatConcurrencyGuard, Depends(get_chat_guard)],
    rate_limiter: Annotated[InMemoryRateLimiter, Depends(get_rate_limiter)],
    session_factory: Annotated[async_sessionmaker[AsyncSession], Depends(get_session_factory)],
) -> StreamingResponse:
    if not chat_guard.try_acquire(user.user_id):
        raise ChatServiceError(ChatErrorCode.CHAT_IN_PROGRESS, status.HTTP_409_CONFLICT)

    active_settings = get_active_settings(request)
    lang = resolve_lang(request.cookies.get("lang"))

    try:
        if user.is_guest:
            rate_limiter.enforce(
                guest_chat_rate_limit_rules(
                    user.user_id,
                    limit=active_settings.GUEST_CHAT_RATE_LIMIT,
                    window_seconds=active_settings.GUEST_CHAT_RATE_WINDOW_SECONDS,
                ),
                i18n_key="chat.error.guest_rate_limit",
            )
        prepared = await chat_service.prepare_turn(
            db_session,
            user.user_id,
            chat_id=payload.chat_id,
            text=payload.text,
            daily_limit=(
                active_settings.GUEST_CHAT_QUESTIONS_PER_SESSION
                if user.is_guest
                else active_settings.CHAT_DAILY_LIMIT
            ),
            is_guest=user.is_guest,
            max_chats=(active_settings.GUEST_MAX_CHATS if user.is_guest else MAX_CHATS_PER_USER),
            guest_daily_global_limit=(
                active_settings.GUEST_DAILY_QUESTIONS_LIMIT if user.is_guest else None
            ),
        )
    except Exception:
        chat_guard.release(user.user_id)
        raise

    stream = chat_service.stream_turn(
        session_factory=session_factory,
        llm_provider=llm_provider,
        concurrency_guard=chat_guard,
        user_id=user.user_id,
        prepared=prepared,
        lang=lang,
        is_disconnected=request.is_disconnected,
    )
    return StreamingResponse(
        stream,
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-transform",
            "X-Accel-Buffering": "no",
        },
    )


@router.get("/{chat_id}", response_model=ChatDetailResponse)
async def get_chat_detail(
    chat_id: UUID,
    request: Request,
    user: Annotated[AuthenticatedUser, Depends(current_user)],
    db_session: Annotated[AsyncSession, Depends(get_db_session)],
    chat_service: Annotated[ChatService, Depends(get_chat_service)],
) -> ChatDetailResponse:
    lang = resolve_lang(request.cookies.get("lang"))
    chat, messages, citations_by_msg = await chat_service.get_chat_detail(
        db_session,
        user.user_id,
        chat_id,
    )
    response_messages: list[MessageResponse] = []
    for msg in messages:
        msg_citations = citations_by_msg.get(msg.id, [])
        msg_html = (
            render_chat_answer_html(msg.content, msg_citations, lang=lang)
            if msg.role == "assistant"
            else ""
        )
        response_messages.append(
            MessageResponse(
                id=msg.id,
                role=cast(Literal["user", "assistant"], msg.role),
                content=msg.content,
                html=msg_html,
                created_at=msg.created_at,
                citations=[
                    CitationResponse(
                        position=cit.position,
                        chunk_id=cit.chunk_id,
                        file_id=cit.file_id,
                        label=cit.label,
                        unavailable=cit.unavailable,
                        hl_start=cit.hl_start,
                        hl_end=cit.hl_end,
                    )
                    for cit in msg_citations
                ],
            )
        )
    return ChatDetailResponse(
        id=chat.id,
        title=chat.title,
        created_at=chat.created_at,
        updated_at=chat.updated_at,
        messages=response_messages,
    )


@router.patch("/{chat_id}", response_model=ChatListItemResponse)
async def rename_chat(
    chat_id: UUID,
    payload: ChatRenameRequest,
    user: Annotated[AuthenticatedUser, Depends(current_user)],
    db_session: Annotated[AsyncSession, Depends(get_db_session)],
    chat_service: Annotated[ChatService, Depends(get_chat_service)],
) -> ChatListItemResponse:
    updated = await chat_service.rename_chat(
        db_session,
        user.user_id,
        chat_id,
        title=payload.title,
    )
    return ChatListItemResponse.model_validate(updated)


@router.delete("/{chat_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_chat(
    chat_id: UUID,
    user: Annotated[AuthenticatedUser, Depends(current_user)],
    db_session: Annotated[AsyncSession, Depends(get_db_session)],
    chat_service: Annotated[ChatService, Depends(get_chat_service)],
) -> Response:
    await chat_service.delete_chat(db_session, user.user_id, chat_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
