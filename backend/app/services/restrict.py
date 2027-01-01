from datetime import datetime, timedelta, timezone

from sqlalchemy import func

from app.models.purchase import Purchase
from app.models.user import User
from app.services import ops

# ISO country codes
AFRICA = set("DZ AO BJ BW BF BI CV CM CF TD KM CG CD CI DJ EG GQ ER SZ ET GA GM GH GN GW KE LS LR LY MG MW ML MR MU MA MZ NA NE NG RW ST SN SC SL SO ZA SS SD TZ TG TN UG ZM ZW".split())
ASIA_ARAB = set("AF AM AZ BH BD BT BN KH CN GE HK IN ID IR IQ IL JP JO KZ KW KG LA LB MO MY MV MN MM NP KP OM PK PS PH QA SA SG KR LK SY TW TJ TH TL TR TM AE UZ VN YE".split())


def country_cents(code, db):
    r, c = ops.get("restrictions", db), (code or "").upper()
    key = "africa" if c in AFRICA else "asia" if c in ASIA_ARAB else "other"
    return r[f"premium_{key}_cents"]


def premium_cents(user, plan_id, db, ip_country=""):
    """The dearest of profile country and internet country, so changing the profile cannot lower it."""
    ip = ip_country if ip_country not in ("XX", "T1") else ""      # unknown or Tor
    seen = [c for c in ((user.profile.country if user.profile else ""), ip) if c]
    cents = max((country_cents(c, db) for c in seen), default=country_cents("", db))
    return cents * (1 if plan_id == "monthly" else 10)


def frozen(user, db):
    from app.models.play_purchase import PlayRefund
    if db.query(PlayRefund).filter(PlayRefund.user_id == user.id, PlayRefund.cleared == "").first():
        return True  # a refunded Google Play purchase is waiting for an admin
    names = ops.get("restrictions", db)["frozen_users"].lower().replace("@", "").replace(",", " ").split()
    return (user.username or "").lower() in names


def spend_problem(db, user_id, cents):
    """Why this purchase is not allowed, or None. Counts paid purchases in the last 24 hours."""
    u, r, now = db.get(User, user_id), ops.get("restrictions", db), datetime.now(timezone.utc)
    if frozen(u, db):
        return "Payments on this account are paused. Contact support."
    made = u.created_at if u.created_at.tzinfo else u.created_at.replace(tzinfo=timezone.utc)
    cap = r["new_account_spend_cents" if now - made < timedelta(days=7) else "daily_spend_cents"]
    spent = db.query(func.coalesce(func.sum(Purchase.amount_kobo), 0)).filter(
        Purchase.user_id == user_id, Purchase.status == "paid", Purchase.paid_at >= now - timedelta(days=1)).scalar()
    return None if spent + cents <= cap else f"Daily spending limit is ${cap / 100:,.2f}. Try again later."
