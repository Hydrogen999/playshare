"""Two-factor codes (TOTP, RFC 6238) using only the Python standard library.

Works with Google Authenticator, Microsoft Authenticator, Authy, 1Password, etc.

The secret is NOT stored in the database. It is derived from the server's SECRET_KEY plus the
admin's id and a "version" number, so a stolen database copy reveals nothing. To reset an
admin's 2FA, raise the version (and they enrol again).
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import struct
import time
from urllib.parse import quote

STEP_SECONDS = 30
DIGITS = 6


def derive_secret(server_key: str, user_id: str, version: int) -> bytes:
    msg = f"admin-totp|{user_id}|{int(version)}".encode()
    return hmac.new(server_key.encode(), msg, hashlib.sha256).digest()[:20]


def b32(secret: bytes) -> str:
    return base64.b32encode(secret).decode().rstrip("=")


def code_for_step(secret: bytes, step: int, digits: int = DIGITS) -> str:
    mac = hmac.new(secret, struct.pack(">Q", step), hashlib.sha1).digest()
    off = mac[-1] & 0x0F
    value = (struct.unpack(">I", mac[off:off + 4])[0] & 0x7FFFFFFF) % (10 ** digits)
    return str(value).zfill(digits)


def current_step(now: float | None = None) -> int:
    return int((time.time() if now is None else now) // STEP_SECONDS)


def verify(secret: bytes, code: str, *, now: float | None = None, window: int = 1,
           last_used_step: int | None = None) -> int | None:
    """Returns the step the code belongs to when it is valid, otherwise None.
    A code can only be used once: a step <= last_used_step is refused (replay protection)."""
    code = "".join(ch for ch in str(code or "") if ch.isdigit())
    if len(code) != DIGITS:
        return None
    base = current_step(now)
    for delta in range(-window, window + 1):
        step = base + delta
        if last_used_step is not None and step <= last_used_step:
            continue
        if hmac.compare_digest(code_for_step(secret, step), code):
            return step
    return None


def otpauth_uri(secret: bytes, account: str, issuer: str = "Zuno Admin") -> str:
    return (f"otpauth://totp/{quote(issuer)}:{quote(account)}?secret={b32(secret)}"
            f"&issuer={quote(issuer)}&algorithm=SHA1&digits={DIGITS}&period={STEP_SECONDS}")


# ---- one-time recovery codes (for a lost phone) ----
_ALPHABET = "23456789abcdefghjkmnpqrstuvwxyz"       # no 0/1/i/l/o to avoid mix-ups


def new_recovery_codes(n: int = 8) -> list[str]:
    return ["".join(secrets.choice(_ALPHABET) for _ in range(4)) + "-" +
            "".join(secrets.choice(_ALPHABET) for _ in range(4)) for _ in range(n)]


def normalize_recovery(code: str) -> str:
    return "".join(ch for ch in str(code or "").lower() if ch.isalnum())


def hash_recovery(server_key: str, user_id: str, code: str) -> str:
    return hmac.new(server_key.encode(), f"recovery|{user_id}|{normalize_recovery(code)}".encode(),
                    hashlib.sha256).hexdigest()


def use_recovery(server_key: str, user_id: str, code: str, hashes: list[str]) -> list[str] | None:
    """If `code` is one of the stored hashes, returns the list WITHOUT it (it is now spent)."""
    if len(normalize_recovery(code)) != 8:
        return None
    h = hash_recovery(server_key, user_id, code)
    for i, stored in enumerate(hashes):
        if hmac.compare_digest(stored, h):
            return hashes[:i] + hashes[i + 1:]
    return None
