import logging
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import ec, rsa

from app.core.csrf import generate_csrf_token, is_origin_allowed, verify_csrf_token
from app.integrations.auth import (
    AuthError,
    AuthErrorCode,
    FakeAuthProvider,
    SupabaseAuthProvider,
)
from app.integrations.auth.jwt_verifier import jwk_dict_from_public_key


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


def _read_file_sync(path: Path) -> str:
    assert path.is_file()
    return path.read_text(encoding="utf-8")


async def test_fake_auth_file_persistence_scrypt_and_logged_links(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    store_file = tmp_path / "tmp" / "fake_auth.json"
    raw_password = "MySuperSecretPassword42!"

    p1 = FakeAuthProvider(store_path=store_file, app_base_url="http://localhost:8000")
    with caplog.at_level(logging.WARNING):
        reg_result = await p1.sign_up(
            email="anna@example.com",
            password=raw_password,
            first_name="Анна",
            last_name="Петрова",
            profession="Юрист",
        )

    file_text = _read_file_sync(store_file)
    assert raw_password not in file_text
    assert "password_salt" in file_text
    assert "password_hash" in file_text

    signup_token = p1.get_signup_token_hash("anna@example.com")
    assert signup_token is not None
    expected_signup_url = (
        f"http://localhost:8000/auth/confirm?token_hash={signup_token}&type=signup"
    )
    assert any(
        "anna@example.com" in rec.message and expected_signup_url in rec.message
        for rec in caplog.records
    )

    # Second provider instance reading the same store file sees the user and shares signing keys
    p2 = FakeAuthProvider(store_path=store_file, app_base_url="http://localhost:8000")
    session_p2 = await p2.verify_email_link(signup_token, "signup")
    assert session_p2.user.user_id == reg_result.user.user_id
    assert session_p2.user.first_name == "Анна"

    # p1 accepts token issued by p2, and p2 accepts token issued by p1
    assert await p1.get_user_id(session_p2.access_token) == reg_result.user.user_id
    session_p1 = await p1.sign_in("anna@example.com", raw_password)
    assert await p2.get_user_id(session_p1.access_token) == reg_result.user.user_id

    caplog.clear()
    with caplog.at_level(logging.WARNING):
        await p2.send_password_reset("anna@example.com")

    recovery_token = p1.get_recovery_token_hash("anna@example.com")
    assert recovery_token is not None
    expected_recovery_url = (
        f"http://localhost:8000/auth/confirm?token_hash={recovery_token}&type=recovery"
    )
    assert any(
        "anna@example.com" in rec.message and expected_recovery_url in rec.message
        for rec in caplog.records
    )


async def test_fake_auth_without_store_path_creates_no_file(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.chdir(tmp_path)
    provider = FakeAuthProvider()
    await provider.sign_up(
        email="inmemory@example.com",
        password="password123",
        first_name="Иван",
        last_name="Иванов",
        profession="Инженер",
    )
    token_hash = provider.get_signup_token_hash("inmemory@example.com")
    assert token_hash is not None
    await provider.verify_email_link(token_hash, "signup")
    assert os.listdir(tmp_path) == []


def _make_jwt_claims(user_id_str: str, *, expires_delta_seconds: int = 3600) -> dict[str, Any]:
    now = datetime.now(UTC)
    return {
        "sub": user_id_str,
        "aud": "authenticated",
        "email": "user@example.com",
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(seconds=expires_delta_seconds)).timestamp()),
        "user_metadata": {
            "first_name": "Анна",
            "last_name": "Петрова",
            "profession": "Юрист",
        },
    }


