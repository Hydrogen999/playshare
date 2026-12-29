"""Seller monthly fee. Free for the first `free_months` after approval; nothing is charged
until an admin switches the fee on, and sellers then get 14 days' grace."""
import calendar
from datetime import datetime, timedelta, timezone

from sqlalchemy.orm import Session

from app.models.market import MarketSettings, Shop, ShopBilling

GRACE = timedelta(days=14)


def aware(d):
    return d if d is None or d.tzinfo else d.replace(tzinfo=timezone.utc)


def add_months(d: datetime, n: int) -> datetime:
    y, m = divmod(d.month - 1 + n, 12)
    y, m = d.year + y, m + 1
    return d.replace(year=y, month=m, day=min(d.day, calendar.monthrange(y, m)[1]))


def settings_row(db: Session) -> MarketSettings:
    row = db.get(MarketSettings, 1)
    if not row:
        row = MarketSettings(id=1, fee_on=False, monthly_fee=0, free_months=12, pay_to="")
        db.add(row)
        db.commit()
    return row


def status(shop: Shop, bill: ShopBilling | None, cfg: MarketSettings, now=None) -> dict:
    now = now or datetime.now(timezone.utc)
    start = aware(bill.approved_at if bill else shop.created_at)
    free_until = add_months(start, cfg.free_months)
    paid_until = aware(bill.paid_until) if bill else None
    covered = max(free_until, paid_until or free_until)
    due = bool(cfg.fee_on and cfg.monthly_fee > 0 and now > covered
               and now > aware(cfg.fee_on_since or now) + GRACE)
    return {"fee_on": cfg.fee_on, "monthly_fee": cfg.monthly_fee, "pay_to": cfg.pay_to,
            "free_until": free_until.date().isoformat(),
            "paid_until": paid_until.date().isoformat() if paid_until else None, "due": due}


def overdue_shop_ids(db: Session) -> list[str]:
    cfg = settings_row(db)
    if not cfg.fee_on:
        return []
    rows = (db.query(Shop, ShopBilling).outerjoin(ShopBilling, ShopBilling.shop_id == Shop.id)
            .filter(Shop.status == "approved").all())
    return [s.id for s, b in rows if status(s, b, cfg)["due"]]
