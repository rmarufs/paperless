from dataclasses import dataclass
from datetime import date, datetime
from enum import StrEnum
from uuid import UUID

MAX_CHATS_PER_USER = 14
MAX_QUESTION_LENGTH = 2000
MAX_CHAT_TITLE_LENGTH = 60
MAX_CHAT_PREVIEW_LENGTH = 160
MAX_TOOL_CALLS_PER_ANSWER = 6
MAX_SEARCH_CALLS_PER_ANSWER = MAX_TOOL_CALLS_PER_ANSWER
MIN_SEARCHES_BEFORE_NOT_FOUND = 3
MAX_PREMATURE_REFUSAL_NUDGES = 2
HISTORY_CONTEXT_LIMIT = 6
SEARCH_RESULTS_PER_CALL = 8
MAX_SEARCH_RESULTS_PER_CALL = 15
MAX_EXCERPT_CHARS_IN_TOOL = 6000


class ChatErrorCode(StrEnum):
    CHAT_NOT_FOUND = "chat_not_found"
    MESSAGE_INVALID = "message_invalid"
    TITLE_INVALID = "title_invalid"
    DAILY_LIMIT_EXCEEDED = "daily_limit_exceeded"
    GUEST_SESSION_LIMIT_EXCEEDED = "guest_session_limit_exceeded"
    GUEST_DAILY_LIMIT_EXCEEDED = "guest_daily_limit_exceeded"
    GUEST_CHAT_LIMIT_EXCEEDED = "guest_chat_limit_exceeded"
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
        *,
        i18n_params: dict[str, int | str] | None = None,
    ) -> None:
        super().__init__(detail or str(code))
        self.code = code
        self.status_code = status_code
        self.detail = detail
        self.i18n_params: dict[str, int | str] = dict(i18n_params) if i18n_params else {}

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
    hl_start: int | None = None
    hl_end: int | None = None


@dataclass(frozen=True, slots=True)
class ChatQuotaInfo:
    used: int
    limit: int
    resets_at: datetime | None
    is_guest: bool = False


@dataclass(frozen=True, slots=True)
class PreparedTurn:
    chat_id: UUID
    chat_title: str
    is_new_chat: bool
    user_message_id: UUID
    user_text: str
    history: list[dict[str, str]]
    is_guest: bool = False
    guest_usage_date: date | None = None