@pytest.mark.parametrize("algorithm", ["ES256", "RS256"])
async def test_supabase_jwks_verifies_es256_and_rs256_via_mock_transport(
    algorithm: str,
) -> None:
    if algorithm == "ES256":
        private_key: Any = ec.generate_private_key(ec.SECP256R1())
        foreign_key: Any = ec.generate_private_key(ec.SECP256R1())
        kid = "supabase-ec-key-1"
    else:
        private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        foreign_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        kid = "supabase-rsa-key-1"

    jwk_entry = jwk_dict_from_public_key(private_key.public_key(), kid=kid, algorithm=algorithm)
    jwks_requests = 0

    def _handler(request: httpx.Request) -> httpx.Response:
        nonlocal jwks_requests
        assert request.url.path == "/auth/v1/.well-known/jwks.json"
        jwks_requests += 1
        return httpx.Response(status_code=200, json={"keys": [jwk_entry]})

    provider = SupabaseAuthProvider(
        supabase_url="https://paperless-dev.supabase.co",
        supabase_anon_key="test-anon-key",
        app_base_url="https://paperless.onrender.com",
        transport=httpx.MockTransport(_handler),
    )

    user_id = uuid4()
    valid_token = jwt.encode(
        _make_jwt_claims(str(user_id)),
        private_key,
        algorithm=algorithm,
        headers={"kid": kid},
    )

    assert await provider.get_user_id(valid_token) == user_id
    # Second verification reuses cached JWKS
    assert await provider.get_user_id(valid_token) == user_id
    assert jwks_requests == 1

    # Foreign signature is rejected
    foreign_token = jwt.encode(
        _make_jwt_claims(str(user_id)),
        foreign_key,
        algorithm=algorithm,
        headers={"kid": kid},
    )
    with pytest.raises(AuthError) as exc_foreign:
        await provider.get_user_id(foreign_token)
    assert exc_foreign.value.code == AuthErrorCode.INVALID_TOKEN

    # Symmetric HS256 token is rejected (algorithm confusion guard)
    hs256_token = jwt.encode(
        _make_jwt_claims(str(user_id)),
        "some-symmetric-secret-32-bytes-long",
        algorithm="HS256",
        headers={"kid": kid},
    )
    with pytest.raises(AuthError) as exc_hs256:
        await provider.get_user_id(hs256_token)
    assert exc_hs256.value.code == AuthErrorCode.INVALID_TOKEN


async def test_supabase_signup_empty_identities_maps_to_user_already_exists() -> None:
    def _handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/auth/v1/signup"
        assert (
            request.url.params.get("redirect_to") == "https://paperless.onrender.com/auth/confirm"
        )
        return httpx.Response(
            status_code=200,
            json={
                "id": str(uuid4()),
                "email": "existing@example.com",
                "identities": [],
            },
        )

    provider = SupabaseAuthProvider(
        supabase_url="https://paperless-dev.supabase.co",
        supabase_anon_key="test-anon-key",
        app_base_url="https://paperless.onrender.com",
        transport=httpx.MockTransport(_handler),
    )

    with pytest.raises(AuthError) as exc_info:
        await provider.sign_up(
            email="existing@example.com",
            password="Password123!",
            first_name="Анна",
            last_name="Петрова",
            profession="Юрист",
        )
    assert exc_info.value.code == AuthErrorCode.USER_ALREADY_EXISTS


async def test_supabase_refresh_token_already_used_maps_to_invalid_token() -> None:
    def _handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            status_code=400,
            json={"error_code": "refresh_token_already_used", "msg": "Already used"},
        )

    provider = SupabaseAuthProvider(
        supabase_url="https://paperless-dev.supabase.co",
        supabase_anon_key="test-anon-key",
        app_base_url="https://paperless.onrender.com",
        transport=httpx.MockTransport(_handler),
    )

    with pytest.raises(AuthError) as exc_info:
        await provider.refresh("used-refresh-token")
    assert exc_info.value.code == AuthErrorCode.INVALID_TOKEN


