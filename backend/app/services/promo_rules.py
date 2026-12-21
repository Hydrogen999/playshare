"""Pure rules for business ads (no database, no web framework)."""

from __future__ import annotations

import random
import re

SKIP_AFTER_SECONDS = 10        # an ad cannot be skipped before this
REELS_PER_AD = 2               # one ad after every 2 reels
STORIES_PER_AD = 2             # one ad after every 2 stories
MAX_VIDEO_SECONDS = 30         # advised limit shown in the app (the server also limits file size)
MIN_GAP_SECONDS = 20           # the same person is not shown two ads closer than this

# Dollar prices in cents. Longer costs more in total but less per day. Edit here to change prices.
PACKAGES = [
    {"id": "day",    "label": "1 day",    "days": 1,   "price_cents": 300},
    {"id": "week",   "label": "1 week",   "days": 7,   "price_cents": 1500},
    {"id": "month",  "label": "1 month",  "days": 30,  "price_cents": 5000},
    {"id": "6months", "label": "6 months", "days": 180, "price_cents": 24000},
    {"id": "year",   "label": "1 year",   "days": 365, "price_cents": 42000},
]

_PRICE_KEYS = {"day": "ad_day_cents", "week": "ad_week_cents", "month": "ad_month_cents", "6months": "ad_6months_cents", "year": "ad_year_cents"}


def _packages() -> list[dict]:
    """PACKAGES with the prices an admin set in Admin > Prices."""
    try:
        from app.services import ops
        pr = ops.get("prices")
        return [{**p, "price_cents": int(pr.get(_PRICE_KEYS[p["id"]], p["price_cents"]))} for p in PACKAGES]
    except Exception:
        return list(PACKAGES)


CTA_TYPES = ("website", "whatsapp", "call", "maps")
CTA_LABELS = {"website": "Visit website", "whatsapp": "Chat on WhatsApp", "call": "Call now", "maps": "Get directions"}

_URL = re.compile(r"^https://[^\s/]+\.[^\s/]+(/[^\s]*)?$", re.IGNORECASE)


def package(pid: str) -> dict | None:
    return next((p for p in _packages() if p["id"] == pid), None)


def money(cents: int) -> str:
    return f"${cents // 100}" if cents % 100 == 0 else f"${cents / 100:.2f}"


def packages_public() -> list[dict]:
    out = []
    for p in _packages():
        per_day = p["price_cents"] / p["days"]
        out.append({**p, "price_label": money(p["price_cents"]), "per_day_label": f"${per_day / 100:.2f} / day"})
    return out


def build_cta(cta_type: str, value: str) -> tuple[str | None, str | None]:
    """Returns (link, error). Only safe links are ever produced: https, wa.me or tel."""
    value = (value or "").strip()
    if cta_type not in CTA_TYPES:
        return None, "Choose a button type."
    if cta_type in ("website", "maps"):
        if len(value) > 300 or not _URL.match(value):
            return None, "Enter a full link starting with https://"
        return value, None
    digits = re.sub(r"\D", "", value)
    if not (7 <= len(digits) <= 15):
        return None, "Enter the phone number with its country code."
    return (f"https://wa.me/{digits}" if cta_type == "whatsapp" else f"tel:+{digits}"), None


def norm_country(name) -> str:
    return re.sub(r"\s+", " ", str(name or "").strip().lower())


def clean_countries(raw) -> list[str]:
    """[] means worldwide."""
    if not isinstance(raw, (list, tuple)):
        return []
    out = []
    for c in raw[:60]:
        n = norm_country(c)
        if n and n not in out and len(n) <= 60:
            out.append(n)
    return out


def targets_user(countries: list[str], user_country: str | None) -> bool:
    """Worldwide ads go to everyone; targeted ads only to people whose profile country matches."""
    if not countries:
        return True
    return norm_country(user_country) in countries


def pick(candidates: list[dict], rng: random.Random | None = None) -> dict | None:
    """Fair rotation: campaigns with fewer views so far are favoured, so a new advertiser is not drowned out."""
    if not candidates:
        return None
    rng = rng or random.SystemRandom()
    weights = [1.0 / (1.0 + c.get("impressions", 0) / 200.0) for c in candidates]
    return rng.choices(candidates, weights=weights, k=1)[0]


def clean_text(value, limit: int) -> str:
    return " ".join(str(value or "").split())[:limit]
