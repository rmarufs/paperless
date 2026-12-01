import asyncio
import re
from collections import deque
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

from app.integrations.llm.types import (
    LLMDone,
    LLMError,
    LLMErrorCode,
    LLMEvent,
    LLMTextDelta,
    LLMToolCall,
    LLMUsageEvent,
)

_WORD_RE = re.compile(r"[0-9A-Za-zА-Яа-яЁё]+")
_QUESTION_STOPWORDS: frozenset[str] = frozenset(
    {
        "а",
        "в",
        "во",
        "где",
        "для",
        "до",
        "есть",
        "за",
        "и",
        "из",
        "к",
        "как",
        "какая",
        "какие",
        "какого",
        "какой",
        "когда",
        "кто",
        "ли",
        "на",
        "не",
        "но",
        "о",
        "об",
        "от",
        "по",
        "почему",
        "при",
        "про",
        "с",
        "со",
        "у",
        "указано",
        "что",
        "это",
        "about",
        "an",
        "and",
        "are",
        "does",
        "for",
        "from",
        "how",
        "in",
        "is",
        "of",
        "on",
        "or",
        "say",
        "the",
        "to",
        "what",
        "when",
        "where",
        "who",
    }
)


def _extract_keywords(question: str) -> str:
    tokens = _WORD_RE.findall(question)
    filtered = [tok for tok in tokens if len(tok) >= 2 and tok.lower() not in _QUESTION_STOPWORDS]
    chosen = filtered[:6] if filtered else [tok for tok in tokens if len(tok) >= 2][:6]
    if chosen:
        return " ".join(chosen)
    return question.strip()[:80]


def _extract_first_excerpt(tool_content: str) -> str | None:
    start_idx = -1
    if tool_content.startswith("[1] "):
        start_idx = 0
    else:
        marker_pos = tool_content.find("\n[1] ")
        if marker_pos != -1:
            start_idx = marker_pos + 1
    if start_idx == -1:
        return None
    sliced = tool_content[start_idx:]
    next_idx = sliced.find("\n\n[2] ")
    block = sliced if next_idx == -1 else sliced[:next_idx]
    nl_idx = block.find("\n")
    body = block[nl_idx + 1 :] if nl_idx != -1 else block[4:]
    collapsed = " ".join(body.split())
    if not collapsed:
        return None
    if len(collapsed) <= 180:
        return collapsed
    cut = collapsed[:180].rsplit(" ", 1)[0].rstrip(" ,;:-")
    return f"{cut}…" if cut else f"{collapsed[:180]}…"


def _is_english_prompt(messages: Sequence[dict[str, Any]]) -> bool:
    for msg in messages:
        if msg.get("role") == "system":
            text = str(msg.get("content") or "")
            return "This is not in your files." in text or "You are an assistant" in text
    return False


@dataclass(frozen=True, slots=True)
class FakeLLMStep:
    text_chunks: tuple[str, ...] = ()
    tool_calls: tuple[LLMToolCall, ...] = ()
    prompt_tokens: int = 40
    completion_tokens: int = 20
    model: str = "fake/test-model"
    error_code: LLMErrorCode | None = None
    fail_after_chunks: bool = False
    delay_seconds: float = 0.0
    wait_event: asyncio.Event | None = None
    started_event: asyncio.Event | None = None


@dataclass(frozen=True, slots=True)
class FakeRecordedCall:
    messages: list[dict[str, Any]]
    tools: list[dict[str, Any]] | None


