"""Trip safety: the rules (no database, no network)."""

from datetime import datetime, timedelta, timezone

MIN_ETA_MIN, MAX_ETA_MIN = 5, 240
MAX_WATCHERS = 5
ARRIVE_METRES = 150          # this close to the destination = arrived
OVERDUE_GRACE = timedelta(minutes=10)      # after the expected arrival, wait this long before alerting friends
SHARE_EXTRA = timedelta(minutes=60)        # friends can still see the map this long after the expected arrival
MAX_EXTEND_MIN = 120


def eta_ok(v) -> int:
    try:
        v = int(v)
    except (TypeError, ValueError):
        return 30
    return max(MIN_ETA_MIN, min(MAX_ETA_MIN, v))


def aware(dt):
    return dt.replace(tzinfo=timezone.utc) if dt is not None and dt.tzinfo is None else dt


def arrived(distance_m: float, accuracy_m) -> bool:
    """Inside the arrival circle. A poor GPS fix widens the circle a little, but never past 300 m."""
    slack = min(150.0, float(accuracy_m)) if accuracy_m else 0.0
    return distance_m <= ARRIVE_METRES + slack * 0.5


def is_overdue(eta_at, overdue_at, ended_at, now: datetime) -> bool:
    return ended_at is None and overdue_at is None and aware(eta_at) + OVERDUE_GRACE < now
