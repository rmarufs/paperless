import asyncio
from collections import deque
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass, field
from typing import Any

from app.integrations.llm.types import (
    LLMDone,
    LLMError,
    LLMErrorCode,
    LLMEvent,
    LLMTextDelta,
    LLMToolCall,
    LLMUsageEvent,
)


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

    def set_steps(self, steps: Sequence[FakeLLMStep]) -> None:
        self._steps = deque(steps)

    def push_step(self, step: FakeLLMStep) -> None:
        self._steps.append(step)

    def reset(self) -> None:
        self._steps.clear()
        self.recorded_calls.clear()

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

        step = (
            self._steps.popleft()
            if self._steps
            else FakeLLMStep(text_chunks=(self.default_answer,))
        )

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
