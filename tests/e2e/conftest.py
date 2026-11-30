from collections.abc import Iterator

import pytest

from app.core.rate_limit import InMemoryRateLimiter


@pytest.fixture(autouse=True)
def _reset_live_rate_limiter(live_rate_limiter: InMemoryRateLimiter) -> Iterator[None]:
    live_rate_limiter.clear()
    yield
    live_rate_limiter.clear()
