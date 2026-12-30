"""Ratings, the blue Verified Business badge and the automatic "under review" hold."""
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.models.market import Order, Review, ShopBadge, ShopReport

MIN_DELIVERED = 101        # the badge needs MORE than 100 "I got my goods"
MIN_RATING = 4.5
NOTICE = "This seller is under review. Please do not buy or pay for now while we investigate."


def held_ids(db: Session) -> set[str]:
    """Shops with an open complaint, or an open report from someone who really bought:
    they sent a payment or the goods were on the way. Other reports only go to admins."""
    reported = db.query(ShopReport.shop_id).join(
        Order, (Order.shop_id == ShopReport.shop_id) & (Order.buyer_id == ShopReport.reporter_id)
    ).filter(ShopReport.open.is_(True),
             (Order.paid_amount > 0) | Order.status.in_(("confirmed", "shipped", "received", "disputed")))
    disputed = db.query(Order.shop_id).filter(Order.status == "disputed")
    return {i for (i,) in reported.union(disputed).all()}


def summary(db: Session, shop_id: str, held: set[str] | None = None) -> dict:
    held = held_ids(db) if held is None else held
    count, avg = db.query(func.count(Review.order_id), func.avg(Review.stars)).filter(Review.shop_id == shop_id).one()
    delivered, buyers = db.query(func.count(Order.id), func.count(func.distinct(Order.buyer_id))).filter(
        Order.shop_id == shop_id, Order.status == "received").one()
    rating = round(float(avg), 1) if avg else 0
    under = shop_id in held
    badge = db.get(ShopBadge, shop_id) is not None
    return {"rating": rating, "reviews": count, "delivered": delivered, "buyers": buyers,
            "under_review": under, "has_badge": badge, "verified": badge and not under,
            "eligible": delivered >= MIN_DELIVERED and rating >= MIN_RATING and not under}
