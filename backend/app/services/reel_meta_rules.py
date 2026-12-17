"""Pure rules for Reel categories, hashtags, @mentions, tagging and audience.
(No database, no web framework, so they are easy to test.)"""

from __future__ import annotations

import re

CATEGORIES: dict[str, str] = {
    "comedy": "Comedy",
    "entertainment": "Entertainment",
    "education": "Education",
    "lifestyle": "Lifestyle",
    "technology": "Technology",
    "music": "Music",
    "sports": "Sports",
    "gaming": "Gaming",
    "food": "Food",
    "fashion": "Fashion",
    "travel": "Travel",
    "fitness": "Fitness",
    "art": "Art & Design",
    "news": "News",
    "other": "Other",
}
VISIBILITIES = ("public", "followers", "private")
TAG_PRIVACY = ("everyone", "friends", "nobody")

MAX_HASHTAGS = 10
MAX_HASHTAG_LEN = 30
MAX_TAGGED_PER_REEL = 10
MAX_TAGS_PER_DAY = 100          # people you may tag in 24 h (stops tag spam)
MAX_SAME_CAPTION_PER_DAY = 2    # identical non-empty captions in 24 h

_HASHTAG = re.compile(r"(?<![\w#])#(\w{1,%d})" % MAX_HASHTAG_LEN, re.UNICODE)
_MENTION = re.compile(r"(?<![\w@])@([A-Za-z0-9_]{3,24})")


def normalize_tag(raw: str) -> str | None:
    """'#Comedy' -> 'comedy'. None when it is not a usable hashtag
    (empty, too long, only digits or underscores)."""
    t = str(raw or "").strip().lstrip("#").casefold()
    if not t or len(t) > MAX_HASHTAG_LEN:
        return None
    if not re.fullmatch(r"\w+", t, re.UNICODE):
        return None
    if t.replace("_", "").isdigit() or not t.replace("_", ""):
        return None
    return t


def extract_hashtags(text: str) -> list[str]:
    out: list[str] = []
    for m in _HASHTAG.finditer(str(text or "")):
        t = normalize_tag(m.group(1))
        if t and t not in out:
            out.append(t)
    return out


def extract_mentions(text: str) -> list[str]:
    out: list[str] = []
    for m in _MENTION.finditer(str(text or "")):
        u = m.group(1)
        if u.lower() not in [x.lower() for x in out]:
            out.append(u)
    return out


def collect_hashtags(caption: str, explicit: list[str] | None) -> list[str]:
    """Caption hashtags + the ones picked in the editor, de-duplicated, in order.
    Raises ValueError when someone stuffs in too many (spam)."""
    seen: list[str] = []
    for raw in list(extract_hashtags(caption)) + [normalize_tag(x) for x in (explicit or [])]:
        if raw and raw not in seen:
            seen.append(raw)
    if len(seen) > MAX_HASHTAGS:
        raise ValueError(f"Use up to {MAX_HASHTAGS} hashtags.")
    return seen


def clean_category(value) -> str | None:
    v = str(value or "").strip().casefold()
    if not v:
        return None
    if v not in CATEGORIES:
        raise ValueError("Pick one of the listed categories.")
    return v


def clean_visibility(value) -> str:
    v = str(value or "public").strip().casefold() or "public"
    if v not in VISIBILITIES:
        raise ValueError("Pick who can watch: everyone, followers or only me.")
    return v


def clean_tag_privacy(value) -> str:
    v = str(value or "").strip().casefold()
    if v not in TAG_PRIVACY:
        raise ValueError("Choose everyone, friends or nobody.")
    return v


def parse_id_list(raw, limit: int = MAX_TAGGED_PER_REEL) -> list[str]:
    """'id1,id2' (or a list) -> unique ids. Raises ValueError past `limit`."""
    items = raw if isinstance(raw, (list, tuple)) else str(raw or "").split(",")
    out: list[str] = []
    for x in items:
        x = str(x).strip()
        if x and x not in out:
            out.append(x)
    if len(out) > limit:
        raise ValueError(f"You can tag up to {limit} people in one reel.")
    return out


def can_view(visibility: str, *, is_owner: bool, is_follower: bool, is_admin: bool = False) -> bool:
    """Unknown values fail closed (treated as private)."""
    if is_owner or is_admin:
        return True
    if visibility == "public":
        return True
    if visibility == "followers":
        return is_follower
    return False


def can_tag(setting: str, *, is_friend: bool) -> bool:
    """May someone with this relationship tag a person whose setting is `setting`?"""
    if setting == "everyone":
        return True
    if setting == "friends":
        return is_friend
    return False


def spread_authors(items: list, author_of, window: int = 2) -> list:
    """Re-order a ranked list so one creator does not fill the feed: an item is
    held back while its author appears among the last `window` picks. Relative
    order is kept otherwise, and nothing is dropped."""
    pending = list(items)
    out: list = []
    while pending:
        recent = {author_of(x) for x in out[-window:]}
        pick = next((i for i, x in enumerate(pending) if author_of(x) not in recent), 0)
        out.append(pending.pop(pick))
    return out
