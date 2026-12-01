"""Pure rules for the Lifestyle feed (no database, no web framework)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

POST_TTL = timedelta(days=3)          # every post disappears 3 days after it is made
MAX_CAPTION = 1000
MAX_COMMENT = 300
MAX_POSTS_PER_DAY = 10

# Lifetime views across ALL of a creator's posts (deleting a post never lowers it).
# Each tier is (views needed, award name).
AWARDS: list[tuple[int, str]] = [
    (100_000, "Silver Creator Award"),
    (1_000_000, "Gold Creator Award"),
    (5_000_000, "Platinum Creator Award"),
    (10_000_000, "Diamond Creator Award"),
    (50_000_000, "Master Creator Award"),
    (100_000_000, "Ruby Diamond Award"),
    (500_000_000, "Royal Diamond Award"),
    (1_000_000_000, "Billion Club Award"),
]


def expires_at(created: datetime) -> datetime:
    return created + POST_TTL


def seconds_left(expires: datetime, now: datetime | None = None) -> int:
    now = now or datetime.now(timezone.utc)
    if expires.tzinfo is None:
        expires = expires.replace(tzinfo=timezone.utc)
    return max(0, int((expires - now).total_seconds()))


def new_awards(old_total: int, new_total: int) -> list[tuple[int, str]]:
    """Tiers crossed when a creator's lifetime views go from old_total to new_total."""
    return [(need, name) for need, name in AWARDS if old_total < need <= new_total]


def next_award(total: int) -> tuple[int, str] | None:
    for need, name in AWARDS:
        if total < need:
            return need, name
    return None


def progress_to_next(total: int) -> dict:
    nxt = next_award(total)
    prev = max([need for need, _ in AWARDS if need <= total], default=0)
    if not nxt:
        return {"next_name": None, "next_views": None, "percent": 100.0, "remaining": 0}
    span = nxt[0] - prev
    return {"next_name": nxt[1], "next_views": nxt[0],
            "percent": round(100.0 * (total - prev) / span, 2), "remaining": nxt[0] - total}


def clean_text(value, limit: int) -> str:
    return " ".join(str(value or "").split())[:limit] if limit <= 300 else str(value or "").strip()[:limit]
