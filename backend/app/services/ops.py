"""Settings an admin can change without a new APK, plus the helpers the rest of the
server uses to obey them.

* get(group)            -> the effective settings of a group (defaults + what the admin saved), cached 10s
* validate(group, data) -> cleaned values or ValueError with a message the admin can read
* feature_on(name)      -> FastAPI dependency that answers 503 when a feature is switched off
* active_suspension()   -> the suspension that is blocking a user right now, if any
* install_filters()     -> hides admin-removed reels from every query (restorable)
"""

from __future__ import annotations

import time
from datetime import datetime, timezone

from fastapi import HTTPException
from sqlalchemy import event, select
from sqlalchemy.orm import Session, with_loader_criteria

from app.database import SessionLocal

DEFAULTS: dict[str, dict] = {
    "maintenance": {"on": False, "message": "Zuno is being updated. We will be back in a few minutes."},
    "banner": {"on": False, "text": "", "level": "info"},
    "version": {"min_android": "", "latest_android": "", "update_url": "", "message": "A new version of Zuno is required. Please update to keep using it."},
    "features": {"calls": True, "word_battle": True, "sounds": True, "live_location": True, "snaps": True, "trips": True, "gifts": True, "live": True, "cashout": False},
    "restrictions": {
        "premium_africa_cents": 100, "premium_asia_cents": 350, "premium_other_cents": 500,   # monthly; yearly = 10x
        "daily_spend_cents": 10000, "new_account_spend_cents": 2000, "max_withdraw_cents": 50000,
        "auto_payout_max_cents": 1, "report_reporters": 5, "report_hold_hours": 24, "frozen_users": "", "payout_rules": "NG:2000:0",
    },
    "money": {
        "commission_pct": 40,                  # Zuno keeps this % of every gift's value; the creator gets the rest
        "coin_value_micro": 5000,              # what one coin is worth when a gift is valued: 5000 = $0.005
        "min_withdraw_cents": 2000,            # smallest withdrawal: $20
        "hold_days": 7,                        # new earnings can be withdrawn after this many days
        "live_min_followers": 1000,
        "coin_max_cents": 500,                 # gifts above this price are real money only
        "coin_alert_threshold": 5000,          # tell admins when one credit is this big
        "coin_packs": [   # 0.5 cent per coin, same as coin_value_micro
            {"coins": 500, "cents": 250}, {"coins": 1200, "cents": 600},
            {"coins": 3000, "cents": 1500}, {"coins": 8000, "cents": 4000},
        ],
    },
    "limits": {"reel_max_seconds": 90, "reels_per_day": 20, "strikes_to_suspend": 3, "auto_suspend_days": 7},
    "prices": {
        "verification_cents": 5000,
        "ad_day_cents": 300, "ad_week_cents": 1500, "ad_month_cents": 5000, "ad_6months_cents": 24000, "ad_year_cents": 42000,
        "battlepass_cents": 200,
        "daily_rewards": [20, 30, 40, 50, 60, 70, 200],
        "streak_restore_cost": 100,
    },
}

_TTL = 10.0
_cache: dict[str, tuple[float, dict]] = {}


def _merge(group: str, stored: dict | None) -> dict:
    out = dict(DEFAULTS[group])
    if isinstance(stored, dict):
        for k, v in stored.items():
            if k in out:
                out[k] = v
    return out


def get(group: str, db: Session | None = None) -> dict:
    hit = _cache.get(group)
    if hit and time.monotonic() - hit[0] < _TTL:
        return hit[1]
    from app.models.ops import AppSetting
    own = db is None
    s = db or SessionLocal()
    try:
        row = s.get(AppSetting, group)
        val = _merge(group, row.value if row else None)
    except Exception:                 # the table may not exist yet on the very first start
        val = dict(DEFAULTS[group])
    finally:
        if own:
            s.close()
    _cache[group] = (time.monotonic(), val)
    return val


def cached(group: str) -> dict | None:
    hit = _cache.get(group)
    return hit[1] if hit and time.monotonic() - hit[0] < _TTL else None


def save(db: Session, group: str, value: dict, admin_id: str) -> dict:
    from app.models.ops import AppSetting
    row = db.get(AppSetting, group)
    if row:
        row.value, row.updated_by = value, admin_id
    else:
        db.add(AppSetting(key=group, value=value, updated_by=admin_id))
    db.commit()
    _cache.pop(group, None)
    return get(group, db)


