"""Live location sharing between friends. The server decides everything; the app only draws it."""

from __future__ import annotations

import json
from datetime import datetime, timezone

from sqlalchemy import or_
from sqlalchemy.orm import Session

from app.models.live_location import LiveShare
from app.models.social import DirectMessage, Notification
from app.models.user import User
from app.services import live_location_rules as rules
from app.services.reel_streaks import are_friends
from app.services.safety import check_interaction, is_blocked


class LiveError(Exception):
    def __init__(self, status_code: int, message: str):
        super().__init__(message)
        self.status_code, self.message = status_code, message


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt):
    dt = rules.aware(dt)
    return dt.isoformat() if dt else None


def view(db: Session, s: LiveShare, now: datetime | None = None) -> dict:
    """What a phone is allowed to see. Once a share is over there are no coordinates in it at all."""
    now = now or _now()
    active = rules.is_active(s.ended_at, s.expires_at, now)
    owner = db.get(User, s.owner_id)
    rec = db.get(User, s.recipient_id)
    out = {
        "id": s.id, "owner_id": s.owner_id, "owner_username": owner.username if owner else "unknown",
        "recipient_id": s.recipient_id, "recipient_username": rec.username if rec else "unknown", "active": active,
        "started_at": _iso(s.created_at), "expires_at": _iso(s.expires_at), "ended_at": _iso(s.ended_at),
        "lat": None, "lng": None, "heading": None, "speed": None, "accuracy": None,
        "updated_at": None, "stale": False, "destination": None,
    }
    if not active or s.lat is None or s.lng is None:
        return out
    out.update(lat=s.lat, lng=s.lng, heading=s.heading, speed=s.speed, accuracy=s.accuracy,
               updated_at=_iso(s.updated_at), stale=rules.is_stale(s.updated_at, now))
    if s.dest_lat is not None and s.dest_lng is not None:
        dist = rules.haversine_m(s.lat, s.lng, s.dest_lat, s.dest_lng)
        out["destination"] = {"name": s.dest_name or "Destination", "lat": s.dest_lat, "lng": s.dest_lng,
                              "distance_m": int(round(dist)), "eta_min": rules.eta_minutes(dist, s.speed)}
    return out


def _load(db: Session, share_id: str, for_update: bool = False) -> LiveShare:
    q = db.query(LiveShare).filter(LiveShare.id == share_id)
    if for_update:
        q = q.with_for_update()
    s = q.first()
    if s is None:
        raise LiveError(404, "This live location does not exist.")
    return s


def _end(s: LiveShare, now: datetime) -> None:
    s.ended_at = now
    s.lat = s.lng = s.heading = s.speed = s.accuracy = s.updated_at = None
    s.dest_name = s.dest_lat = s.dest_lng = None


def _create_share(db: Session, me: User, friend_id: str, expires: datetime, lat, lng, accuracy, heading, speed,
                  dest_name, dest_lat, dest_lng, now: datetime) -> LiveShare:
    """Starting again to the same friend replaces the old share (one at a time per friend). No commit."""
    for old in db.query(LiveShare).filter(LiveShare.owner_id == me.id, LiveShare.recipient_id == friend_id,
                                          LiveShare.ended_at.is_(None)).with_for_update().all():
        _end(old, now)
    s = LiveShare(owner_id=me.id, recipient_id=friend_id, created_at=now, expires_at=expires)
    _apply_point(s, lat, lng, accuracy, heading, speed, now)
    _apply_destination(s, dest_name, dest_lat, dest_lng)
    db.add(s)
    db.flush()
    return s


def start(db: Session, me: User, friend_id: str, minutes, lat, lng, accuracy=None, heading=None, speed=None,
          dest_name=None, dest_lat=None, dest_lng=None, now: datetime | None = None) -> dict:
    now = now or _now()
    if friend_id == me.id:
        raise LiveError(400, "You cannot share your location with yourself.")
    if not db.get(User, friend_id):
        raise LiveError(404, "User not found.")
    if not are_friends(db, me.id, friend_id):
        raise LiveError(403, "You can only share your live location with a friend.")
    why = check_interaction(db, me.id, friend_id, "message")
    if why:
        raise LiveError(403, why)
    if not rules.valid_point(lat, lng):
        raise LiveError(422, "We could not read your location. Turn on location and try again.")
    minutes = rules.minutes_ok(minutes)

    s = _create_share(db, me, friend_id, rules.expires_at(now, minutes), lat, lng, accuracy, heading, speed,
                      dest_name, dest_lat, dest_lng, now)

    mm = DirectMessage(sender_id=me.id, recipient_id=friend_id, content="Shared live location", media_url=f"live:{s.id}")
    db.add(mm)
    db.flush()
    db.add(Notification(user_id=friend_id, type="dm", payload=json.dumps(
        {"from_id": me.id, "from_username": me.username, "message_id": mm.id, "preview": "Is sharing live location with you"})))
    purge(db, now)
    db.commit()
    from app.ws.dm import _dm_payload                               # imported here to avoid a circular import
    return {"share": view(db, s, now), "message": _dm_payload(mm)}


