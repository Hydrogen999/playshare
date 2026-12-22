"""Trip safety: a trip is "watch over me until I get there". It builds on live location."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

from sqlalchemy.orm import Session

from app.models.live_location import LiveShare
from app.models.social import DirectMessage, Notification
from app.models.trip import Trip, TripWatcher
from app.models.user import User
from app.services import live_location as live
from app.services import live_location_rules as lrules
from app.services import trip_rules as rules
from app.services.reel_streaks import are_friends
from app.services.safety import check_interaction


class TripError(Exception):
    def __init__(self, status_code: int, message: str):
        super().__init__(message)
        self.status_code, self.message = status_code, message


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt):
    dt = rules.aware(dt)
    return dt.isoformat() if dt else None


def _state(t: Trip) -> str:
    return "active" if t.ended_at is None else ("arrived" if t.end_reason == "arrived" else "ended")


def view(db: Session, t: Trip, viewer_id: str) -> dict:
    owner = db.get(User, t.owner_id)
    out = {"id": t.id, "owner_id": t.owner_id, "owner_username": owner.username if owner else "unknown",
           "state": _state(t), "dest_name": t.dest_name, "dest_lat": t.dest_lat, "dest_lng": t.dest_lng,
           "created_at": _iso(t.created_at), "eta_at": _iso(t.eta_at), "ended_at": _iso(t.ended_at),
           "overdue": t.overdue_at is not None and t.ended_at is None, "sos": t.sos_at is not None and t.ended_at is None}
    if viewer_id == t.owner_id:
        ws = db.query(TripWatcher).filter(TripWatcher.trip_id == t.id).all()
        out["watchers"] = [{"friend_id": w.friend_id, "username": (db.get(User, w.friend_id).username if db.get(User, w.friend_id) else "?")} for w in ws]
    return out


def _load(db: Session, trip_id: str, lock: bool = False) -> Trip:
    q = db.query(Trip).filter(Trip.id == trip_id)
    if lock:
        q = q.with_for_update()
    t = q.first()
    if t is None:
        raise TripError(404, "This trip does not exist.")
    return t


def _watchers(db: Session, t: Trip) -> list[TripWatcher]:
    return db.query(TripWatcher).filter(TripWatcher.trip_id == t.id).all()


def _msg(db: Session, sender: User, to_id: str, trip_id: str, text: str, preview: str) -> DirectMessage:
    mm = DirectMessage(sender_id=sender.id, recipient_id=to_id, content=text, media_url=f"trip:{trip_id}")
    db.add(mm)
    db.flush()
    db.add(Notification(user_id=to_id, type="dm", payload=json.dumps(
        {"from_id": sender.id, "from_username": sender.username, "message_id": mm.id, "preview": preview})))
    return mm


def _end_shares(db: Session, t: Trip, now: datetime) -> list[tuple[str, dict]]:
    out = []
    for w in _watchers(db, t):
        sh = db.get(LiveShare, w.share_id)
        if sh is not None and sh.ended_at is None:
            live._end(sh, now)
            out.append((w.friend_id, live.view(db, sh, now)))
    return out


def _finish(db: Session, t: Trip, reason: str, now: datetime) -> list[tuple[str, dict]]:
    t.ended_at, t.end_reason = now, reason
    t.sos_at = t.overdue_at = None
    return _end_shares(db, t, now)


def start(db: Session, me: User, friend_ids: list[str], dest_name, dest_lat, dest_lng, eta_minutes, lat, lng,
          accuracy=None, heading=None, speed=None, now: datetime | None = None) -> dict:
    now = now or _now()
    ids = list(dict.fromkeys(friend_ids or []))
    if not ids:
        raise TripError(422, "Pick at least one friend to watch your trip.")
    if len(ids) > rules.MAX_WATCHERS:
        raise TripError(422, f"You can pick up to {rules.MAX_WATCHERS} friends.")
    if not lrules.valid_point(lat, lng):
        raise TripError(422, "We could not read your location. Turn on location and try again.")
    if not lrules.valid_point(dest_lat, dest_lng):
        raise TripError(422, "Choose where you are going.")
    for fid in ids:
        if fid == me.id or not db.get(User, fid):
            raise TripError(400, "One of the friends you picked is not valid.")
        if not are_friends(db, me.id, fid):
            raise TripError(403, "You can only share a trip with friends.")
        why = check_interaction(db, me.id, fid, "message")
        if why:
            raise TripError(403, why)

    for old in db.query(Trip).filter(Trip.owner_id == me.id, Trip.ended_at.is_(None)).with_for_update().all():
        _finish(db, old, "replaced", now)                         # one trip at a time

    name = (str(dest_name or "").strip()[:80]) or "my destination"
    eta = now + timedelta(minutes=rules.eta_ok(eta_minutes))
    t = Trip(owner_id=me.id, dest_name=name, dest_lat=float(dest_lat), dest_lng=float(dest_lng), created_at=now, eta_at=eta)
    db.add(t)
    db.flush()
    msgs = []
    for fid in ids:
        sh = live._create_share(db, me, fid, eta + rules.SHARE_EXTRA, lat, lng, accuracy, heading, speed,
                                name, dest_lat, dest_lng, now)
        db.add(TripWatcher(trip_id=t.id, friend_id=fid, share_id=sh.id))
        msgs.append(_msg(db, me, fid, t.id, f"I'm on my way to {name}. Follow my trip.", "Shared a trip with you"))
    live.purge(db, now)
    db.commit()
    from app.ws.dm import _dm_payload
    return {"trip": view(db, t, me.id), "messages": [(m.recipient_id, _dm_payload(m)) for m in msgs]}


def ping(db: Session, me: User, trip_id: str, lat, lng, accuracy=None, heading=None, speed=None,
         now: datetime | None = None) -> dict:
    """The owner's phone reports its position once; every watcher's map moves, and arrival is detected here."""
    now = now or _now()
    t = _load(db, trip_id, lock=True)
    if t.owner_id != me.id:
        raise TripError(403, "This is not your trip.")
    if t.ended_at is not None:
        raise TripError(410, "This trip has ended.")
    if rules.aware(t.eta_at) + rules.SHARE_EXTRA < now:               # a trip nobody ended: close it, forget the positions
        _finish(db, t, "expired", now)
        db.commit()
        raise TripError(410, "This trip has ended.")
    if not lrules.valid_point(lat, lng):
        raise TripError(422, "Bad location.")
    updates, msgs = [], []
    for w in _watchers(db, t):
        sh = db.get(LiveShare, w.share_id)
        if sh is not None and lrules.is_active(sh.ended_at, sh.expires_at, now):
            live._apply_point(sh, lat, lng, accuracy, heading, speed, now)
            updates.append((w.friend_id, live.view(db, sh, now)))
    dist = lrules.haversine_m(float(lat), float(lng), t.dest_lat, t.dest_lng)
    ended = []
    if rules.arrived(dist, lrules.clean_number(accuracy, 0, 100000)):
        ended = _finish(db, t, "arrived", now)
        for w in _watchers(db, t):
            msgs.append(_msg(db, me, w.friend_id, t.id, f"✅ Arrived safely at {t.dest_name}.", "Arrived safely"))
        updates = []
    db.commit()
    from app.ws.dm import _dm_payload
    return {"trip": view(db, t, me.id), "updates": updates, "ended": ended,
            "messages": [(m.recipient_id, _dm_payload(m)) for m in msgs], "arrived": bool(ended or msgs)}


def sos(db: Session, me: User, trip_id: str, now: datetime | None = None) -> dict:
    now = now or _now()
    t = _load(db, trip_id, lock=True)
    if t.owner_id != me.id:
        raise TripError(403, "This is not your trip.")
    if t.ended_at is not None:
        raise TripError(410, "This trip has ended.")
    t.sos_at = now
    msgs = [_msg(db, me, w.friend_id, t.id, f"🚨 {me.username} pressed the help button. Open their trip and call them.",
                 "🚨 Needs help") for w in _watchers(db, t)]
    db.commit()
    from app.ws.dm import _dm_payload
    return {"trip": view(db, t, me.id), "messages": [(m.recipient_id, _dm_payload(m)) for m in msgs],
            "watchers": [m.recipient_id for m in msgs]}


def safe(db: Session, me: User, trip_id: str, now: datetime | None = None) -> dict:
    now = now or _now()
    t = _load(db, trip_id, lock=True)
    if t.owner_id != me.id:
        raise TripError(403, "This is not your trip.")
    msgs = []
    if t.ended_at is None and (t.sos_at is not None or t.overdue_at is not None):
        t.sos_at = None
        t.overdue_at = now                                          # do not alert again for this trip
        msgs = [_msg(db, me, w.friend_id, t.id, f"👍 {me.username} says they are OK.", "Says they are OK") for w in _watchers(db, t)]
    db.commit()
    from app.ws.dm import _dm_payload
    return {"trip": view(db, t, me.id), "messages": [(m.recipient_id, _dm_payload(m)) for m in msgs]}


def extend(db: Session, me: User, trip_id: str, minutes, now: datetime | None = None) -> dict:
    now = now or _now()
    t = _load(db, trip_id, lock=True)
    if t.owner_id != me.id:
        raise TripError(403, "This is not your trip.")
    if t.ended_at is not None:
        raise TripError(410, "This trip has ended.")
    try:
        m = max(5, min(rules.MAX_EXTEND_MIN, int(minutes)))
    except (TypeError, ValueError):
        m = 15
    t.eta_at = rules.aware(t.eta_at) + timedelta(minutes=m)
    if t.overdue_at is not None and rules.aware(t.eta_at) + rules.OVERDUE_GRACE > now:
        t.overdue_at = None                                         # back on time: alerts can fire again if needed
    for w in _watchers(db, t):
        sh = db.get(LiveShare, w.share_id)
        if sh is not None and sh.ended_at is None:
            sh.expires_at = rules.aware(t.eta_at) + rules.SHARE_EXTRA
    db.commit()
    return {"trip": view(db, t, me.id), "watchers": [w.friend_id for w in _watchers(db, t)]}


def end(db: Session, me: User, trip_id: str, now: datetime | None = None) -> dict:
    now = now or _now()
    t = _load(db, trip_id, lock=True)
    if t.owner_id != me.id:
        raise TripError(403, "This is not your trip.")
    ended = _finish(db, t, "manual", now) if t.ended_at is None else []
    db.commit()
    return {"trip": view(db, t, me.id), "ended": ended, "watchers": [w.friend_id for w in _watchers(db, t)]}


def get_for(db: Session, me: User, trip_id: str) -> dict:
    t = _load(db, trip_id)
    if me.id != t.owner_id and not db.query(TripWatcher).filter(TripWatcher.trip_id == t.id, TripWatcher.friend_id == me.id).first():
        raise TripError(404, "This trip does not exist.")
    return view(db, t, me.id)


def active_for(db: Session, me: User) -> dict | None:
    t = db.query(Trip).filter(Trip.owner_id == me.id, Trip.ended_at.is_(None)).order_by(Trip.created_at.desc()).first()
    return view(db, t, me.id) if t else None


def tick(db: Session, now: datetime | None = None) -> list[dict]:
    """Run about once a minute: tell friends about trips that have not arrived in time."""
    now = now or _now()
    out = []
    for t in db.query(Trip).filter(Trip.ended_at.is_(None)).all():
        if rules.aware(t.eta_at) + rules.SHARE_EXTRA < now:           # an hour past the expected arrival: close it
            _finish(db, t, "expired", now)
            continue
        if not rules.is_overdue(t.eta_at, t.overdue_at, t.ended_at, now):
            continue
        t.overdue_at = now
        owner = db.get(User, t.owner_id)
        late = max(1, int((now - rules.aware(t.eta_at)).total_seconds() // 60))
        for w in _watchers(db, t):
            m = _msg(db, owner, w.friend_id, t.id,
                     f"⚠️ {owner.username} has not arrived at {t.dest_name} yet (expected {late} min ago). Open their trip and check on them.",
                     "⚠️ Has not arrived yet")
            out.append({"recipient_id": w.friend_id, "owner_id": owner.id, "message": m})
    db.commit()
    from app.ws.dm import _dm_payload
    return [{"recipient_id": o["recipient_id"], "owner_id": o["owner_id"], "payload": _dm_payload(o["message"])} for o in out]
