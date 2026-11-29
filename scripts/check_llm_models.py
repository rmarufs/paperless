"""Check each configured OpenRouter model for search_documents tool-calling support."""

import asyncio
import sys
import time
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.core.config import get_settings  # noqa: E402
from app.integrations.llm.openrouter import OpenRouterProvider  # noqa: E402
from app.integrations.llm.types import LLMError, LLMToolCall  # noqa: E402

SEARCH_TOOL_SPEC = [
    {
        "type": "function",
        "function": {
            "name": "search_documents",
            "description": "Search the user's uploaded documents by keywords.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "Search keywords.",
                    }
                },
                "required": ["query"],
            },
        },
    }
]

TEST_MESSAGES = [
    {
        "role": "system",
        "content": (
            "You answer questions strictly from user documents. "
            "Always call search_documents first before answering."
        ),
    },
    {
        "role": "user",
        "content": "Найди срок оплаты по договору поставки №45.",
    },
]


async def _check_single_model(
    model: str,
    api_key: str,
    request_timeout_s: float,
    base_url: str,
) -> str:
    provider = OpenRouterProvider(
        api_key=api_key,
        models=[model],
        timeout_seconds=request_timeout_s,
        base_url=base_url,
    )
    started = time.monotonic()
    tool_calls: list[LLMToolCall] = []
    try:
        async for event in provider.stream_chat(TEST_MESSAGES, tools=SEARCH_TOOL_SPEC):
            if isinstance(event, LLMToolCall):
                tool_calls.append(event)
    except LLMError as exc:
        elapsed = time.monotonic() - started
        return f"{model}: ERROR ({exc.code.value}) in {elapsed:.2f}s"

    elapsed = time.monotonic() - started
    valid = any(
        tc.name == "search_documents"
        and isinstance(tc.arguments.get("query"), str)
        and bool(tc.arguments["query"].strip())
        for tc in tool_calls
    )
    if valid:
        first_query = next(
            tc.arguments["query"] for tc in tool_calls if tc.name == "search_documents"
        )
        return f"{model}: OK tool=search_documents query={first_query!r} in {elapsed:.2f}s"
    return f"{model}: NO_TOOL_CALL (calls={len(tool_calls)}) in {elapsed:.2f}s"


async def main() -> None:
    cfg = get_settings()
    if not cfg.OPENROUTER_API_KEY.strip():
        print("OPENROUTER_API_KEY is not set in .env; skipping live model check.")
        return

    for model in cfg.llm_model_list:
        line = await _check_single_model(
            model,
            cfg.OPENROUTER_API_KEY,
            cfg.LLM_TIMEOUT_SECONDS,
            cfg.OPENROUTER_BASE_URL,
        )
        print(line)


if __name__ == "__main__":
    asyncio.run(main())