def _apply_point(s: LiveShare, lat, lng, accuracy, heading, speed, now: datetime) -> None:
    s.lat, s.lng = float(lat), float(lng)
    s.accuracy = rules.clean_number(accuracy, 0, 100000)
    s.heading = rules.clean_number(heading, 0, 360)
    sp = rules.clean_number(speed, 0, rules.MAX_PING_SPEED_MS)
    s.speed = sp
    s.updated_at = now


def _apply_destination(s: LiveShare, name, lat, lng) -> None:
    if lat is None or lng is None:
        s.dest_name = s.dest_lat = s.dest_lng = None
        return
    if not rules.valid_point(lat, lng):
        raise LiveError(422, "That destination is not a valid place.")
    s.dest_lat, s.dest_lng = float(lat), float(lng)
    s.dest_name = (str(name or "").strip()[:80]) or None


def ping(db: Session, me: User, share_id: str, lat, lng, accuracy=None, heading=None, speed=None,
         now: datetime | None = None) -> dict:
    now = now or _now()
    s = _load(db, share_id, for_update=True)
    if s.owner_id != me.id:
        raise LiveError(403, "This is not your live location.")
    if not rules.is_active(s.ended_at, s.expires_at, now):
        if s.ended_at is None:                                      # it ran out: forget the coordinates now
            _end(s, now)
            db.commit()
        raise LiveError(410, "This live location has ended.")
    if not rules.valid_point(lat, lng):
        raise LiveError(422, "Bad location.")
    if is_blocked(db, s.owner_id, s.recipient_id):
        _end(s, now)
        db.commit()
        raise LiveError(410, "This live location has ended.")
    _apply_point(s, lat, lng, accuracy, heading, speed, now)
    db.commit()
    return view(db, s, now)


def stop(db: Session, me: User, share_id: str, now: datetime | None = None) -> dict:
    now = now or _now()
    s = _load(db, share_id, for_update=True)
    if s.owner_id != me.id:
        raise LiveError(403, "This is not your live location.")
    if s.ended_at is None:
        _end(s, now)
        db.commit()
    return view(db, s, now)


def set_destination(db: Session, me: User, share_id: str, name, lat, lng, now: datetime | None = None) -> dict:
    now = now or _now()
    s = _load(db, share_id, for_update=True)
    if s.owner_id != me.id:
        raise LiveError(403, "This is not your live location.")
    if not rules.is_active(s.ended_at, s.expires_at, now):
        raise LiveError(410, "This live location has ended.")
    _apply_destination(s, name, lat, lng)
    db.commit()
    return view(db, s, now)


def get_for(db: Session, me: User, share_id: str, now: datetime | None = None) -> dict:
    """Only the owner and the friend it was shared with can look. A block hides it from the viewer."""
    now = now or _now()
    s = _load(db, share_id)
    if me.id not in (s.owner_id, s.recipient_id):
        raise LiveError(404, "This live location does not exist.")
    if me.id == s.recipient_id and is_blocked(db, s.owner_id, s.recipient_id):
        raise LiveError(404, "This live location does not exist.")
    return view(db, s, now)


def between(db: Session, me: User, friend_id: str, now: datetime | None = None) -> dict:
    """Both directions with one friend: what I share with them, and what they share with me."""
    now = now or _now()

    def latest(owner: str, recipient: str):
        row = (db.query(LiveShare).filter(LiveShare.owner_id == owner, LiveShare.recipient_id == recipient,
                                          LiveShare.ended_at.is_(None), LiveShare.expires_at > now)
               .order_by(LiveShare.created_at.desc()).first())
        return view(db, row, now) if row else None

    blocked = is_blocked(db, me.id, friend_id)
    return {"mine": latest(me.id, friend_id), "theirs": None if blocked else latest(friend_id, me.id)}


def mine(db: Session, me: User, now: datetime | None = None) -> list[dict]:
    """Every share I am running right now (the app resumes sending after a restart)."""
    now = now or _now()
    from app.models.trip import TripWatcher
    from sqlalchemy import select
    trip_shares = select(TripWatcher.share_id)
    rows = (db.query(LiveShare).filter(LiveShare.owner_id == me.id, LiveShare.ended_at.is_(None),
                                       LiveShare.expires_at > now, LiveShare.id.notin_(trip_shares))
            .order_by(LiveShare.created_at.desc()).all())
    return [view(db, r, now) for r in rows]


def end_between(db: Session, a: str, b: str, now: datetime | None = None) -> list[LiveShare]:
    """Used when two people block each other or stop being friends: nobody keeps seeing anybody."""
    now = now or _now()
    rows = db.query(LiveShare).filter(
        LiveShare.ended_at.is_(None),
        or_((LiveShare.owner_id == a) & (LiveShare.recipient_id == b),
            (LiveShare.owner_id == b) & (LiveShare.recipient_id == a))).all()
    for r in rows:
        _end(r, now)
    return rows


def purge(db: Session, now: datetime | None = None) -> int:
    """Delete shares that ended (or ran out) more than 2 days ago. Their coordinates are already gone."""
    now = now or _now()
    cut = now - rules.KEEP_ENDED_FOR
    n = db.query(LiveShare).filter(or_(LiveShare.ended_at < cut,
                                       (LiveShare.ended_at.is_(None)) & (LiveShare.expires_at < cut))).delete(synchronize_session=False)
    return n