# ------------------------------------------------------------------ validation
def _int(d: dict, k: str, lo: int, hi: int, label: str) -> int:
    try:
        v = int(d[k])
    except (KeyError, TypeError, ValueError):
        raise ValueError(f"{label} must be a whole number.") from None
    if not lo <= v <= hi:
        raise ValueError(f"{label} must be between {lo:,} and {hi:,}.")
    return v


def _bool(d: dict, k: str) -> bool:
    return bool(d.get(k))


def _version(s: str, label: str) -> str:
    s = (s or "").strip()
    if s and not all(p.isdigit() for p in s.split(".")) or s.count(".") > 3:
        raise ValueError(f"{label} must look like 1.2.3")
    return s


def parse_version(s: str) -> tuple:
    try:
        return tuple(int(p) for p in str(s).split(".") if p != "")
    except ValueError:
        return ()


def validate(group: str, d: dict) -> dict:
    if group not in DEFAULTS:
        raise ValueError("Unknown settings group.")
    if not isinstance(d, dict):
        raise ValueError("Bad data.")
    if group == "maintenance":
        msg = str(d.get("message", "")).strip()[:200] or DEFAULTS["maintenance"]["message"]
        return {"on": _bool(d, "on"), "message": msg}
    if group == "banner":
        level = d.get("level") if d.get("level") in ("info", "warning", "danger") else "info"
        text = str(d.get("text", "")).strip()[:200]
        if _bool(d, "on") and not text:
            raise ValueError("Write the banner text first.")
        return {"on": _bool(d, "on"), "text": text, "level": level}
    if group == "version":
        mn, lt = _version(d.get("min_android", ""), "Minimum version"), _version(d.get("latest_android", ""), "Latest version")
        url = str(d.get("update_url", "")).strip()[:300]
        if url and not url.startswith("https://"):
            raise ValueError("The update link must start with https://")
        if mn and lt and parse_version(mn) > parse_version(lt):
            raise ValueError("The minimum version cannot be higher than the latest version.")
        return {"min_android": mn, "latest_android": lt, "update_url": url,
                "message": str(d.get("message", "")).strip()[:200] or DEFAULTS["version"]["message"]}
    if group == "features":
        return {k: _bool(d, k) for k in DEFAULTS["features"]}
    if group == "restrictions":
        out = {k: _int(d, k, 1, 10_000_000, k.replace("_", " ")) for k in DEFAULTS[group] if k not in ("frozen_users", "payout_rules")}
        out["payout_rules"] = str(d.get("payout_rules", "NG:2000:0"))[:500]
        out["frozen_users"] = str(d.get("frozen_users", ""))[:5000]
        return out
    if group == "money":
        packs = d.get("coin_packs")
        if not isinstance(packs, list) or not 1 <= len(packs) <= 8:
            raise ValueError("Add between 1 and 8 coin packs.")
        clean, seen = [], set()
        for p in packs:
            try:
                coins, cents = int(p.get("coins")), int(p.get("cents"))
            except (TypeError, ValueError, AttributeError):
                raise ValueError("Each coin pack needs a number of coins and a price.") from None
            if not 1 <= coins <= 10_000_000 or not 50 <= cents <= 1_000_000:
                raise ValueError("A coin pack costs between $0.50 and $10,000 and holds 1 to 10,000,000 coins.")
            if (coins, cents) in seen:
                raise ValueError("Two coin packs are the same.")
            seen.add((coins, cents))
            clean.append({"coins": coins, "cents": cents})
        return {"commission_pct": _int(d, "commission_pct", 0, 90, "Commission (%)"),
                "coin_value_micro": _int(d, "coin_value_micro", 100, 100_000, "Coin value (millionths of a dollar)"),
                "min_withdraw_cents": _int(d, "min_withdraw_cents", 100, 1_000_000, "Minimum withdrawal (cents)"),
                "hold_days": _int(d, "hold_days", 0, 60, "Holding days"),
                "live_min_followers": _int(d, "live_min_followers", 0, 10_000_000, "Followers needed to go live"),
                "coin_max_cents": _int({"coin_max_cents": 500, **d}, "coin_max_cents", 0, 1_000_000, "Coin gift limit (cents)"),
                "coin_alert_threshold": _int({"coin_alert_threshold": 5000, **d}, "coin_alert_threshold", 1, 10_000_000, "Coin alert size"),
                
                "coin_packs": sorted(clean, key=lambda x: x["cents"])}
    if group == "limits":
        return {"reel_max_seconds": _int(d, "reel_max_seconds", 5, 180, "Reel length (seconds)"),
                "reels_per_day": _int(d, "reels_per_day", 1, 200, "Reels per day"),
                "strikes_to_suspend": _int(d, "strikes_to_suspend", 1, 20, "Strikes before a suspension"),
                "auto_suspend_days": _int(d, "auto_suspend_days", 1, 365, "Automatic suspension (days)")}
    if group == "prices":
        out = {"verification_cents": _int(d, "verification_cents", 100, 100_000, "Verification fee (cents)")}
        for k, lab in (("ad_day_cents", "1 day ad"), ("ad_week_cents", "1 week ad"), ("ad_month_cents", "1 month ad"),
                       ("ad_6months_cents", "6 month ad"), ("ad_year_cents", "1 year ad")):
            out[k] = _int(d, k, 100, 5_000_000, f"{lab} price (cents)")
        out["battlepass_cents"] = _int({"battlepass_cents": 200, **d}, "battlepass_cents", 50, 100_000, "Battle Pass price (cents)")
        rw = d.get("daily_rewards")
        if not isinstance(rw, list) or len(rw) != 7:
            raise ValueError("Daily rewards need exactly 7 numbers (day 1 to day 7).")
        try:
            rw = [int(x) for x in rw]
        except (TypeError, ValueError):
            raise ValueError("Daily rewards must be whole numbers.") from None
        if any(x < 0 or x > 5000 for x in rw):
            raise ValueError("Each daily reward must be between 0 and 5,000 coins.")
        out["daily_rewards"] = rw
        out["streak_restore_cost"] = _int(d, "streak_restore_cost", 0, 10_000, "Streak restore cost (coins)")
        return out
    raise ValueError("Unknown settings group.")


