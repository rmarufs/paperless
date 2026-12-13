import asyncio
import json
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any


def format_sse_event(event_name: str, payload: dict[str, Any]) -> str:
    data = json.dumps(payload, ensure_ascii=False)
    return f"event: {event_name}\ndata: {data}\n\n"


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
