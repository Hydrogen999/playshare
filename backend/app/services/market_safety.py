"""Stops blocked sellers coming back, and limits how much a new seller can take per order."""
import re

from fastapi import HTTPException
from sqlalchemy.orm import Session

from app.models.market import Blocked, MarketRules, Order, Shop, ShopAccount, ShopIdentity

NEW_UNTIL = 20  # delivered orders before the limit is lifted
REFUSED = "We cannot accept these details. Contact Zuno support."


def clean(kind: str, value: str) -> str:
    v = re.sub(r"[^0-9A-Z]", "", (value or "").upper())
    if kind == "phone":
        v = v[-10:]  # 0801... and +234801... are the same number
    return v


def check(db: Session, **details):
    for kind, value in details.items():
        v = clean(kind, value)
        if v and db.get(Blocked, (kind, v)):
            raise HTTPException(403, REFUSED)


def shop_details(db: Session, shop: Shop) -> dict:
    who = db.get(ShopIdentity, shop.id)
    account = db.get(ShopAccount, shop.id)
    return {"id": who.id_number if who else "", "phone": who.phone if who else "",
            "account": account.number if account else "", "cac": shop.reg_number}


def block(db: Session, shop: Shop):
    for kind, value in shop_details(db, shop).items():
        v = clean(kind, value)
        if v and not db.get(Blocked, (kind, v)):
            db.add(Blocked(kind=kind, value=v, shop_id=shop.id))


def unblock(db: Session, shop: Shop):
    db.query(Blocked).filter(Blocked.shop_id == shop.id).delete()


def rules_row(db: Session) -> MarketRules:
    row = db.get(MarketRules, 1)
    if not row:
        row = MarketRules(id=1, new_limit=20000)
        db.add(row)
        db.commit()
    return row


def check_limit(db: Session, shop_id: str, total: int):
    limit = rules_row(db).new_limit
    if not limit or total <= limit:
        return
    done = db.query(Order).filter(Order.shop_id == shop_id, Order.status == "received").count()
    if done < NEW_UNTIL:
        raise HTTPException(409, f"This is a new seller. Orders are limited to {limit:,} for now.")