@dataclass
class FakeLLMProvider:
    """Deterministic in-memory LLMProvider for unit, integration, and e2e tests."""

    _steps: deque[FakeLLMStep] = field(default_factory=deque)
    recorded_calls: list[FakeRecordedCall] = field(default_factory=list)
    default_answer: str = "В ваших файлах этого нет."
    mode: Literal["scripted", "search"] = "scripted"

    def set_steps(self, steps: Sequence[FakeLLMStep]) -> None:
        self._steps = deque(steps)

    def push_step(self, step: FakeLLMStep) -> None:
        self._steps.append(step)

    def reset(self) -> None:
        self._steps.clear()
        self.recorded_calls.clear()

    def _build_search_mode_step(
        self,
        messages: Sequence[dict[str, Any]],
        tools: Sequence[dict[str, Any]] | None,
    ) -> FakeLLMStep:
        is_en = _is_english_prompt(messages)
        not_found = "This is not in your files." if is_en else "В ваших файлах этого нет."
        last_msg = messages[-1] if messages else {}
        role = last_msg.get("role")
        tool_names = {
            str(t.get("function", {}).get("name", "")) for t in (tools or ()) if isinstance(t, dict)
        }

        if role == "user" and tools:
            query = _extract_keywords(str(last_msg.get("content") or ""))
            return FakeLLMStep(
                tool_calls=(
                    LLMToolCall(
                        call_id="fake_search_1",
                        name="search_documents",
                        arguments={"query": query},
                    ),
                ),
            )

        if role == "tool":
            # Scan all tool outputs since the last real user message for any numbered excerpt.
            last_user_idx = -1
            last_user_text = ""
            for idx, m in enumerate(messages):
                if m.get("role") == "user":
                    content_str = str(m.get("content") or "")
                    if not content_str.startswith("["):
                        last_user_idx = idx
                        last_user_text = content_str

            turn_msgs = messages[last_user_idx + 1 :] if last_user_idx >= 0 else list(messages)
            for m in reversed(turn_msgs):
                if m.get("role") == "tool":
                    snippet = _extract_first_excerpt(str(m.get("content") or ""))
                    if snippet is not None:
                        prefix = (
                            "According to your document: " if is_en else "По данным документа: "
                        )
                        return FakeLLMStep(text_chunks=(prefix, f"{snippet} ", "[1]."))

            # Nothing found yet: if multi-tool agent is enabled, perform structure + relaxed query
            # so at least 3 distinct searches run before saying not found.
            tool_count = sum(1 for m in turn_msgs if m.get("role") == "tool")
            if "get_file_structure" in tool_names and tool_count == 1:
                return FakeLLMStep(
                    tool_calls=(
                        LLMToolCall(
                            call_id="fake_struct_2",
                            name="get_file_structure",
                            arguments={},
                        ),
                    ),
                )
            if "get_file_structure" in tool_names and tool_count == 2:
                keywords = _extract_keywords(last_user_text).split()
                longest = max(keywords, key=len) if keywords else last_user_text.strip()[:40]
                return FakeLLMStep(
                    tool_calls=(
                        LLMToolCall(
                            call_id="fake_search_3",
                            name="search_documents",
                            arguments={"query": longest},
                        ),
                    ),
                )
            return FakeLLMStep(text_chunks=(not_found,))

        return FakeLLMStep(text_chunks=(not_found,))

    async def stream_chat(
        self,
        messages: Sequence[dict[str, Any]],
        *,
        tools: Sequence[dict[str, Any]] | None = None,
    ) -> AsyncIterator[LLMEvent]:
        self.recorded_calls.append(
            FakeRecordedCall(
                messages=[dict(m) for m in messages],
                tools=[dict(t_item) for t_item in tools] if tools is not None else None,
            )
        )

        if self._steps:
            step = self._steps.popleft()
        elif self.mode == "search":
            step = self._build_search_mode_step(messages, tools)
        else:
            step = FakeLLMStep(text_chunks=(self.default_answer,))

        if step.started_event is not None:
            step.started_event.set()
        if step.wait_event is not None:
            await step.wait_event.wait()
        if step.delay_seconds > 0:
            await asyncio.sleep(step.delay_seconds)

        if step.error_code is not None and not step.fail_after_chunks:
            raise LLMError(step.error_code, f"Fake LLM error: {step.error_code.value}")

        for piece in step.text_chunks:
            yield LLMTextDelta(text=piece)

        if step.error_code is not None and step.fail_after_chunks:
            raise LLMError(step.error_code, f"Fake LLM mid-stream error: {step.error_code.value}")

        for tc in step.tool_calls:
            yield tc

        yield LLMUsageEvent(
            prompt_tokens=step.prompt_tokens,
            completion_tokens=step.completion_tokens,
            model=step.model,
        )
        yield LLMDone(
            model=step.model,
            finish_reason="tool_calls" if step.tool_calls else "stop",
        )
