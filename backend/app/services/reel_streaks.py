"""Sending Reels to friends inside the app, and the streaks that grow from it."""

from __future__ import annotations

import json
from datetime import datetime, timezone

from sqlalchemy import and_, or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models.reel_streaks import ReelShare, ReelStreak
from app.models.social import DirectMessage, Friendship, Notification
from app.models.user import User
from app.services import reels as reels_svc
from app.services import streak_rules as rules
from app.services.ledger import TREASURY_ACCOUNT, LedgerError, post_transaction
from app.services.reels import ReelError
from app.services.safety import check_interaction
from app.services.userextra import extras


def _now() -> datetime:
    return datetime.now(timezone.utc)


def are_friends(db: Session, a: str, b: str) -> bool:
    return db.query(Friendship.id).filter(
        Friendship.status == "accepted",
        or_(and_(Friendship.requester_id == a, Friendship.addressee_id == b),
            and_(Friendship.requester_id == b, Friendship.addressee_id == a))).first() is not None


def _state(row: ReelStreak | None) -> rules.State:
    if row is None:
        return rules.State()
    return rules.State(count=row.count, best=row.best, last_day=row.last_day,
                       half_sender=row.half_sender, half_at=row.half_at)


def _write(row: ReelStreak, st: rules.State, now: datetime) -> None:
    row.count, row.best, row.last_day = st.count, st.best, st.last_day
    row.half_sender, row.half_at, row.updated_at = st.half_sender, st.half_at, now


def _row(db: Session, key: str, lo: str, hi: str, *, create: bool) -> ReelStreak | None:
    q = db.query(ReelStreak).filter(ReelStreak.pair_key == key).with_for_update()     # lock: two shares at once must not lose one
    row = q.first()
    if row is None and create:
        row = ReelStreak(pair_key=key, user_a=lo, user_b=hi, count=0, best=0)
        db.add(row)
        db.flush()
    return row


def view_for(row: ReelStreak | None, viewer: str, other: str, now: datetime | None = None) -> dict:
    snap = rules.snapshot(_state(row), viewer, now or _now())
    snap["friend_id"] = other
    return snap


def streaks_map(db: Session, user_id: str, other_ids: list[str], now: datetime | None = None) -> dict[str, dict]:
    """Streak snapshot with each of these people, from `user_id`'s point of view."""
    if not other_ids:
        return {}
    keys = {rules.pair_key(user_id, o)[0]: o for o in other_ids}
    rows = db.query(ReelStreak).filter(ReelStreak.pair_key.in_(list(keys))).all()
    return {keys[r.pair_key]: view_for(r, user_id, keys[r.pair_key], now) for r in rows}


def list_streaks(db: Session, user_id: str) -> list[dict]:
    rows = db.query(ReelStreak).filter(or_(ReelStreak.user_a == user_id, ReelStreak.user_b == user_id)).all()
    now = _now()
    out = []
    for r in rows:
        other = r.user_b if r.user_a == user_id else r.user_a
        v = view_for(r, user_id, other, now)
        if v["state"] in ("active", "broken") or v["half"]:
            out.append(v)
    ids = [v["friend_id"] for v in out]
    users = {u.id: u for u in db.query(User).filter(User.id.in_(ids)).all()} if ids else {}
    ex = extras(db, ids) if ids else {}
    for v in out:
        u = users.get(v["friend_id"])
        v["username"] = u.username if u else "unknown"
        v["avatar_id"] = (u.profile.avatar_id if u and u.profile else "fox")
        v["avatar_url"] = ex.get(v["friend_id"], {}).get("avatar_url")
    out.sort(key=lambda v: (-v["count"], v["username"]))
    return out


def _event(user_id: str, friend_id: str, row: ReelStreak, now: datetime) -> dict:
    return {"user_id": user_id, "message": {"type": "streak:update", "friend_id": friend_id,
                                            "streak": view_for(row, user_id, friend_id, now)}}


