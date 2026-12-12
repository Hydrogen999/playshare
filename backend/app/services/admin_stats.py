"""Small pure helpers for the admin dashboard (no database, easy to test)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone


def day_series(stamps, days: int, now: datetime | None = None) -> list[dict]:
    """Count how many timestamps fall on each of the last `days` days (UTC), oldest first.
    Days with nothing still appear with 0, so the chart has no gaps."""
    now = now or datetime.now(timezone.utc)
    today = now.astimezone(timezone.utc).date()
    counts = {today - timedelta(days=i): 0 for i in range(days)}
    for s in stamps:
        if s is None:
            continue
        if s.tzinfo is None:
            s = s.replace(tzinfo=timezone.utc)
        d = s.astimezone(timezone.utc).date()
        if d in counts:
            counts[d] += 1
    return [{"date": d.isoformat(), "count": counts[d]} for d in sorted(counts)]


def clamp_paging(page, limit, max_limit: int = 100) -> tuple[int, int]:
    try:
        page, limit = int(page), int(limit)
    except (TypeError, ValueError):
        page, limit = 1, 25
    return max(1, page), max(1, min(max_limit, limit))


def like_pattern(q: str) -> str | None:
    """Search text -> a safe LIKE pattern (the user cannot add their own wildcards)."""
    q = (q or "").strip().replace("%", "").replace("_", "").replace("\\", "")[:64]
    return f"%{q}%" if q else None


def iso(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.isoformat()
