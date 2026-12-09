"""Security helpers for the admin console (standard library only).

* Tokens are signed with HMAC-SHA256 and expire quickly.
* Two-factor codes are standard TOTP (works with Google Authenticator / Authy).
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import struct
import time


def _b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def _unb64(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def make_token(admin_id: str, secret: str, ttl_seconds: int, now: float | None = None) -> str:
    now = now if now is not None else time.time()
    payload = {"a": admin_id, "exp": int(now + ttl_seconds), "n": secrets.token_hex(6)}
    body = _b64(json.dumps(payload, separators=(",", ":")).encode())
    sig = _b64(hmac.new(secret.encode(), body.encode(), hashlib.sha256).digest())
    return f"{body}.{sig}"


def read_token(token: str, secret: str, now: float | None = None) -> str | None:
    """Returns the admin id, or None if the token is forged, damaged or expired."""
    now = now if now is not None else time.time()
    try:
        body, sig = token.split(".")
        good = _b64(hmac.new(secret.encode(), body.encode(), hashlib.sha256).digest())
        if not hmac.compare_digest(sig, good):
            return None
        p = json.loads(_unb64(body))
        return p["a"] if p["exp"] > now else None
    except Exception:
        return None


def new_totp_secret() -> str:
    return base64.b32encode(secrets.token_bytes(20)).decode().rstrip("=")


def totp_code(secret_b32: str, t: float | None = None, step: int = 30, digits: int = 6) -> str:
    t = t if t is not None else time.time()
    key = base64.b32decode(secret_b32 + "=" * (-len(secret_b32) % 8), casefold=True)
    counter = struct.pack(">Q", int(t // step))
    h = hmac.new(key, counter, hashlib.sha1).digest()
    o = h[-1] & 0x0F
    n = (struct.unpack(">I", h[o:o + 4])[0] & 0x7FFFFFFF) % (10 ** digits)
    return str(n).zfill(digits)


def verify_totp(secret_b32: str, code: str, t: float | None = None, window: int = 1) -> bool:
    code = (code or "").strip().replace(" ", "")
    if not (code.isdigit() and len(code) == 6):
        return False
    t = t if t is not None else time.time()
    return any(hmac.compare_digest(totp_code(secret_b32, t + d * 30), code) for d in range(-window, window + 1))


def otpauth_uri(email: str, secret_b32: str, issuer: str = "Zuno Console") -> str:
    return f"otpauth://totp/{issuer}:{email}?secret={secret_b32}&issuer={issuer}"


def strong_password(pw: str) -> str | None:
    """Returns a problem description, or None if the password is acceptable."""
    if len(pw) < 12:
        return "Use at least 12 characters."
    if not (any(c.islower() for c in pw) and any(c.isupper() for c in pw) and any(c.isdigit() for c in pw)):
        return "Use upper and lower case letters and a number."
    return None
