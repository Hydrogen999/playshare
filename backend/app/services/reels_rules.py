"""Pure rules for Reels (no database, no web framework)."""

from __future__ import annotations

MAX_CAPTION = 1000
MAX_COMMENT = 300
MAX_REELS_PER_DAY = 20
FEED_WINDOW_DAYS = 30
CANDIDATES = 300


def score(views: int, likes: int, comments: int, shares: int, age_hours: float) -> float:
    """'For you' ranking: engagement divided by age, so fresh and popular rises.
    Comments and shares count more than a like, a like more than a view."""
    engagement = views + 3 * likes + 4 * comments + 5 * shares + 10
    return engagement / ((max(age_hours, 0.0) + 2.0) ** 1.2)


def clean_caption(value) -> str:
    return str(value or "").strip()[:MAX_CAPTION]


def clean_comment(value) -> str:
    return " ".join(str(value or "").split())[:MAX_COMMENT]


def page(items: list, offset: int, limit: int) -> tuple[list, int | None]:
    """Slice a ranked list. Returns (page, next_offset or None)."""
    offset = max(0, offset)
    limit = max(1, min(limit, 30))
    chunk = items[offset:offset + limit]
    nxt = offset + limit if offset + limit < len(items) else None
    return chunk, nxt
