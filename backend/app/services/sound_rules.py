"""Pure rules for Sounds (no database, no web framework)."""

from __future__ import annotations

import re

MAX_SOUND_SECONDS = 90
MAX_SOUNDS_PER_USER = 100
MAX_SOUNDS_PER_DAY = 20
FLAG_AFTER_REPORTS = 3          # different people reporting a PUBLIC sound hides it until an admin looks
REPORT_REASONS = {"copyright", "inappropriate", "spam", "other"}

_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
_REF = re.compile(r"^(sound|track):([0-9a-fA-F-]{8,36})$")


def clean_title(raw) -> str:
    t = _CONTROL.sub(" ", str(raw or "")).strip()
    t = re.sub(r"\s+", " ", t)
    if not 1 <= len(t) <= 60:
        raise ValueError("Give your sound a name (up to 60 characters).")
    return t


def parse_ref(raw) -> tuple[str, str] | None:
    """'sound:<id>' -> ('sound', id). None for anything else (including '')."""
    m = _REF.match(str(raw or "").strip())
    return (m.group(1), m.group(2)) if m else None


def make_ref(kind: str, ident: str) -> str:
    return f"{kind}:{ident}"


def visibility_for(share: bool, rights: bool) -> str:
    """Sharing a sound with everyone needs the uploader to confirm they have the right to."""
    if share and not rights:
        raise ValueError("To let others use this sound, confirm that you made it or have permission to share it.")
    return "public" if share else "private"


def can_use(*, owner_id: str, viewer_id: str, visibility: str, status: str, is_admin: bool = False) -> bool:
    if status != "ok":                 # flagged / removed sounds cannot go into new reels (admins can review them)
        return is_admin
    return owner_id == viewer_id or visibility == "public" or is_admin