# ------------------------------------------------------------------ what the app is told
def public_config() -> dict:
    banner, ver, lim = get("banner"), get("version"), get("limits")
    maint = get("maintenance")
    return {
        "maintenance": {"on": maint["on"], "message": maint["message"]},
        "banner": {"on": bool(banner["on"] and banner["text"]), "text": banner["text"], "level": banner["level"]},
        "version": {"min_android": ver["min_android"], "latest_android": ver["latest_android"],
                    "update_url": ver["update_url"], "message": ver["message"]},
        "features": get("features"),
        "limits": {"reel_max_seconds": lim["reel_max_seconds"], "reels_per_day": lim["reels_per_day"]},
        "money": {"creator_share_pct": 100 - get("money")["commission_pct"], "min_withdraw_cents": get("money")["min_withdraw_cents"],
                  "hold_days": get("money")["hold_days"], "live_min_followers": get("money")["live_min_followers"],
                  "live_require_verified": False},
    }


def feature_on(name: str):
    """Use as `dependencies=[Depends(feature_on("calls"))]`."""
    def _dep():
        if not get("features").get(name, True):
            raise HTTPException(status_code=503, detail="This feature is switched off for now. Please try again later.")
    return _dep


# ------------------------------------------------------------------ suspensions
def active_suspension(db: Session, user_id: str):
    from app.models.ops import Sanction
    now = datetime.now(timezone.utc)
    for s in db.query(Sanction).filter(Sanction.user_id == user_id, Sanction.kind == "suspension", Sanction.active.is_(True)).all():
        exp = s.expires_at
        if exp is not None and exp.tzinfo is None:
            exp = exp.replace(tzinfo=timezone.utc)
        if exp is None or exp > now:
            return s
        s.active = False                      # it ran out: tidy up
        db.commit()
    return None


# ------------------------------------------------------------------ hide removed reels everywhere
_installed = False


def install_filters() -> None:
    global _installed
    if _installed:
        return
    _installed = True
    from app.models.ops import Takedown
    from app.models.reels import Reel

    @event.listens_for(Session, "do_orm_execute")
    def _hide_removed_reels(state):
        if not state.is_select or state.execution_options.get("include_takedowns"):
            return
        state.statement = state.statement.options(with_loader_criteria(
            Reel,
            lambda cls: ~cls.id.in_(select(Takedown.target_id).where(Takedown.kind == "reel", Takedown.active.is_(True))),
            include_aliases=True,
        ))


# ------------------------------------------------------------------ prices used by other services
def price(key: str):
    return get("prices")[key]
