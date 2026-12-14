from uuid import uuid4

import pytest

from app.core.rate_limit import (
    InMemoryRateLimiter,
    RateLimitExceededError,
    guest_chat_rate_limit_rules,
    guest_upload_rate_limit_rules,
    hash_guest_ip,
    upload_rate_limit_rules,
)
from app.services.chat.types import ChatConcurrencyGuard


def test_hash_guest_ip_is_deterministic_salted_normalized_and_hides_raw_ip() -> None:
    salt_a = "salt-alpha-" + "a" * 32
    salt_b = "salt-beta--" + "b" * 32

    digest1 = hash_guest_ip("203.0.113.42", salt=salt_a)
    digest2 = hash_guest_ip("  203.0.113.42  ", salt=salt_a)
    digest_ipv6_upper = hash_guest_ip("2001:DB8::1", salt=salt_a)
    digest_ipv6_lower = hash_guest_ip("2001:db8::1", salt=salt_a)
    digest_other_salt = hash_guest_ip("203.0.113.42", salt=salt_b)
    digest_other_ip = hash_guest_ip("203.0.113.43", salt=salt_a)

    assert len(digest1) == 64
    assert digest1 == digest2
    assert digest_ipv6_upper == digest_ipv6_lower
    assert digest1 != digest_other_salt
    assert digest1 != digest_other_ip
    assert "203.0.113.42" not in digest1
    assert hash_guest_ip("", salt=salt_a) == hash_guest_ip("unknown", salt=salt_a)


def test_guest_upload_and_chat_rate_limit_rules_enforce_stricter_limits() -> None:
    now = 100.0
    limiter = InMemoryRateLimiter(clock=lambda: now)
    guest_id = uuid4()
    regular_id = uuid4()

    # Guest upload limit: 2 per 60s
    upload_rules = guest_upload_rate_limit_rules(guest_id, limit=2, window_seconds=60)
    limiter.enforce(upload_rules, i18n_key="files.error.rate_limit_exceeded")
    limiter.enforce(upload_rules, i18n_key="files.error.rate_limit_exceeded")
    with pytest.raises(RateLimitExceededError) as exc_upload:
        limiter.enforce(upload_rules, i18n_key="files.error.rate_limit_exceeded")
    assert exc_upload.value.retry_after == 60
    assert exc_upload.value.i18n_key == "files.error.rate_limit_exceeded"

    # Regular user upload bucket is independent and allows far more
    reg_rules = upload_rate_limit_rules(regular_id)
    for _ in range(5):
        limiter.enforce(reg_rules)

    # Guest chat limit: 3 per 60s
    chat_rules = guest_chat_rate_limit_rules(guest_id, limit=3, window_seconds=60)
    for _ in range(3):
        limiter.enforce(chat_rules, i18n_key="chat.error.guest_rate_limit")
    with pytest.raises(RateLimitExceededError) as exc_chat:
        limiter.enforce(chat_rules, i18n_key="chat.error.guest_rate_limit")
    assert exc_chat.value.i18n_key == "chat.error.guest_rate_limit"

    # After window passes, guest can send again
    now += 61.0
    limiter.enforce(chat_rules, i18n_key="chat.error.guest_rate_limit")


def test_chat_concurrency_guard_allows_one_stream_per_guest() -> None:
    guard = ChatConcurrencyGuard()
    guest_a = uuid4()
    guest_b = uuid4()

    assert guard.try_acquire(guest_a) is True
    assert guard.try_acquire(guest_a) is False
    assert guard.try_acquire(guest_b) is True

    guard.release(guest_a)
    assert guard.try_acquire(guest_a) is True
    guard.release(guest_a)
    guard.release(guest_b)
