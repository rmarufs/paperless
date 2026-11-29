import asyncio
import json
import logging
import time
from collections.abc import AsyncIterator, Callable, Sequence
from dataclasses import dataclass
from typing import Any

import httpx

from app.integrations.llm.types import (
    LLMDone,
    LLMError,
    LLMErrorCode,
    LLMEvent,
    LLMTextDelta,
    LLMToolCall,
    LLMUsageEvent,
)

logger = logging.getLogger(__name__)

_FALLBACK_STATUS_CODES: frozenset[int] = frozenset({402, 404, 429})
_RATE_LIMIT_COOLDOWN_SECONDS = 60.0


@dataclass(slots=True)
class _ToolCallBuffer:
    call_id: str = ""
    name: str = ""
    arguments_parts: list[str] | None = None

    def append_args(self, chunk: str) -> None:
        if self.arguments_parts is None:
            self.arguments_parts = []
        self.arguments_parts.append(chunk)

    def build(self, index: int) -> LLMToolCall:
        raw_args = "".join(self.arguments_parts) if self.arguments_parts else ""
        parsed: dict[str, Any] = {}
        if raw_args.strip():
            try:
                loaded = json.loads(raw_args)
                if isinstance(loaded, dict):
                    parsed = loaded
            except json.JSONDecodeError:
                parsed = {}
        return LLMToolCall(
            call_id=self.call_id or f"call_{index}",
            name=self.name,
            arguments=parsed,
            raw_arguments=raw_args,
        )


def _is_retryable_status(status_code: int) -> bool:
    return status_code in _FALLBACK_STATUS_CODES or 500 <= status_code < 600


class _MidStreamRetryableError(Exception):
    def __init__(self, status_code: int) -> None:
        super().__init__(f"retryable_status_{status_code}")
        self.status_code = status_code


