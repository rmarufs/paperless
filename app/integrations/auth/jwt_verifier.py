import json
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any
from uuid import UUID

import jwt
from jwt import PyJWK, PyJWKSet

from app.integrations.auth.types import AuthError, AuthErrorCode

logger = logging.getLogger(__name__)

JwksLoader = Callable[[], Awaitable[dict[str, Any]]]
ALLOWED_ASYMMETRIC_ALGORITHMS: frozenset[str] = frozenset({"ES256", "RS256"})


@dataclass(frozen=True, slots=True)
class DecodedAccessToken:
    user_id: UUID
    email: str
    first_name: str
    last_name: str
    profession: str


class JwksVerifier:
    def __init__(
        self,
        jwks_loader: JwksLoader,
        audience: str = "authenticated",
    ) -> None:
        self._jwks_loader = jwks_loader
        self._audience = audience
        self._cached_jwk_set: PyJWKSet | None = None

    async def _get_jwk_set(self, force_refresh: bool = False) -> PyJWKSet:
        if self._cached_jwk_set is None or force_refresh:
            raw_jwks = await self._jwks_loader()
            self._cached_jwk_set = PyJWKSet.from_dict(raw_jwks)
        return self._cached_jwk_set

    @staticmethod
    def _match_key(jwk_set: PyJWKSet, kid: str | None, token_alg: str) -> PyJWK | None:
        for key in jwk_set.keys:
            if kid is not None and key.key_id != kid:
                continue
            key_alg = key.algorithm_name
            if key_alg is not None and key_alg != token_alg:
                continue
            return key
        return None

    async def _resolve_signing_key(self, token: str) -> tuple[PyJWK, str]:
        try:
            unverified_header = jwt.get_unverified_header(token)
        except jwt.PyJWTError as exc:
            logger.debug("Malformed JWT header: %s", exc)
            raise AuthError(AuthErrorCode.INVALID_TOKEN, "Malformed JWT header") from exc

        token_alg = unverified_header.get("alg")
        if not isinstance(token_alg, str) or token_alg not in ALLOWED_ASYMMETRIC_ALGORITHMS:
            logger.debug("Unsupported JWT algorithm: %s", token_alg)
            raise AuthError(AuthErrorCode.INVALID_TOKEN, "Unsupported JWT algorithm")

        raw_kid = unverified_header.get("kid")
        kid = str(raw_kid) if raw_kid is not None else None
        jwk_set = await self._get_jwk_set(force_refresh=False)

        matched = self._match_key(jwk_set, kid, token_alg)
        if matched is not None:
            return matched, token_alg

        # Refresh cache once in case keys rotated
        jwk_set = await self._get_jwk_set(force_refresh=True)
        matched = self._match_key(jwk_set, kid, token_alg)
        if matched is not None:
            return matched, token_alg

        raise AuthError(AuthErrorCode.INVALID_TOKEN, "Signing key not found in JWKS")

    async def decode_access_token(self, access_token: str) -> DecodedAccessToken:
        if not access_token:
            raise AuthError(AuthErrorCode.INVALID_TOKEN, "Empty access token")

        signing_key, alg = await self._resolve_signing_key(access_token)

        try:
            payload: dict[str, Any] = jwt.decode(
                access_token,
                key=signing_key.key,
                algorithms=[alg],
                audience=self._audience,
                options={"require": ["exp", "sub", "aud"]},
            )
        except jwt.PyJWTError as exc:
            logger.debug("JWT verification failed: %s", exc)
            raise AuthError(AuthErrorCode.INVALID_TOKEN, "Invalid or expired access token") from exc

        raw_sub = payload.get("sub")
        try:
            user_id = UUID(str(raw_sub))
        except (ValueError, TypeError) as exc:
            raise AuthError(AuthErrorCode.INVALID_TOKEN, "Invalid subject in access token") from exc

        raw_meta = payload.get("user_metadata")
        meta: dict[str, Any] = raw_meta if isinstance(raw_meta, dict) else {}

        return DecodedAccessToken(
            user_id=user_id,
            email=str(payload.get("email") or ""),
            first_name=str(meta.get("first_name") or ""),
            last_name=str(meta.get("last_name") or ""),
            profession=str(meta.get("profession") or ""),
        )

    async def verify_access_token(self, access_token: str) -> UUID:
        decoded = await self.decode_access_token(access_token)
        return decoded.user_id


def jwk_dict_from_public_key(public_key: Any, kid: str, algorithm: str = "RS256") -> dict[str, Any]:
    algo_obj = jwt.get_algorithm_by_name(algorithm)
    raw_jwk = algo_obj.to_jwk(public_key, as_dict=True)
    jwk_data: dict[str, Any] = raw_jwk if isinstance(raw_jwk, dict) else json.loads(str(raw_jwk))
    jwk_data["kid"] = kid
    jwk_data["use"] = "sig"
    jwk_data["alg"] = algorithm
    return jwk_data
