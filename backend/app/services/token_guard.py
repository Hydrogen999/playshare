"""Revoking login tokens ("log out everywhere", password reset).

Tokens are stateless, so we keep one timestamp per account: any token issued before it is
refused. The timestamp is cached for 30 seconds so this adds almost no database load."""

from __future__ import annotations

import time
from datetime import datetime, timezone

from sqlalchemy.orm import Session

from app.models.security_state import UserSecurity

TTL_SECONDS = 30
_cache: dict[str, tuple[float, int | None]] = {}


def _epoch(dt: datetime | None) -> int | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return int(dt.timestamp())


def valid_after(db: Session, user_id: str) -> int | None:
    now = time.monotonic()
    hit = _cache.get(user_id)
    if hit and now - hit[0] < TTL_SECONDS:
        return hit[1]
    row = db.get(UserSecurity, user_id)
    va = _epoch(row.tokens_valid_after) if row else None
    if len(_cache) > 20000:
        for k in list(_cache)[:5000]:
            _cache.pop(k, None)
    _cache[user_id] = (now, va)
    return va


def token_ok(db: Session, user_id: str, iat) -> bool:
    """False when this token was issued before the account's last revocation."""
    va = valid_after(db, user_id)
    if va is None:
        return True
    try:
        return iat is not None and int(iat) >= va
    except (TypeError, ValueError):
        return False


def revoke_all(db: Session, user_id: str) -> None:
    row = db.get(UserSecurity, user_id)
    if row is None:
        row = UserSecurity(user_id=user_id)
        db.add(row)
    row.tokens_valid_after = datetime.now(timezone.utc)
    db.commit()
    _cache.pop(user_id, None)
