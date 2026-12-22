"""Disappearing snaps: the rules (no database, no network)."""

from datetime import datetime, timedelta, timezone

MIN_SECONDS, MAX_SECONDS, DEFAULT_SECONDS = 3, 10, 5     # how long a photo stays on screen
MAX_IMAGE_BYTES = 8 * 1024 * 1024
MAX_VIDEO_BYTES = 20 * 1024 * 1024
UNOPENED_KEEP = timedelta(days=3)                        # a snap nobody opens is deleted after this
DOWNLOAD_GRACE = timedelta(seconds=25)                   # time to download after opening (slow data)
VIDEO_WINDOW = timedelta(seconds=45)                     # a video snap is at most ~15 s long


def seconds_ok(v) -> int:
    try:
        v = int(v)
    except (TypeError, ValueError):
        return DEFAULT_SECONDS
    return max(MIN_SECONDS, min(MAX_SECONDS, v))


def aware(dt):
    return dt.replace(tzinfo=timezone.utc) if dt is not None and dt.tzinfo is None else dt


def window_for(kind: str, seconds: int) -> timedelta:
    return VIDEO_WINDOW if kind == "video" else timedelta(seconds=seconds) + DOWNLOAD_GRACE


def state(created_at, opened_at, view_until, has_data: bool, now: datetime) -> str:
    """unopened | opened | expired. 'opened' means it was opened and the picture is gone (or going)."""
    if opened_at is not None:
        return "opened"
    if not has_data or aware(created_at) + UNOPENED_KEEP < now:
        return "expired"
    return "unopened"