async def test_fake_auth_sign_in_anonymous_jwt_refresh_and_disk_persistence(
    tmp_path: Path,
) -> None:
    store_file = tmp_path / "fake_auth.json"
    provider = FakeAuthProvider(store_path=store_file, app_base_url="http://localhost:8000")

    guest1 = await provider.sign_in_anonymous()
    guest2 = await provider.sign_in_anonymous()

    assert guest1.user.is_anonymous is True
    assert guest1.user.email == ""
    assert guest1.user.first_name == ""
    assert guest1.user.user_id != guest2.user.user_id

    decoded1 = await provider.decode_access_token(guest1.access_token)
    assert decoded1.user_id == guest1.user.user_id
    assert decoded1.is_anonymous is True

    # Regular user token decodes with is_anonymous=False
    regular_user = provider.seed_confirmed_user(
        email="regular@example.com",
        password="password123",
    )
    regular_session = await provider.sign_in("regular@example.com", "password123")
    decoded_regular = await provider.decode_access_token(regular_session.access_token)
    assert decoded_regular.user_id == regular_user.user_id
    assert decoded_regular.is_anonymous is False

    # Anonymous user cannot sign in with empty email/password
    with pytest.raises(AuthError) as exc_empty:
        await provider.sign_in("", "")
    assert exc_empty.value.code == AuthErrorCode.INVALID_CREDENTIALS

    # Second provider loading from disk preserves anonymous flag and refreshes properly
    provider2 = FakeAuthProvider(store_path=store_file, app_base_url="http://localhost:8000")
    refreshed = await provider2.refresh(guest1.refresh_token)
    assert refreshed.user.user_id == guest1.user.user_id
    assert refreshed.user.is_anonymous is True
    decoded_refreshed = await provider2.decode_access_token(refreshed.access_token)
    assert decoded_refreshed.user_id == guest1.user.user_id
    assert decoded_refreshed.is_anonymous is True


@pytest.mark.parametrize(
    ("claim_value", "expected"),
    [
        (True, True),
        (False, False),
        ("true", False),
        (1, False),
        (None, False),
    ],
)
async def test_supabase_jwt_verifier_parses_is_anonymous_claim_strictly(
    claim_value: Any,
    expected: bool,
) -> None:
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    kid = "anon-rsa-key-1"
    jwk_entry = jwk_dict_from_public_key(private_key.public_key(), kid=kid, algorithm="RS256")

    def _handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(status_code=200, json={"keys": [jwk_entry]})

    provider = SupabaseAuthProvider(
        supabase_url="https://paperless-dev.supabase.co",
        supabase_anon_key="test-anon-key",
        app_base_url="http://localhost:8000",
        transport=httpx.MockTransport(_handler),
    )

    user_id = uuid4()
    claims = _make_jwt_claims(str(user_id))
    if claim_value is not None:
        claims["is_anonymous"] = claim_value
    token = jwt.encode(claims, private_key, algorithm="RS256", headers={"kid": kid})

    decoded = await provider.decode_access_token(token)
    assert decoded.user_id == user_id
    assert decoded.is_anonymous is expected


async def test_supabase_sign_in_anonymous_calls_signup_with_empty_body() -> None:
    guest_id = uuid4()

    def _handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "POST"
        assert request.url.path == "/auth/v1/signup"
        assert request.headers.get("apikey") == "test-anon-key"
        assert request.content == b"{}"
        return httpx.Response(
            status_code=200,
            json={
                "access_token": "anon-access-token",
                "refresh_token": "anon-refresh-token",
                "expires_in": 3600,
                "user": {
                    "id": str(guest_id),
                    "email": "",
                    "is_anonymous": True,
                    "user_metadata": {},
                },
            },
        )

    provider = SupabaseAuthProvider(
        supabase_url="https://paperless-dev.supabase.co",
        supabase_anon_key="test-anon-key",
        app_base_url="http://localhost:8000",
        transport=httpx.MockTransport(_handler),
    )

    session = await provider.sign_in_anonymous()
    assert session.access_token == "anon-access-token"
    assert session.refresh_token == "anon-refresh-token"
    assert session.user.user_id == guest_id
    assert session.user.is_anonymous is True
    assert session.user.email == ""


async def test_supabase_sign_in_anonymous_disabled_maps_to_service_unavailable() -> None:
    def _handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            status_code=422,
            json={
                "error_code": "anonymous_provider_disabled",
                "msg": "Anonymous sign-ins are disabled",
            },
        )

    provider = SupabaseAuthProvider(
        supabase_url="https://paperless-dev.supabase.co",
        supabase_anon_key="test-anon-key",
        app_base_url="http://localhost:8000",
        transport=httpx.MockTransport(_handler),
    )

    with pytest.raises(AuthError) as exc_info:
        await provider.sign_in_anonymous()
    assert exc_info.value.code == AuthErrorCode.SERVICE_UNAVAILABLE
