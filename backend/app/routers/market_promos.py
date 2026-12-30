"""Flash sales, coupons, bundles and collections. All managed by the shop owner."""
from datetime import date, datetime, timedelta, timezone

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.database import get_db
from app.deps import get_current_user
from app.models.market import CollectionItem, Coupon, CouponUse, Deal, Product, RestockAlert, Shop, Stock
from app.models.user import User
from app.services import market_billing as billing

router = APIRouter(prefix="/api/v1/market", tags=["market promotions"])


def _now():
    return datetime.now(timezone.utc)


def _shop(db: Session, me: User) -> Shop:
    s = db.query(Shop).filter(Shop.owner_id == me.id, Shop.status == "approved").first()
    if not s or s.id in billing.overdue_shop_ids(db):
        raise HTTPException(403, "Your shop must be approved and paid up.")
    return s


def _own(db: Session, shop: Shop, product_id: str) -> Product:
    p = db.get(Product, product_id)
    if not p or p.shop_id != shop.id:
        raise HTTPException(404, "Product not found")
    return p


def active_deals(db: Session) -> dict:
    return {d.product_id: d for d in db.query(Deal).filter(Deal.ends_at > _now())}


def use_coupon(db: Session, shop_id: str, code: str, buyer_id: str) -> int:
    """Returns the percent off, or raises. The caller records the CouponUse."""
    c = db.get(Coupon, (shop_id, code.strip().upper()))
    if not c or billing.aware(c.ends_at) < _now():
        raise HTTPException(400, "This coupon code is not valid for this seller.")
    uses = db.query(CouponUse).filter(CouponUse.shop_id == shop_id, CouponUse.code == c.code)
    if uses.filter(CouponUse.buyer_id == buyer_id).first():
        raise HTTPException(400, "You have already used this coupon.")
    if uses.count() >= c.max_uses:
        raise HTTPException(400, "This coupon has been used up.")
    return c.percent


class DealIn(BaseModel):
    product_id: str
    sale_price: int = Field(ge=0)  # 0 ends the sale
    hours: int = Field(24, ge=1, le=168)


class CouponIn(BaseModel):
    code: str = Field(pattern=r"^[A-Za-z0-9]{3,20}$")
    percent: int = Field(ge=1, le=90)
    max_uses: int = Field(ge=1, le=10000)
    days: int = Field(ge=1, le=90)


class CollectionIn(BaseModel):
    product_id: str
    name: str = Field("", max_length=40)


class BundleIn(BaseModel):
    name: str = Field(min_length=3, max_length=80)
    price: int = Field(gt=0, le=1_000_000_000)
    product_ids: list[str] = Field(min_length=2, max_length=5)


@router.post("/deals")
def set_deal(data: DealIn, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    p = _own(db, _shop(db, me), data.product_id)
    deal = db.get(Deal, p.id)
    if data.sale_price == 0:
        if deal:
            db.delete(deal)
    elif data.sale_price >= p.price:
        raise HTTPException(400, "The sale price must be lower than the normal price.")
    else:
        deal = deal or Deal(product_id=p.id)
        deal.sale_price, deal.ends_at = data.sale_price, _now() + timedelta(hours=data.hours)
        db.add(deal)
    db.commit()
    return {"ok": True}


@router.post("/coupons")
def make_coupon(data: CouponIn, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    s = _shop(db, me)
    code = data.code.upper()
    if db.get(Coupon, (s.id, code)):
        raise HTTPException(409, "You already have that code.")
    db.add(Coupon(shop_id=s.id, code=code, percent=data.percent, max_uses=data.max_uses,
                  ends_at=_now() + timedelta(days=data.days)))
    db.commit()
    return {"ok": True}


@router.post("/collections")
def set_collection(data: CollectionIn, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    p = _own(db, _shop(db, me), data.product_id)
    row = db.get(CollectionItem, p.id)
    name = data.name.strip()
    if not name:
        if row:
            db.delete(row)
    else:
        row = row or CollectionItem(product_id=p.id)
        row.name = name
        db.add(row)
    db.commit()
    return {"ok": True}


@router.post("/bundles")
def make_bundle(data: BundleIn, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """A bundle is a normal product listing that names what is inside."""
    s = _shop(db, me)
    items = [_own(db, s, i) for i in dict.fromkeys(data.product_ids)]
    if len(items) < 2:
        raise HTTPException(400, "Pick at least two different products.")
    first = items[0]
    db.add(Product(shop_id=s.id, name=data.name.strip(), price=data.price, category=first.category,
                   image_url=first.image_url,
                   description=("Bundle includes: " + ", ".join(p.name for p in items))[:1000]))
    db.commit()
    return {"ok": True}


class StockIn(BaseModel):
    product_id: str
    quantity: int | None = Field(None, ge=0, le=100000)  # None = unlimited
    release_on: date | None = None


class AlertIn(BaseModel):
    product_id: str
    on: bool = True


@router.post("/stock")
def set_stock(data: StockIn, bg: BackgroundTasks, me: User = Depends(get_current_user),
              db: Session = Depends(get_db)):
    from app.routers.market_orders import _tell  # imported here: market_orders imports this module

    s = _shop(db, me)
    p = _own(db, s, data.product_id)
    row = db.get(Stock, p.id) or Stock(product_id=p.id)
    was_empty = row.quantity == 0
    row.quantity, row.release_on = data.quantity, data.release_on
    db.add(row)
    waiting = []
    if was_empty and data.quantity != 0:
        alerts = db.query(RestockAlert).filter(RestockAlert.product_id == p.id).limit(100).all()
        waiting = [a.user_id for a in alerts]
        for a in alerts:
            db.delete(a)
    db.commit()
    for user_id in waiting:
        _tell(bg, me.id, user_id, f"{p.name} is back in stock.")
    return {"ok": True}


@router.post("/restock-alert")
def restock_alert(data: AlertIn, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    if not db.get(Product, data.product_id):
        raise HTTPException(404, "Product not found")
    row = db.get(RestockAlert, (me.id, data.product_id))
    if data.on and not row:
        db.add(RestockAlert(user_id=me.id, product_id=data.product_id))
    elif not data.on and row:
        db.delete(row)
    db.commit()
    return {"ok": True}
