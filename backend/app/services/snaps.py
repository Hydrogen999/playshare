"""Disappearing snaps between friends. The server decides; the app only draws."""

from __future__ import annotations

import json
from datetime import datetime, timezone

from sqlalchemy.orm import Session

from app.models.snap import Snap
from app.models.social import DirectMessage, Notification
from app.models.user import User
from app.services import snap_rules as rules
from app.services.media import BadMedia, sniff_media
from app.services.reel_streaks import are_friends
from app.services.safety import check_interaction, is_blocked


class SnapError(Exception):
    def __init__(self, status_code: int, message: str):
        super().__init__(message)
        self.status_code, self.message = status_code, message


def _now() -> datetime:
    return datetime.now(timezone.utc)


def view(s: Snap, now: datetime | None = None) -> dict:
    """Never contains the picture. Only who, what kind, and whether it is still waiting."""
    now = now or _now()
    return {"id": s.id, "sender_id": s.sender_id, "recipient_id": s.recipient_id, "kind": s.kind, "seconds": s.seconds,
            "state": rules.state(s.created_at, s.opened_at, s.view_until, s.data is not None, now),
            "created_at": rules.aware(s.created_at).isoformat()}


def _wipe(s: Snap) -> None:
    s.data = None


def create(db: Session, me: User, friend_id: str, data: bytes, filename: str, seconds, now: datetime | None = None) -> dict:
    now = now or _now()
    if friend_id == me.id:
        raise SnapError(400, "You cannot send a snap to yourself.")
    if not db.get(User, friend_id):
        raise SnapError(404, "User not found.")
    if not are_friends(db, me.id, friend_id):
        raise SnapError(403, "You can only send snaps to friends.")
    why = check_interaction(db, me.id, friend_id, "message")
    if why:
        raise SnapError(403, why)
    try:
        mime, _ext, kind = sniff_media(data, filename)
    except BadMedia as e:
        raise SnapError(400, str(e))
    if kind not in ("image", "video"):
        raise SnapError(400, "A snap must be a photo or a video.")
    if len(data) > (rules.MAX_VIDEO_BYTES if kind == "video" else rules.MAX_IMAGE_BYTES):
        raise SnapError(413, "That file is too big for a snap." if kind == "image" else "That video is too long or too big for a snap. Keep it under 15 seconds.")
    s = Snap(sender_id=me.id, recipient_id=friend_id, kind=kind, mime=mime, seconds=rules.seconds_ok(seconds), data=data, created_at=now)
    db.add(s)
    db.flush()
    mm = DirectMessage(sender_id=me.id, recipient_id=friend_id, content="Snap", media_url=f"snap:{s.id}")
    db.add(mm)
    db.flush()
    s.message_id = mm.id
    db.add(Notification(user_id=friend_id, type="dm", payload=json.dumps(
        {"from_id": me.id, "from_username": me.username, "message_id": mm.id, "preview": "Sent you a snap"})))
    purge(db, now)
    db.commit()
    from app.ws.dm import _dm_payload                                # imported here to avoid a circular import
    return {"snap": view(s, now), "message": _dm_payload(mm)}


def _load(db: Session, snap_id: str, lock: bool = False) -> Snap:
    q = db.query(Snap).filter(Snap.id == snap_id)
    if lock:
        q = q.with_for_update()
    s = q.first()
    if s is None:
        raise SnapError(404, "This snap does not exist.")
    return s


def get_for(db: Session, me: User, snap_id: str, now: datetime | None = None) -> dict:
    now = now or _now()
    s = _load(db, snap_id)
    if me.id not in (s.sender_id, s.recipient_id):
        raise SnapError(404, "This snap does not exist.")
    return view(s, now)


def open_snap(db: Session, me: User, snap_id: str, now: datetime | None = None) -> dict:
    """Recipient only. The first open starts the viewing window; a re-open inside the window (a retry after a
    bad connection) is allowed; after the window the picture is gone for good."""
    now = now or _now()
    s = _load(db, snap_id, lock=True)
    if s.recipient_id != me.id:
        raise SnapError(403, "This snap is not for you.")
    if is_blocked(db, s.sender_id, s.recipient_id):
        _wipe(s)
        db.commit()
        raise SnapError(410, "This snap is gone.")
    st = rules.state(s.created_at, s.opened_at, s.view_until, s.data is not None, now)
    if st == "expired":
        _wipe(s)
        db.commit()
        raise SnapError(410, "This snap has expired.")
    if st == "unopened":
        s.opened_at = now
        s.view_until = now + rules.window_for(s.kind, s.seconds)
        db.commit()
        first = True
    else:
        first = False
        if s.data is None or rules.aware(s.view_until) < now:
            _wipe(s)
            db.commit()
            raise SnapError(410, "You already opened this snap.")
    return {"first": first, "snap": view(s, now), "kind": s.kind, "seconds": s.seconds, "sender_id": s.sender_id}


def media(db: Session, me: User, snap_id: str, now: datetime | None = None) -> tuple[bytes, str]:
    now = now or _now()
    s = _load(db, snap_id, lock=True)
    if s.recipient_id != me.id:
        raise SnapError(403, "This snap is not for you.")
    if s.opened_at is None or s.data is None or rules.aware(s.view_until) < now:
        if s.data is not None and s.opened_at is not None:
            _wipe(s)
            db.commit()
        raise SnapError(410, "This snap is gone.")
    return bytes(s.data), s.mime


def done(db: Session, me: User, snap_id: str, now: datetime | None = None) -> dict:
    """The recipient finished looking: delete the picture from the server right now."""
    now = now or _now()
    s = _load(db, snap_id, lock=True)
    if s.recipient_id != me.id:
        raise SnapError(403, "This snap is not for you.")
    if s.opened_at is not None:
        _wipe(s)
        db.commit()
    return view(s, now)


def purge(db: Session, now: datetime | None = None) -> int:
    """Delete the picture of every snap whose time is up. The (empty) row stays so the chat can say 'Opened'."""
    now = now or _now()
    n = 0
    rows = db.query(Snap).filter(Snap.data.isnot(None)).filter(
        (Snap.view_until < now) | ((Snap.opened_at.is_(None)) & (Snap.created_at < now - rules.UNOPENED_KEEP))).all()
    for s in rows:
        _wipe(s)
        n += 1
    return n
