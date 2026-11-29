from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Protocol


class LLMErrorCode(StrEnum):
    MODELS_OVERLOADED = "models_overloaded"
    STREAM_INTERRUPTED = "stream_interrupted"
    UNAVAILABLE = "unavailable"


class LLMError(Exception):
    def __init__(self, code: LLMErrorCode, detail: str = "") -> None:
        super().__init__(detail or str(code))
        self.code = code
        self.detail = detail

    @property
    def i18n_key(self) -> str:
        return f"chat.error.{self.code.value}"


@dataclass(frozen=True, slots=True)
class LLMTextDelta:
    text: str


@dataclass(frozen=True, slots=True)
class LLMToolCall:
    call_id: str
    name: str
    arguments: dict[str, Any]
    raw_arguments: str = ""


@dataclass(frozen=True, slots=True)
class LLMUsageEvent:
    prompt_tokens: int
    completion_tokens: int
    model: str


@dataclass(frozen=True, slots=True)
class LLMDone:
    model: str
    finish_reason: str | None = None


type LLMEvent = LLMTextDelta | LLMToolCall | LLMUsageEvent | LLMDone


class LLMProvider(Protocol):
    def stream_chat(
        self,
        messages: Sequence[dict[str, Any]],
        *,
        tools: Sequence[dict[str, Any]] | None = None,
    ) -> AsyncIterator[LLMEvent]: ...