class OpenRouterProvider:
    """Streaming OpenRouter chat completions client with model fallback and 429 cooldown."""

    def __init__(
        self,
        *,
        api_key: str,
        models: Sequence[str],
        timeout_seconds: float = 60.0,
        base_url: str = "https://openrouter.ai/api/v1",
        app_url: str = "http://localhost:8000",
        cooldown_seconds: float = _RATE_LIMIT_COOLDOWN_SECONDS,
        transport: httpx.AsyncBaseTransport | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._api_key = api_key
        self._models = [m.strip() for m in models if m.strip()]
        self._timeout_seconds = timeout_seconds
        self._base_url = base_url.rstrip("/")
        self._app_url = app_url
        self._cooldown_seconds = cooldown_seconds
        self._transport = transport
        self._clock = clock
        self._cooldown_until: dict[str, float] = {}

    def _is_in_cooldown(self, model: str) -> bool:
        until = self._cooldown_until.get(model)
        if until is None:
            return False
        if self._clock() >= until:
            self._cooldown_until.pop(model, None)
            return False
        return True

    def _mark_rate_limited(self, model: str) -> None:
        self._cooldown_until[model] = self._clock() + self._cooldown_seconds

    async def stream_chat(
        self,
        messages: Sequence[dict[str, Any]],
        *,
        tools: Sequence[dict[str, Any]] | None = None,
    ) -> AsyncIterator[LLMEvent]:
        if not self._models:
            raise LLMError(LLMErrorCode.MODELS_OVERLOADED, "No LLM models configured")

        candidates = [m for m in self._models if not self._is_in_cooldown(m)]
        if not candidates:
            logger.warning("All configured LLM models are in rate-limit cooldown")
            raise LLMError(LLMErrorCode.MODELS_OVERLOADED, "All models in cooldown")

        url = f"{self._base_url}/chat/completions"
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
            "HTTP-Referer": self._app_url,
            "X-Title": "Paperless",
        }
        timeout = httpx.Timeout(self._timeout_seconds)

        async with httpx.AsyncClient(timeout=timeout, transport=self._transport) as client:
            for model in candidates:
                started_at = self._clock()
                started_text = False
                tool_buffers: dict[int, _ToolCallBuffer] = {}
                last_usage: tuple[int, int] | None = None
                finish_reason: str | None = None
                status_code = 0

                payload: dict[str, Any] = {
                    "model": model,
                    "messages": list(messages),
                    "stream": True,
                    "stream_options": {"include_usage": True},
                }
                if tools:
                    payload["tools"] = list(tools)

                try:
                    async with client.stream("POST", url, headers=headers, json=payload) as resp:
                        status_code = resp.status_code
                        if status_code != 200:
                            elapsed_ms = int((self._clock() - started_at) * 1000)
                            if status_code == 429:
                                self._mark_rate_limited(model)
                            logger.warning(
                                "LLM request failed model=%s status=%d elapsed_ms=%d",
                                model,
                                status_code,
                                elapsed_ms,
                            )
                            if _is_retryable_status(status_code):
                                continue
                            # Non-retryable HTTP error: try next model if available, never leak key
                            continue

                        async for raw_line in resp.aiter_lines():
                            line = raw_line.strip()
                            if not line or line.startswith(":"):
                                continue
                            if not line.startswith("data:"):
                                continue
                            data_str = line[5:].strip()
                            if data_str == "[DONE]":
                                break
                            try:
                                chunk = json.loads(data_str)
                            except json.JSONDecodeError:
                                continue
                            if not isinstance(chunk, dict):
                                continue

                            err_obj = chunk.get("error")
                            if isinstance(err_obj, dict):
                                raw_code = err_obj.get("code")
                                err_code = int(raw_code) if isinstance(raw_code, int) else 500
                                if err_code == 429:
                                    self._mark_rate_limited(model)
                                raise _MidStreamRetryableError(err_code)

                            usage_obj = chunk.get("usage")
                            if isinstance(usage_obj, dict):
                                p_tok = usage_obj.get("prompt_tokens")
                                c_tok = usage_obj.get("completion_tokens")
                                if isinstance(p_tok, int) and isinstance(c_tok, int):
                                    last_usage = (max(0, p_tok), max(0, c_tok))

                            choices = chunk.get("choices")
                            if not isinstance(choices, list) or not choices:
                                continue
                            choice = choices[0]
                            if not isinstance(choice, dict):
                                continue
                            if isinstance(choice.get("finish_reason"), str):
                                finish_reason = choice["finish_reason"]

                            delta = choice.get("delta")
                            if not isinstance(delta, dict):
                                continue

                            content_piece = delta.get("content")
                            if isinstance(content_piece, str) and content_piece:
                                started_text = True
                                yield LLMTextDelta(text=content_piece)

                            raw_tool_calls = delta.get("tool_calls")
                            if isinstance(raw_tool_calls, list):
                                for tc in raw_tool_calls:
                                    if not isinstance(tc, dict):
                                        continue
                                    raw_idx = tc.get("index", 0)
                                    idx = raw_idx if isinstance(raw_idx, int) else 0
                                    buf = tool_buffers.setdefault(idx, _ToolCallBuffer())
                                    tc_id = tc.get("id")
                                    if isinstance(tc_id, str) and tc_id:
                                        buf.call_id = tc_id
                                    fn_obj = tc.get("function")
                                    if isinstance(fn_obj, dict):
                                        fn_name = fn_obj.get("name")
                                        if isinstance(fn_name, str) and fn_name:
                                            buf.name += fn_name
                                        fn_args = fn_obj.get("arguments")
                                        if isinstance(fn_args, str) and fn_args:
                                            buf.append_args(fn_args)

                except asyncio.CancelledError:
                    elapsed_ms = int((self._clock() - started_at) * 1000)
                    logger.info("LLM request cancelled model=%s elapsed_ms=%d", model, elapsed_ms)
                    raise
                except _MidStreamRetryableError as exc:
                    elapsed_ms = int((self._clock() - started_at) * 1000)
                    logger.warning(
                        "LLM stream error model=%s status=%d elapsed_ms=%d",
                        model,
                        exc.status_code,
                        elapsed_ms,
                    )
                    if started_text:
                        raise LLMError(
                            LLMErrorCode.STREAM_INTERRUPTED,
                            "Stream interrupted after output started",
                        ) from None
                    continue
                except (httpx.TimeoutException, httpx.HTTPError) as exc:
                    elapsed_ms = int((self._clock() - started_at) * 1000)
                    # Log only exception class name — never raw exception text or request headers.
                    logger.warning(
                        "LLM transport error model=%s error_type=%s elapsed_ms=%d",
                        model,
                        type(exc).__name__,
                        elapsed_ms,
                    )
                    if started_text:
                        raise LLMError(
                            LLMErrorCode.STREAM_INTERRUPTED,
                            "Stream interrupted after output started",
                        ) from None
                    continue

                for idx in sorted(tool_buffers.keys()):
                    yield tool_buffers[idx].build(idx)

                p_tokens, c_tokens = last_usage if last_usage is not None else (0, 0)
                if last_usage is not None:
                    yield LLMUsageEvent(
                        prompt_tokens=p_tokens,
                        completion_tokens=c_tokens,
                        model=model,
                    )

                elapsed_ms = int((self._clock() - started_at) * 1000)
                logger.info(
                    "LLM request succeeded model=%s status=%d prompt_tokens=%d "
                    "completion_tokens=%d elapsed_ms=%d",
                    model,
                    status_code,
                    p_tokens,
                    c_tokens,
                    elapsed_ms,
                )
                yield LLMDone(model=model, finish_reason=finish_reason)
                return

        raise LLMError(LLMErrorCode.MODELS_OVERLOADED, "All LLM models failed")
