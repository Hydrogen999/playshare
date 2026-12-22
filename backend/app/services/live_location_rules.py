"""Live location: pure rules (no database, no network) so they are easy to test.

A person can share where they are with ONE friend at a time per friend, for a fixed time.
The friend only ever sees the position while the share is active. When it ends or runs out,
the server forgets the coordinates.
"""

import math
from datetime import datetime, timedelta, timezone

ALLOWED_MINUTES = (15, 60, 480)          # 15 minutes, 1 hour, 8 hours
DEFAULT_MINUTES = 60
STALE_AFTER_SECONDS = 120                # no update for 2 minutes -> the viewer is told "last seen ..."
KEEP_ENDED_FOR = timedelta(days=2)       # ended shares (no coordinates left) are deleted after this
MAX_PING_SPEED_MS = 350.0                # faster than this (m/s) is not a person or a car: ignore the speed


def minutes_ok(m) -> int:
    try:
        m = int(m)
    except (TypeError, ValueError):
        return DEFAULT_MINUTES
    return m if m in ALLOWED_MINUTES else DEFAULT_MINUTES


def valid_point(lat, lng) -> bool:
    try:
        lat, lng = float(lat), float(lng)
    except (TypeError, ValueError):
        return False
    if math.isnan(lat) or math.isnan(lng) or math.isinf(lat) or math.isinf(lng):
        return False
    return -90.0 <= lat <= 90.0 and -180.0 <= lng <= 180.0


def clean_number(v, lo: float, hi: float):
    """A number inside [lo, hi], or None (an unknown heading, a missing speed, ...)."""
    try:
        v = float(v)
    except (TypeError, ValueError):
        return None
    if math.isnan(v) or math.isinf(v) or v < lo or v > hi:
        return None
    return v


def haversine_m(lat1, lng1, lat2, lng2) -> float:
    r = 6371000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lng2 - lng1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(min(1.0, math.sqrt(a)))


def eta_minutes(distance_m: float, speed_ms):
    """Minutes to arrive at the current speed, or None when the person is not really moving."""
    if speed_ms is None or speed_ms < 1.0 or distance_m <= 0:
        return None
    return max(1, int(round(distance_m / speed_ms / 60.0)))


def expires_at(now: datetime, minutes: int) -> datetime:
    return now + timedelta(minutes=minutes)


def aware(dt: datetime | None) -> datetime | None:
    if dt is not None and dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


def is_active(ended_at, expires: datetime, now: datetime) -> bool:
    return ended_at is None and aware(expires) > now


def is_stale(updated_at, now: datetime) -> bool:
    u = aware(updated_at)
    return u is None or (now - u).total_seconds() > STALE_AFTER_SECONDS
