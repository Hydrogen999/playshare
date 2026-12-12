"""IP address log for the admin dashboard.

* Written on sign-up, login and when the chat connects (at most once per 30 minutes
  per account + address, so it does not fill the database).
* Only administrators can read it (see routers/admin.py).
* Rows are deleted after 180 days.
* Every function is best-effort: a logging problem must never block a user.
"""

from __future__ import annotations

import ipaddress
import logging
import random
import time
from datetime import datetime, timedelta, timezone

from app.database import SessionLocal
from app.models.admin_log import LoginEvent

logger = logging.getLogger(__name__)

RETENTION_DAYS = 180
THROTTLE_SECONDS = 30 * 60

_recent: dict[tuple[str, str, str], float] = {}


def pick_ip(forwarded: str | None, client_host: str | None) -> str:
    """The address we store: the first one in X-Forwarded-For (what the proxy says the
    visitor's address is), otherwise the direct connection. Junk is ignored."""
    for cand in ((forwarded or "").split(",")[0].strip(), (client_host or "").strip()):
        if not cand:
            continue
        try:
            return str(ipaddress.ip_address(cand))
        except ValueError:
            continue
    return "unknown"


def record(user_id: str, forwarded: str | None, client_host: str | None, user_agent: str | None, event: str) -> None:
    try:
        ip = pick_ip(forwarded, client_host)
        key = (user_id, ip, event)
        now = time.monotonic()
        last = _recent.get(key)
        if last is not None and now - last < THROTTLE_SECONDS:
            return
        _recent[key] = now
        if len(_recent) > 20000:                       # keep memory bounded
            for k in list(_recent)[:5000]:
                _recent.pop(k, None)
        with SessionLocal() as db:
            db.add(LoginEvent(user_id=user_id, ip=ip, forwarded=(forwarded or "")[:255],
                              user_agent=(user_agent or "")[:255], event=event))
            if random.random() < 0.02:                 # now and then, delete old rows
                cutoff = datetime.now(timezone.utc) - timedelta(days=RETENTION_DAYS)
                db.query(LoginEvent).filter(LoginEvent.created_at < cutoff).delete(synchronize_session=False)
            db.commit()
    except Exception:
        logger.exception("ip log failed")


def record_request(user_id: str, request, event: str) -> None:
    """For normal web requests (register / login)."""
    record(user_id, request.headers.get("x-forwarded-for"),
           request.client.host if request.client else None,
           request.headers.get("user-agent"), event)


def record_socket(user_id: str, ws, event: str = "connect") -> None:
    """For the chat WebSocket."""
    record(user_id, ws.headers.get("x-forwarded-for"),
           ws.client.host if ws.client else None,
           ws.headers.get("user-agent"), event)
