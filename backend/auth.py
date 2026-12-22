"""
auth.py — Local account and token helpers for the central console.

Uses scrypt for password hashes and SHA-256 for stored session, enrollment,
and agent tokens. Plain tokens are returned once and never stored.
"""

import base64
import hashlib
import hmac
import re
import secrets
from typing import Optional

PASSWORD_MIN_LENGTH = 12
_ROLES = ("admin", "operator", "viewer")
_CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
_CODE_RE = re.compile(r"[^A-Z0-9]")


def validate_password(password: str) -> None:
    if not isinstance(password, str) or len(password) < PASSWORD_MIN_LENGTH:
        raise ValueError(
            f"Password must be at least {PASSWORD_MIN_LENGTH} characters long."
        )


def validate_role(role: str) -> str:
    if role not in _ROLES:
        raise ValueError("Role must be admin, operator, or viewer.")
    return role


def hash_password(password: str) -> str:
    validate_password(password)
    salt = secrets.token_bytes(16)
    n, r, p = 2 ** 14, 8, 1
    derived = hashlib.scrypt(
        password.encode("utf-8"), salt=salt, n=n, r=r, p=p, dklen=32
    )
    return "scrypt${}${}${}${}${}".format(
        n,
        r,
        p,
        base64.urlsafe_b64encode(salt).decode("ascii"),
        base64.urlsafe_b64encode(derived).decode("ascii"),
    )


def verify_password(password: str, stored: str) -> bool:
    try:
        scheme, n_s, r_s, p_s, salt_s, hash_s = stored.split("$")
        if scheme != "scrypt":
            return False
        salt = base64.urlsafe_b64decode(salt_s.encode("ascii"))
        expected = base64.urlsafe_b64decode(hash_s.encode("ascii"))
        actual = hashlib.scrypt(
            password.encode("utf-8"),
            salt=salt,
            n=int(n_s),
            r=int(r_s),
            p=int(p_s),
            dklen=len(expected),
        )
        return hmac.compare_digest(actual, expected)
    except (ValueError, TypeError):
        return False


def new_token(prefix: str = "") -> str:
    return f"{prefix}{secrets.token_urlsafe(32)}"


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def new_enrollment_code() -> tuple[str, str]:
    """Return (formatted_code, normalized_code) for a one-time enrollment code."""
    raw = "".join(secrets.choice(_CODE_ALPHABET) for _ in range(12))
    normalized = raw
    formatted = f"{raw[0:4]}-{raw[4:8]}-{raw[8:12]}"
    return formatted, normalized


def normalize_enrollment_code(code: str) -> str:
    return _CODE_RE.sub("", str(code).upper())


def role_at_least(user_role: str, minimum: str) -> bool:
    rank = {"viewer": 1, "operator": 2, "admin": 3}
    return rank.get(user_role, 0) >= rank.get(minimum, 99)


def optional_str(value: object, max_len: int = 200) -> Optional[str]:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    return text[:max_len]
