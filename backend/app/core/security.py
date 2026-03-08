import hashlib
import secrets
from datetime import UTC, datetime, timedelta
from hmac import compare_digest
from typing import Any

import jwt

from app.core.config import settings


class AuthError(Exception):
    pass


def utcnow() -> datetime:
    return datetime.now(UTC)


def hash_value(value: str) -> str:
    salted = f"{settings.jwt_secret}:{value}".encode("utf-8")
    return hashlib.sha256(salted).hexdigest()


def hash_password(password: str) -> str:
    iterations = 210_000
    salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), iterations)
    return f"pbkdf2_sha256${iterations}${salt}${digest.hex()}"


def verify_password(password: str, hashed: str) -> bool:
    try:
        algo, iterations_raw, salt, digest_hex = hashed.split("$", maxsplit=3)
    except ValueError:
        return False
    if algo != "pbkdf2_sha256":
        return False

    iterations = int(iterations_raw)
    expected = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), iterations)
    return compare_digest(expected.hex(), digest_hex)


def generate_numeric_code(length: int) -> str:
    min_value = 10 ** (length - 1)
    max_value = (10**length) - 1
    return str(secrets.randbelow(max_value - min_value + 1) + min_value)


def _create_token(payload: dict[str, Any], expires_in_seconds: int) -> tuple[str, int]:
    exp = utcnow() + timedelta(seconds=expires_in_seconds)
    token_payload = {
        **payload,
        "exp": int(exp.timestamp()),
        "iat": int(utcnow().timestamp()),
    }
    token = jwt.encode(token_payload, settings.jwt_secret, algorithm=settings.jwt_algorithm)
    return token, expires_in_seconds


def create_access_token(client_id: str, inn: str) -> tuple[str, int]:
    return _create_token(
        {
            "sub": client_id,
            "inn": inn,
            "typ": "access",
        },
        settings.access_token_ttl_seconds,
    )


def create_admin_access_token(
    admin_user_id: str,
    username: str,
    roles: list[str],
    permissions: list[str],
) -> tuple[str, int]:
    return _create_token(
        {
            "sub": admin_user_id,
            "username": username,
            "roles": roles,
            "perms": permissions,
            "typ": "admin_access",
        },
        settings.admin_access_token_ttl_seconds,
    )


def create_refresh_token_value() -> str:
    return secrets.token_urlsafe(48)


def _decode_token(token: str) -> dict[str, Any]:
    try:
        return jwt.decode(token, settings.jwt_secret, algorithms=[settings.jwt_algorithm])
    except jwt.PyJWTError as exc:
        raise AuthError("invalid_token") from exc


def decode_access_token(token: str) -> dict[str, Any]:
    payload = _decode_token(token)
    if payload.get("typ") not in {"access", "client_access"}:
        raise AuthError("invalid_token_type")
    if "sub" not in payload or "inn" not in payload:
        raise AuthError("invalid_payload")
    return payload


def decode_admin_access_token(token: str) -> dict[str, Any]:
    payload = _decode_token(token)
    if payload.get("typ") != "admin_access":
        raise AuthError("invalid_token_type")
    if "sub" not in payload or "username" not in payload:
        raise AuthError("invalid_payload")
    return payload
