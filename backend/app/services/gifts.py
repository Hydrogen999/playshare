"""Gift inventory and the commission split. Money is in US cents.

Gifts are only added after a verified real-money payment, never with free coins,
because a gift turns into cash for the creator.
"""
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models.gifts import GiftPurchase, GiftSend
from app.models.user import User
from app.services import ops


class GiftError(Exception):
    pass


def split(price_cents: int, percent: int) -> tuple[int, int]:
    """(our commission, creator's share). Always adds up to the price."""
    commission = (price_cents * percent + 50) // 100
    return commission, price_cents - commission


def inventory(db: Session, user_id: str) -> dict[str, int]:
    def totals(model, who, amount):
        return dict(db.query(model.gift_id, amount).filter(who == user_id).group_by(model.gift_id).all())
    bought = totals(GiftPurchase, GiftPurchase.user_id, func.sum(GiftPurchase.qty))
    used = totals(GiftSend, GiftSend.sender_id, func.count(GiftSend.id))
    return {g: int(n) - used.get(g, 0) for g, n in bought.items() if int(n) > used.get(g, 0)}


def earnings_cents(db: Session, user_id: str) -> int:
    return int(db.query(func.coalesce(func.sum(GiftSend.creator_cents), 0)).filter(GiftSend.creator_id == user_id).scalar())


def grant_gift(db: Session, user_id: str, gift_id: str, qty: int, payment_ref: str) -> None:
    """Call ONLY from a verified payment. The same payment never grants twice."""
    if qty < 1:
        raise GiftError("Quantity must be at least 1.")
    if db.query(GiftPurchase).filter_by(payment_ref=payment_ref).first():
        return
    db.add(GiftPurchase(user_id=user_id, gift_id=gift_id, qty=qty, payment_ref=payment_ref))
    db.flush()


def send_gift(db: Session, sender_id: str, creator_id: str, gift_id: str) -> GiftSend:
    """The live-stream server calls this once it has checked the creator is live."""
    if sender_id == creator_id:
        raise GiftError("You cannot gift yourself.")
    db.execute(select(User.id).where(User.id == sender_id).with_for_update())  # no double spend
    if inventory(db, sender_id).get(gift_id, 0) < 1:
        raise GiftError("You do not own this gift.")
    cfg = ops.get("gifts", db)
    item = next((i for i in cfg["items"] if i["id"] == gift_id), None)
    if not item:
        raise GiftError("This gift is no longer available.")
    commission, share = split(item["price_cents"], cfg["commission_percent"])
    row = GiftSend(sender_id=sender_id, creator_id=creator_id, gift_id=gift_id,
                   price_cents=item["price_cents"], commission_cents=commission, creator_cents=share)
    db.add(row)
    db.flush()
    return row
