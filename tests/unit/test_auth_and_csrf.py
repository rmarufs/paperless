from typing import Any
from uuid import uuid4

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from app.core.csrf import generate_csrf_token, is_origin_allowed, verify_csrf_token
from app.integrations.auth import (
    AuthError,
    AuthErrorCode,
    FakeAuthProvider,
    SupabaseAuthProvider,
)


async def test_jwt_verification_valid_foreign_signature_expired_wrong_aud() -> None:
    provider = FakeAuthProvider()
    user_id = uuid4()

    # 1. Valid token
    valid_token = provider.issue_access_token(user_id)
    verified_id = await provider.get_user_id(valid_token)
    assert verified_id == user_id

    # 2. Foreign signature (signed with another RSA key)
    foreign_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    foreign_token = provider.issue_access_token(user_id, private_key=foreign_key)
    with pytest.raises(AuthError) as exc_foreign:
        await provider.get_user_id(foreign_token)
    assert exc_foreign.value.code == AuthErrorCode.INVALID_TOKEN

    # 3. Expired token
    expired_token = provider.issue_access_token(user_id, expires_delta_seconds=-30)
    with pytest.raises(AuthError) as exc_expired:
        await provider.get_user_id(expired_token)
    assert exc_expired.value.code == AuthErrorCode.INVALID_TOKEN

    # 4. Wrong audience (aud != "authenticated")
    wrong_aud_token = provider.issue_access_token(user_id, audience="other_audience")
    with pytest.raises(AuthError) as exc_aud:
        await provider.get_user_id(wrong_aud_token)
    assert exc_aud.value.code == AuthErrorCode.INVALID_TOKEN


@pytest.mark.parametrize(
    ("status_code", "response_json", "expected_code"),
    [
        (
            400,
            {"error_code": "invalid_credentials", "msg": "Invalid login credentials"},
            AuthErrorCode.INVALID_CREDENTIALS,
        ),
        (
            400,
            {"error_code": "email_not_confirmed", "msg": "Email not confirmed"},
            AuthErrorCode.EMAIL_NOT_CONFIRMED,
        ),
        (
            422,
            {"error_code": "user_already_exists", "msg": "User already registered"},
            AuthErrorCode.USER_ALREADY_EXISTS,
        ),
        (
            422,
            {
                "error_code": "weak_password",
                "msg": "Password should be at least 8 characters.",
            },
            AuthErrorCode.WEAK_PASSWORD,
        ),
        (
            429,
            {"error_code": "over_request_rate_limit", "msg": "Too many requests"},
            AuthErrorCode.RATE_LIMIT_EXCEEDED,
        ),
        (
            503,
            {"msg": "Upstream database unavailable"},
            AuthErrorCode.SERVICE_UNAVAILABLE,
        ),
    ],
)
async def test_supabase_error_mapping_via_mock_transport(
    status_code: int,
    response_json: dict[str, Any],
    expected_code: AuthErrorCode,
) -> None:
    def _handler(request: httpx.Request) -> httpx.Response:
        assert request.headers.get("apikey") == "test-anon-key"
        return httpx.Response(status_code=status_code, json=response_json)

    provider = SupabaseAuthProvider(
        supabase_url="https://paperless-dev.supabase.co",
        supabase_anon_key="test-anon-key",
        app_base_url="http://localhost:8000",
        transport=httpx.MockTransport(_handler),
    )

    with pytest.raises(AuthError) as exc_info:
        await provider.sign_in("user@example.com", "password123")
    assert exc_info.value.code == expected_code


async def test_supabase_network_failure_maps_to_service_unavailable() -> None:
    def _failing_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("Connection refused", request=request)

    provider = SupabaseAuthProvider(
        supabase_url="https://paperless-dev.supabase.co",
        supabase_anon_key="test-anon-key",
        app_base_url="http://localhost:8000",
        transport=httpx.MockTransport(_failing_handler),
    )

    with pytest.raises(AuthError) as exc_info:
        await provider.sign_in("user@example.com", "password123")
    assert exc_info.value.code == AuthErrorCode.SERVICE_UNAVAILABLE


def test_csrf_token_generation_and_verification() -> None:
    secret = "a" * 32
    token = generate_csrf_token(secret)

    assert verify_csrf_token(token, secret) is True
    assert verify_csrf_token(token, "b" * 32) is False
    assert verify_csrf_token(f"{token}tampered", secret) is False
    assert verify_csrf_token("malformed-without-dot", secret) is False
    assert verify_csrf_token("", secret) is False
    assert verify_csrf_token(None, secret) is False


def test_origin_validation() -> None:
    base_url = "http://localhost:8000"
    assert is_origin_allowed(None, base_url) is True
    assert is_origin_allowed("http://localhost:8000", base_url) is True
    assert is_origin_allowed("http://localhost:8000/some/path", base_url) is True
    assert is_origin_allowed("https://localhost:8000", base_url) is False
    assert is_origin_allowed("http://evil.example.com", base_url) is False
