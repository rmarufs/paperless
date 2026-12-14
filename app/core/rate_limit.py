import hashlib
import hmac
import math
import time
from collections import deque
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from uuid import UUID

from fastapi import Request

LOGIN_IP_EMAIL_LIMIT = 5
LOGIN_IP_EMAIL_WINDOW_SECONDS = 60
LOGIN_IP_LIMIT = 20
LOGIN_IP_WINDOW_SECONDS = 60

REGISTER_IP_LIMIT = 3
REGISTER_IP_WINDOW_SECONDS = 60

FORGOT_PASSWORD_EMAIL_LIMIT = 3
FORGOT_PASSWORD_EMAIL_WINDOW_SECONDS = 3600

UPLOAD_USER_LIMIT = 30
UPLOAD_USER_WINDOW_SECONDS = 60

_MAX_TRACKED_BUCKETS = 10_000


@dataclass(frozen=True, slots=True)
class RateLimitRule:
    key: str
    limit: int
    window_seconds: int


@dataclass(frozen=True, slots=True)
class RateLimitDecision:
    allowed: bool
    retry_after: int


class RateLimitExceededError(Exception):
    def __init__(
        self,
        retry_after: int,
        *,
        i18n_key: str = "auth.error.rate_limit_exceeded",
    ) -> None:
        self.retry_after = max(1, retry_after)
        self.i18n_key = i18n_key
        super().__init__(f"Rate limit exceeded; retry after {self.retry_after}s")


def get_client_ip(request: Request, *, trust_proxy: bool) -> str:
    if trust_proxy:
        forwarded_for = request.headers.get("x-forwarded-for")
        if forwarded_for:
            first_hop = forwarded_for.split(",")[0].strip()
            if first_hop:
                return first_hop
    if request.client and request.client.host:
        return request.client.host
    return "unknown"


class InMemoryRateLimiter:
    """In-memory sliding-window rate limiter suitable for single-process deployments."""

    def __init__(self, *, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._buckets: dict[str, deque[float]] = {}
        self._window_by_key: dict[str, int] = {}

    def _prune_bucket(self, key: str, now: float, window_seconds: int) -> deque[float] | None:
        bucket = self._buckets.get(key)
        if bucket is None:
            return None
        cutoff = now - window_seconds
        while bucket and bucket[0] <= cutoff:
            bucket.popleft()
        if not bucket:
            self._buckets.pop(key, None)
            self._window_by_key.pop(key, None)
            return None
        return bucket

    def _sweep_stale_buckets(self, now: float) -> None:
        stale_keys: list[str] = []
        for key, bucket in self._buckets.items():
            window = self._window_by_key.get(key, FORGOT_PASSWORD_EMAIL_WINDOW_SECONDS)
            cutoff = now - window
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()
            if not bucket:
                stale_keys.append(key)
        for key in stale_keys:
            self._buckets.pop(key, None)
            self._window_by_key.pop(key, None)

    def consume(self, rules: Sequence[RateLimitRule]) -> RateLimitDecision:
        now = self._clock()
        if len(self._buckets) > _MAX_TRACKED_BUCKETS:
            self._sweep_stale_buckets(now)

        max_retry_after = 0
        for rule in rules:
            bucket = self._prune_bucket(rule.key, now, rule.window_seconds)
            if bucket is not None and len(bucket) >= rule.limit:
                remaining = bucket[0] + rule.window_seconds - now
                retry_after = max(1, math.ceil(remaining))
                if retry_after > max_retry_after:
                    max_retry_after = retry_after

        if max_retry_after > 0:
            return RateLimitDecision(allowed=False, retry_after=max_retry_after)

        for rule in rules:
            bucket = self._buckets.get(rule.key)
            if bucket is None:
                bucket = deque()
                self._buckets[rule.key] = bucket
            self._window_by_key[rule.key] = max(
                self._window_by_key.get(rule.key, 0),
                rule.window_seconds,
            )
            bucket.append(now)

        return RateLimitDecision(allowed=True, retry_after=0)

    def enforce(
        self,
        rules: Sequence[RateLimitRule],
        *,
        i18n_key: str = "auth.error.rate_limit_exceeded",
    ) -> None:
        decision = self.consume(rules)
        if not decision.allowed:
            raise RateLimitExceededError(decision.retry_after, i18n_key=i18n_key)

    def clear(self) -> None:
        self._buckets.clear()
        self._window_by_key.clear()


def get_rate_limiter(request: Request) -> InMemoryRateLimiter:
    limiter: InMemoryRateLimiter | None = getattr(request.app.state, "rate_limiter", None)
    if limiter is None:
        msg = "InMemoryRateLimiter is not configured on application state"
        raise RuntimeError(msg)
    return limiter


def login_rate_limit_rules(client_ip: str, email: str) -> tuple[RateLimitRule, RateLimitRule]:
    normalized_email = email.strip().lower()
    return (
        RateLimitRule(
            key=f"login:ip_email:{client_ip}:{normalized_email}",
            limit=LOGIN_IP_EMAIL_LIMIT,
            window_seconds=LOGIN_IP_EMAIL_WINDOW_SECONDS,
        ),
        RateLimitRule(
            key=f"login:ip:{client_ip}",
            limit=LOGIN_IP_LIMIT,
            window_seconds=LOGIN_IP_WINDOW_SECONDS,
        ),
    )


def register_rate_limit_rules(client_ip: str) -> tuple[RateLimitRule]:
    return (
        RateLimitRule(
            key=f"register:ip:{client_ip}",
            limit=REGISTER_IP_LIMIT,
            window_seconds=REGISTER_IP_WINDOW_SECONDS,
        ),
    )


def forgot_password_rate_limit_rules(email: str) -> tuple[RateLimitRule]:
    normalized_email = email.strip().lower()
    return (
        RateLimitRule(
            key=f"forgot_password:email:{normalized_email}",
            limit=FORGOT_PASSWORD_EMAIL_LIMIT,
            window_seconds=FORGOT_PASSWORD_EMAIL_WINDOW_SECONDS,
        ),
    )


def upload_rate_limit_rules(user_id: UUID) -> tuple[RateLimitRule]:
    return (
        RateLimitRule(
            key=f"upload:user:{user_id}",
            limit=UPLOAD_USER_LIMIT,
            window_seconds=UPLOAD_USER_WINDOW_SECONDS,
        ),
    )


def guest_upload_rate_limit_rules(
    user_id: UUID,
    *,
    limit: int,
    window_seconds: int,
) -> tuple[RateLimitRule]:
    return (
        RateLimitRule(
            key=f"upload:guest:{user_id}",
            limit=limit,
            window_seconds=window_seconds,
        ),
    )


def guest_chat_rate_limit_rules(
    user_id: UUID,
    *,
    limit: int,
    window_seconds: int,
) -> tuple[RateLimitRule]:
    return (
        RateLimitRule(
            key=f"chat:guest:{user_id}",
            limit=limit,
            window_seconds=window_seconds,
        ),
    )


def hash_guest_ip(client_ip: str, *, salt: str) -> str:
    """Compute a deterministic HMAC-SHA256 hex digest of a client IP with a salt."""
    normalized = client_ip.strip().lower() or "unknown"
    return hmac.new(
        salt.encode("utf-8"),
        normalized.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
