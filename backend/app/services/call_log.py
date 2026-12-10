"""Call history. Every function is best-effort: a logging problem must never
break or delay a real call, so errors are logged and swallowed."""

from __future__ import annotations

import logging
from datetime import datetime, timezone

from sqlalchemy.orm import Session

from app.database import SessionLocal
from app.models.calls import CallLog
from app.models.user import User
from app.services.userextra import extras

logger = logging.getLogger(__name__)

FINAL = {"completed", "missed", "declined", "busy", "unavailable", "failed"}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _aware(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def start(caller_id: str, callee_id: str, is_video: bool) -> str | None:
    """A call began ringing. Returns the log id (or None if logging failed)."""
    try:
        with SessionLocal() as db:
            row = CallLog(caller_id=caller_id, callee_id=callee_id, is_video=bool(is_video), status="ringing")
            db.add(row)
            db.commit()
            return row.id
    except Exception:
        logger.exception("call log start failed")
        return None


def answered(log_id: str | None) -> None:
    if not log_id:
        return
    try:
        with SessionLocal() as db:
            row = db.get(CallLog, log_id)
            if row and row.answered_at is None:
                row.answered_at = _now()
                row.status = "answered"
                db.commit()
    except Exception:
        logger.exception("call log answered failed")


def finish(log_id: str | None, status: str) -> None:
    """The call is over. A call that was answered is always 'completed' and gets a duration."""
    if not log_id:
        return
    try:
        with SessionLocal() as db:
            row = db.get(CallLog, log_id)
            if not row or row.ended_at is not None:
                return
            now = _now()
            row.ended_at = now
            if row.answered_at is not None:
                row.status = "completed"
                row.duration_sec = max(0, int((now - _aware(row.answered_at)).total_seconds()))
            else:
                row.status = status if status in FINAL and status != "completed" else "failed"
            db.commit()
    except Exception:
        logger.exception("call log finish failed")


def record(caller_id: str, callee_id: str, is_video: bool, status: str) -> None:
    """A call that never rang (busy, offline): log it in one step."""
    try:
        with SessionLocal() as db:
            now = _now()
            db.add(CallLog(caller_id=caller_id, callee_id=callee_id, is_video=bool(is_video),
                           status=status, ended_at=now))
            db.commit()
    except Exception:
        logger.exception("call log record failed")


def history(db: Session, user_id: str, limit: int = 50) -> list[dict]:
    from sqlalchemy import or_

    limit = max(1, min(100, int(limit)))
    rows = (
        db.query(CallLog)
        .filter(or_(CallLog.caller_id == user_id, CallLog.callee_id == user_id))
        .order_by(CallLog.created_at.desc())
        .limit(limit)
        .all()
    )
    peer_ids = list({(r.callee_id if r.caller_id == user_id else r.caller_id) for r in rows})
    users = {u.id: u for u in db.query(User).filter(User.id.in_(peer_ids)).all()} if peer_ids else {}
    ex = extras(db, peer_ids)
    out = []
    for r in rows:
        outgoing = r.caller_id == user_id
        pid = r.callee_id if outgoing else r.caller_id
        u = users.get(pid)
        status = "failed" if r.status in ("ringing", "answered") else r.status   # never finished (server restart)
        out.append({
            "id": r.id,
            "direction": "outgoing" if outgoing else "incoming",
            "status": status,
            "is_video": r.is_video,
            "duration_sec": r.duration_sec,
            "created_at": _aware(r.created_at).isoformat(),
            "peer": {
                "id": pid,
                "username": u.username if u else "Deleted user",
                "avatar_id": (u.profile.avatar_id if (u and u.profile) else "fox"),
                "avatar_url": ex.get(pid, {}).get("avatar_url"),
                "is_verified": ex.get(pid, {}).get("is_verified", False),
            },
        })
    return out
