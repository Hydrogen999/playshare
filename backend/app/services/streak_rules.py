"""Reels streak rules. Pure functions: no database, no clock of their own, easy to test.

HOW A STREAK WORKS
* Two FRIENDS exchange Reels inside the app: A shares a Reel with B (the "first half"), then B shares a
  DIFFERENT Reel back with A within 24 hours. That completes an "exchange" and the streak counts one day.
* The streak goes up by at most 1 per UTC day. To keep it alive, one exchange must complete on every
  UTC day: if a whole day passes without one, the streak is "broken".
* A broken streak can be restored for 3 days (it costs coins). After that it is gone for good.
* Everything uses SERVER time. The phone's clock is never read.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date, datetime, time, timedelta, timezone

EXCHANGE_WINDOW = timedelta(hours=24)   # the second person has 24 h after the first share
RESTORE_DAYS = 3
RESTORE_COST = 100                      # PlayCoins (default; an admin can change it in Admin > Prices)


def restore_cost() -> int:
    try:
        from app.services import ops
        return int(ops.price("streak_restore_cost"))
    except Exception:
        return RESTORE_COST
MAX_RECIPIENTS = 20


def aware(dt: datetime) -> datetime:
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def utc_day(dt: datetime) -> date:
    return aware(dt).astimezone(timezone.utc).date()


def day_start(d: date) -> datetime:
    return datetime.combine(d, time.min, tzinfo=timezone.utc)


def pair_key(a: str, b: str) -> tuple[str, str, str]:
    lo, hi = sorted((a, b))
    return f"{lo}:{hi}", lo, hi


@dataclass(frozen=True)
class State:
    count: int = 0
    best: int = 0
    last_day: date | None = None            # UTC day of the last completed exchange
    half_sender: str | None = None          # who shared first in the exchange that is still open
    half_at: datetime | None = None


def evaluate(last_day: date | None, count: int, today: date) -> dict:
    """Where the streak stands on `today` (UTC)."""
    if last_day is None or count <= 0:
        return {"state": "none", "at_risk": False, "completed_today": False, "expires_at": None, "restore_until": None}
    gap = max(0, (today - last_day).days)
    if gap <= 1:
        return {"state": "active", "at_risk": gap == 1, "completed_today": gap == 0,
                "expires_at": day_start(last_day + timedelta(days=2)), "restore_until": None}
    if gap < 2 + RESTORE_DAYS:
        return {"state": "broken", "at_risk": False, "completed_today": False, "expires_at": None,
                "restore_until": day_start(last_day + timedelta(days=2 + RESTORE_DAYS))}
    return {"state": "ended", "at_risk": False, "completed_today": False, "expires_at": None, "restore_until": None}


def streak_problem(*, is_friend: bool, reel_already_counted: bool) -> str | None:
    """Why a share does NOT count toward the streak (it is still delivered as a normal message)."""
    if not is_friend:
        return "not friends"
    if reel_already_counted:
        return "this Reel already counted for this pair"     # blocks repeated forwarding of one Reel
    return None


def apply_share(st: State, sender: str, recipient: str, now: datetime) -> tuple[State, dict]:
    """One qualifying share from `sender` to `recipient` at server time `now`."""
    now = aware(now)
    half_sender, half_at = st.half_sender, st.half_at
    if half_sender and (half_at is None or now - aware(half_at) > EXCHANGE_WINDOW):
        half_sender = half_at = None                         # the other person took too long: that start is forgotten
    out = {"completed": False, "incremented": False, "started_new": False, "half_started": False}

    if half_sender == recipient:                             # the other person shared first -> this completes it
        day = utc_day(half_at)                               # an exchange is dated by when it BEGAN (fair across midnight)
        ev = evaluate(st.last_day, st.count, day)
        if ev["state"] == "active":
            if st.last_day == day or (st.last_day and day < st.last_day):
                count, last_day = st.count, max(st.last_day, day)          # a second exchange the same day: no extra count
            else:
                count, last_day = st.count + 1, day
                out["incremented"] = True
        else:                                                # nothing before, broken or ended: a fresh streak
            count, last_day = 1, day
            out["incremented"] = out["started_new"] = True
        out["completed"] = True
        return replace(st, count=count, best=max(st.best, count), last_day=last_day, half_sender=None, half_at=None), out

    if half_sender is None:
        out["half_started"] = True
        return replace(st, half_sender=sender, half_at=now), out
    return replace(st, half_sender=half_sender, half_at=half_at), out    # same person sharing again: nothing changes


def can_restore(st: State, today: date) -> bool:
    return evaluate(st.last_day, st.count, today)["state"] == "broken"


def apply_restore(st: State, today: date) -> State:
    """Put the streak back as if the last exchange happened yesterday: they must complete one TODAY.
    Any half-finished exchange is dropped, so the exchange has to start after the restore."""
    if not can_restore(st, today):
        raise ValueError("not restorable")
    return replace(st, last_day=today - timedelta(days=1), half_sender=None, half_at=None)


def snapshot(st: State, viewer: str, now: datetime) -> dict:
    """What the app shows to `viewer`."""
    now = aware(now)
    ev = evaluate(st.last_day, st.count, utc_day(now))
    half = None
    if st.half_sender and st.half_at and now - aware(st.half_at) <= EXCHANGE_WINDOW:
        half = {"waiting_on_me": st.half_sender != viewer, "waiting_on_other": st.half_sender == viewer,
                "deadline": (aware(st.half_at) + EXCHANGE_WINDOW).isoformat()}
    state = ev["state"]
    return {
        "count": st.count if state in ("active", "broken") else 0,
        "best": st.best, "state": state, "at_risk": ev["at_risk"], "completed_today": ev["completed_today"],
        "expires_at": ev["expires_at"].isoformat() if ev["expires_at"] else None,
        "restore_until": ev["restore_until"].isoformat() if ev["restore_until"] else None,
        "restore_cost": restore_cost() if state == "broken" else None,
        "half": half,
    }
