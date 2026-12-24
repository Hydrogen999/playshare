"""Live streams: who may go live, rooms, viewers. The video itself travels through LiveKit."""

from __future__ import annotations

import time
from datetime import datetime, timezone

from sqlalchemy.orm import Session

from app.models.monetize import LiveStream
from app.models.user import User
from app.services import livekit_token, ops
from app.services import money_rules as rules
from app.services.reel_streaks import are_friends  # noqa: F401  (kept for future "friends only" lives)
from app.services.safety import is_blocked
from app.services.userextra import verified_bulk
from app.services.verification import follower_count

HOST_TIMEOUT = 60.0      # seconds without a heartbeat from the host: the live is closed
VIEWER_TIMEOUT = 45.0    # seconds without a heartbeat from a viewer: they are counted out

_rooms: dict[str, dict[str, float]] = {}     # stream id -> {user id: last seen}
_host_seen: dict[str, float] = {}            # stream id -> last host heartbeat


class StreamError(Exception):
    def __init__(self, status_code: int, message: str):
        super().__init__(message)
        self.status_code, self.message = status_code, message


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt):
    dt = rules.aware(dt)
    return dt.isoformat() if dt else None


def members(stream_id: str) -> list[str]:
    room = _rooms.get(stream_id, {})
    cut = time.monotonic() - VIEWER_TIMEOUT
    for uid in [u for u, t in room.items() if t < cut]:
        room.pop(uid, None)
    return list(room)


def viewer_count(stream_id: str) -> int:
    return len(members(stream_id))


def eligibility(db: Session, user: User) -> dict:
    m = ops.get("money", db)
    followers = follower_count(db, user.id)
    verified = user.id in verified_bulk(db, [user.id])
    ok, reason = rules.can_go_live(followers, verified, m)
    return {"ok": ok, "reason": reason, "followers": followers, "needed_followers": m["live_min_followers"],
            "verified": verified, "needs_verified": False, "video_ready": livekit_token.configured()}


def view(db: Session, s: LiveStream, with_host: bool = True) -> dict:
    out = {"id": s.id, "host_id": s.host_id, "title": s.title, "started_at": _iso(s.started_at), "live": s.ended_at is None,
           "viewers": viewer_count(s.id), "peak_viewers": s.peak_viewers, "gifts_cents": s.gifts_cents}
    if with_host:
        h = db.get(User, s.host_id)
        out["host_username"] = h.username if h else "unknown"
        p = getattr(h, "profile", None) if h else None
        out["host_avatar_id"] = getattr(p, "avatar_id", None)
        out["host_avatar_url"] = getattr(p, "avatar_url", None)
    return out


def _close(db: Session, s: LiveStream, now: datetime) -> None:
    s.ended_at = now
    _rooms.pop(s.id, None)
    _host_seen.pop(s.id, None)


def prune(db: Session, now: datetime | None = None) -> list[LiveStream]:
    """Close lives whose host stopped sending heartbeats (phone died, app killed). Returns the ones just closed."""
    now = now or _now()
    closed = []
    for s in db.query(LiveStream).filter(LiveStream.ended_at.is_(None)).all():
        seen = _host_seen.get(s.id)
        if seen is None or time.monotonic() - seen > HOST_TIMEOUT:
            _close(db, s, now)
            closed.append(s)
    if closed:
        db.commit()
    return closed


def _active(db: Session, stream_id: str) -> LiveStream:
    s = db.get(LiveStream, stream_id)
    if s is None or s.ended_at is not None:
        raise StreamError(410, "This live has ended.")
    return s


def start(db: Session, host: User, title: str, now: datetime | None = None) -> dict:
    now = now or _now()
    if not livekit_token.configured():
        raise StreamError(503, "Live video is not set up yet. The app owner needs to add the live video keys.")
    from app.services.restrict import frozen
    if frozen(host, db):
        raise StreamError(403, "Live is paused on this account. Contact support.")
    e = eligibility(db, host)
    if not e["ok"]:
        raise StreamError(403, e["reason"])
    for old in db.query(LiveStream).filter(LiveStream.host_id == host.id, LiveStream.ended_at.is_(None)).all():
        _close(db, old, now)
    s = LiveStream(host_id=host.id, title=(title or "").strip()[:80] or f"{host.username} is live", room="pending", started_at=now)
    db.add(s)
    db.flush()
    s.room = f"zuno-{s.id}"
    _host_seen[s.id] = time.monotonic()
    _rooms[s.id] = {}
    db.commit()
    from app.config import settings
    return {"stream": view(db, s), "url": settings.LIVEKIT_URL,
            "token": livekit_token.make_token(host.id, host.username, s.room, can_publish=True)}


def join(db: Session, viewer: User, stream_id: str) -> dict:
    s = _active(db, stream_id)
    if s.host_id != viewer.id and is_blocked(db, s.host_id, viewer.id):
        raise StreamError(404, "This live is not available.")
    if s.host_id != viewer.id:
        _rooms.setdefault(s.id, {})[viewer.id] = time.monotonic()
        n = viewer_count(s.id)
        if n > s.peak_viewers:
            s.peak_viewers = n
            db.commit()
    from app.config import settings
    host = s.host_id == viewer.id
    return {"stream": view(db, s), "url": settings.LIVEKIT_URL,
            "token": livekit_token.make_token(viewer.id, viewer.username, s.room, can_publish=host) if livekit_token.configured() else ""}


def ping(db: Session, user: User, stream_id: str) -> dict:
    s = _active(db, stream_id)
    now = time.monotonic()
    if s.host_id == user.id:
        _host_seen[s.id] = now
    else:
        _rooms.setdefault(s.id, {})[user.id] = now
    return {"viewers": viewer_count(s.id), "gifts_cents": s.gifts_cents}


def leave(db: Session, user: User, stream_id: str) -> None:
    _rooms.get(stream_id, {}).pop(user.id, None)


def end(db: Session, host: User, stream_id: str, now: datetime | None = None) -> dict:
    now = now or _now()
    s = db.get(LiveStream, stream_id)
    if s is None or s.host_id != host.id:
        raise StreamError(404, "This live does not exist.")
    if s.ended_at is None:
        _close(db, s, now)
        db.commit()
    return {"id": s.id, "peak_viewers": s.peak_viewers, "gifts_cents": s.gifts_cents, "creator_cents": s.creator_cents,
            "minutes": max(1, int((rules.aware(s.ended_at) - rules.aware(s.started_at)).total_seconds() // 60))}


def live_now(db: Session, viewer: User) -> list[dict]:
    prune(db)
    out = []
    for s in db.query(LiveStream).filter(LiveStream.ended_at.is_(None)).order_by(LiveStream.started_at.desc()).limit(200).all():
        if s.host_id != viewer.id and is_blocked(db, s.host_id, viewer.id):
            continue
        out.append((s.host_id, view(db, s)))
    out.sort(key=lambda p: -p[1]["viewers"])
    from app.services.access import local_first
    return [v for _, v in local_first(db, viewer.id, out, lambda p: p[0])][:50]


def get_active(db: Session, stream_id: str) -> LiveStream:
    return _active(db, stream_id)