def share_reel(db: Session, sender: User, reel_id: str, recipient_ids: list[str], now: datetime | None = None) -> dict:
    """Send a Reel to several people. Each becomes a chat message with a Reel card.
    Shares between friends can also move their Reels streak (see streak_rules)."""
    now = now or _now()
    reel = reels_svc.get_reel(db, sender, reel_id)                  # 404 for deleted / hidden Reels
    from app.services.reel_meta import visibility_of
    if visibility_of(db, reel.id) == "private":
        raise ReelError(403, "This reel is only visible to you, so it cannot be sent.")
    ids = [i for i in dict.fromkeys(recipient_ids or []) if i and i != sender.id]
    if not ids:
        raise ReelError(400, "Pick at least one person.")
    if len(ids) > rules.MAX_RECIPIENTS:
        raise ReelError(400, f"You can send to {rules.MAX_RECIPIENTS} people at a time.")

    sent, skipped, messages, events, streaks = [], [], [], [], {}
    for rid in ids:
        target = db.get(User, rid)
        if target is None or target.is_banned:
            skipped.append({"id": rid, "reason": "User not found."})
            continue
        reason = check_interaction(db, sender.id, rid, "message")
        if reason:
            skipped.append({"id": rid, "reason": reason})
            continue
        if db.query(ReelShare.id).filter(ReelShare.sender_id == sender.id, ReelShare.recipient_id == rid,
                                         ReelShare.reel_id == reel.id).first():
            skipped.append({"id": rid, "reason": "You already sent this Reel to this person."})
            continue

        key, lo, hi = rules.pair_key(sender.id, rid)
        problem = rules.streak_problem(
            is_friend=are_friends(db, sender.id, rid),
            reel_already_counted=db.query(ReelShare.id).filter(
                ReelShare.pair_key == key, ReelShare.reel_id == reel.id, ReelShare.counted.is_(True)).first() is not None)
        counted = problem is None
        if counted:
            row = _row(db, key, lo, hi, create=True)
            st, _out = rules.apply_share(_state(row), sender.id, rid, now)
            _write(row, st, now)
            events.append(_event(sender.id, rid, row, now))
            events.append(_event(rid, sender.id, row, now))
            streaks[rid] = view_for(row, sender.id, rid, now)
        else:
            row = db.query(ReelStreak).filter(ReelStreak.pair_key == key).first()
            if row is not None:
                streaks[rid] = view_for(row, sender.id, rid, now)

        db.add(ReelShare(sender_id=sender.id, recipient_id=rid, reel_id=reel.id, pair_key=key, counted=counted, created_at=now))
        mm = DirectMessage(sender_id=sender.id, recipient_id=rid, content="Shared a Reel", media_url=f"reel:{reel.id}")
        db.add(mm)
        db.flush()
        db.add(Notification(user_id=rid, type="dm", payload=json.dumps(
            {"from_id": sender.id, "message_id": mm.id, "preview": "Shared a Reel with you"})))
        sent.append(rid)
        messages.append((rid, mm))

    if sent:
        reel.shares += len(sent)                                    # counts real deliveries, not button taps
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise ReelError(409, "That Reel was already sent. Try again.")
    from app.ws.dm import _dm_payload                               # imported here to avoid a circular import
    return {"sent": sent, "skipped": skipped, "streaks": streaks, "shares": reel.shares,
            "messages": [(rid, _dm_payload(mm)) for rid, mm in messages], "events": events}


def restore(db: Session, user: User, friend_id: str, now: datetime | None = None) -> dict:
    now = now or _now()
    if not are_friends(db, user.id, friend_id):
        raise ReelError(403, "You can only restore a streak with a friend.")
    key, lo, hi = rules.pair_key(user.id, friend_id)
    row = _row(db, key, lo, hi, create=False)
    if row is None:
        raise ReelError(404, "There is no streak to restore.")
    st = _state(row)
    today = rules.utc_day(now)
    if not rules.can_restore(st, today):
        ev = rules.evaluate(st.last_day, st.count, today)["state"]
        raise ReelError(400, "This streak is still going. Nothing to restore." if ev == "active" else
                        "The 3 days to restore this streak are over." if ev == "ended" else "There is no streak to restore.")
    try:
        post_transaction(db, "streak_restore", [(user.id, -rules.restore_cost()), (TREASURY_ACCOUNT, +rules.restore_cost())],
                         idempotency_key=f"streak_restore:{key}:{st.last_day.isoformat()}:{st.count}",
                         notes=f"Restore streak with {friend_id}", created_by=user.id)
    except LedgerError:
        db.rollback()
        raise ReelError(402, f"Restoring costs {rules.restore_cost()} coins and you do not have enough.")
    _write(row, rules.apply_restore(st, today), now)
    db.commit()
    return {"events": [_event(user.id, friend_id, row, now), _event(friend_id, user.id, row, now)],
            "streak": view_for(row, user.id, friend_id, now)}
