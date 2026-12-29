"""Zuno Market orders. Zuno never holds money: the buyer pays the seller directly and
both sides record what happened, so admins can see who paid and did not get their goods."""
import asyncio

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import case, or_
from sqlalchemy.orm import Session

from app.database import get_db
from app.deps import get_current_user
from app.models.market import Order, Product, Review, SavedItem, Shop, ShopAccount
from app.models.safety import MediaFile
from app.models.user import User
from app.routers.market import IMAGE
from app.services import market_billing as billing
from app.services import market_trust as trust
from app.services.admin_deps import AdminContext, require_perm
from app.services.ratelimit import guard
from app.services.safety import check_interaction
from app.ws.dm import _push_dm, _save_dm, dm_hub

router = APIRouter(prefix="/api/v1", tags=["market orders"])

# action -> (who, statuses it is allowed from, new status)
ACTIONS = {
    "paid": ("buyer", ("awaiting_payment", "payment_not_found"), "paid_claimed"),
    "confirm": ("seller", ("paid_claimed", "payment_not_found"), "confirmed"),
    "not_found": ("seller", ("paid_claimed",), "payment_not_found"),
    "ship": ("seller", ("confirmed",), "shipped"),
    "received": ("buyer", ("confirmed", "shipped", "disputed"), "received"),
    "dispute": ("buyer", ("paid_claimed", "payment_not_found", "confirmed", "shipped"), "disputed"),
    "cancel": ("buyer", ("awaiting_payment",), "cancelled"),
}


class AccountIn(BaseModel):
    bank: str = Field(min_length=2, max_length=60)
    number: str = Field(min_length=6, max_length=34)
    holder: str = Field(min_length=3, max_length=80)


class OrderIn(BaseModel):
    product_id: str
    quantity: int = Field(1, ge=1, le=100)
    address: str = Field(min_length=8, max_length=300)
    phone: str = Field(min_length=7, max_length=20)


class ActionIn(BaseModel):
    amount: int = Field(0, ge=0, le=2_000_000_000)
    receipt_url: str = ""
    note: str = Field("", max_length=300)


class ResolveIn(BaseModel):
    note: str = Field(min_length=3, max_length=300)


def _out(o: Order, me_id: str, names: dict) -> dict:
    mine = "buyer" if o.buyer_id == me_id else "seller"
    other = o.seller_id if mine == "buyer" else o.buyer_id
    keys = ("id", "product_name", "quantity", "total", "address", "phone", "account",
            "status", "paid_amount", "receipt_url", "note")
    return {**{k: getattr(o, k) for k in keys}, "role": mine, "other_id": other,
            "other_name": names.get(other, "user"),
            "actions": [a for a, (who, froms, _) in ACTIONS.items() if who == mine and o.status in froms]}


def _names(db: Session, orders) -> dict:
    ids = {i for o in orders for i in (o.buyer_id, o.seller_id)}
    return dict(db.query(User.id, User.username).filter(User.id.in_(ids)).all()) if ids else {}


async def _deliver(message: dict, sender: str, target: str, text: str, media):
    await dm_hub.send_to_users([target, sender], message)
    if not dm_hub.is_online(target):
        await asyncio.to_thread(_push_dm, sender, target, text, media)


def _tell(bg: BackgroundTasks, sender: str, target: str, text: str, media=None):
    bg.add_task(_deliver, _save_dm(sender, target, text, media, None), sender, target, text, media)


@router.get("/market/account")
def get_account(me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    s = db.query(Shop).filter(Shop.owner_id == me.id).first()
    a = db.get(ShopAccount, s.id) if s else None
    return {"account": {"bank": a.bank, "number": a.number, "holder": a.holder} if a else None}


@router.post("/market/account")
def set_account(data: AccountIn, request: Request, me: User = Depends(get_current_user),
                db: Session = Depends(get_db)):
    guard(request, "marketaccount", 10, 3600, me.id)
    s = db.query(Shop).filter(Shop.owner_id == me.id, Shop.status == "approved").first()
    if not s:
        raise HTTPException(403, "Your shop must be approved first.")
    a = db.get(ShopAccount, s.id) or ShopAccount(shop_id=s.id)
    a.bank, a.number, a.holder = data.bank.strip(), data.number.strip(), data.holder.strip()
    db.add(a)
    db.commit()
    return {"ok": True}


@router.post("/market/orders")
def create(data: OrderIn, request: Request, bg: BackgroundTasks,
           me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    guard(request, "marketorder", 20, 3600, me.id)
    return _place(data, bg, me, db)


class CheckoutIn(BaseModel):
    address: str = Field(min_length=8, max_length=300)
    phone: str = Field(min_length=7, max_length=20)


@router.post("/market/cart/checkout")
def checkout(data: CheckoutIn, request: Request, bg: BackgroundTasks,
             me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """One order per cart item, so each seller is paid separately. Items that fail stay in the cart."""
    guard(request, "marketcheckout", 10, 3600, me.id)
    items = db.query(SavedItem).filter(SavedItem.user_id == me.id, SavedItem.kind == "cart").all()
    placed, problems = 0, []
    for item in items:
        p = db.get(Product, item.product_id)
        try:
            _place(OrderIn(product_id=item.product_id, quantity=item.quantity, **data.model_dump()), bg, me, db)
        except HTTPException as e:
            problems.append(f"{p.name if p else 'A product'}: {e.detail}")
            continue
        db.delete(item)
        db.commit()
        placed += 1
    return {"placed": placed, "problems": problems}


def _place(data: OrderIn, bg: BackgroundTasks, me: User, db: Session):
    p = db.get(Product, data.product_id)
    s = db.get(Shop, p.shop_id) if p else None
    if not s or s.status != "approved" or s.id in billing.overdue_shop_ids(db):
        raise HTTPException(404, "This product is not available.")
    if s.id in trust.held_ids(db):
        raise HTTPException(409, trust.NOTICE)
    if s.owner_id == me.id:
        raise HTTPException(400, "You cannot buy your own product.")
    why = check_interaction(db, me.id, s.owner_id, "message")
    if why:
        raise HTTPException(403, why)
    a = db.get(ShopAccount, s.id)
    if not a:
        raise HTTPException(409, "This seller has not added payment details yet.")
    o = Order(shop_id=s.id, seller_id=s.owner_id, buyer_id=me.id, product_name=p.name,
              quantity=data.quantity, total=p.price * data.quantity, address=data.address.strip(),
              phone=data.phone.strip(), account=f"{a.bank} · {a.number} · {a.holder}")
    db.add(o)
    db.commit()
    _tell(bg, me.id, s.owner_id, f"New order: {o.quantity} x {o.product_name}, total {o.total:,}.")
    return _out(o, me.id, _names(db, [o]))


@router.get("/market/orders")
def mine(peer: str = "", me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    q = db.query(Order).filter(or_(Order.buyer_id == me.id, Order.seller_id == me.id))
    if peer:
        q = q.filter(or_(Order.buyer_id == peer, Order.seller_id == peer))
    orders = q.order_by(Order.created_at.desc()).limit(100).all()
    names = _names(db, orders)
    held = trust.held_ids(db)
    ids = [o.id for o in orders]
    rated = {i for (i,) in db.query(Review.order_id).filter(Review.order_id.in_(ids))}
    return [{**_out(o, me.id, names),
             "warning": trust.NOTICE if o.buyer_id == me.id and o.shop_id in held else "",
             "can_rate": o.buyer_id == me.id and o.status == "received" and o.id not in rated}
            for o in orders]


class RateIn(BaseModel):
    stars: int = Field(ge=1, le=5)
    comment: str = Field("", max_length=300)


@router.post("/market/orders/{order_id}/rate")
def rate(order_id: str, data: RateIn, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    o = db.get(Order, order_id)
    if not o or o.buyer_id != me.id or o.status != "received":
        raise HTTPException(403, "You can rate only after you got your goods.")
    if db.get(Review, o.id):
        raise HTTPException(409, "You already rated this order.")
    db.add(Review(order_id=o.id, shop_id=o.shop_id, buyer_id=me.id, product_name=o.product_name,
                  stars=data.stars, comment=data.comment.strip()))
    db.commit()
    return {"ok": True}


@router.post("/market/orders/{order_id}/{action}")
def act(order_id: str, action: str, data: ActionIn, request: Request, bg: BackgroundTasks,
        me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    guard(request, "marketact", 60, 3600, me.id)
    o = db.get(Order, order_id)
    if not o or me.id not in (o.buyer_id, o.seller_id) or action not in ACTIONS:
        raise HTTPException(404, "Order not found")
    who, froms, new = ACTIONS[action]
    if me.id != (o.buyer_id if who == "buyer" else o.seller_id):
        raise HTTPException(403, "You cannot do that on this order.")
    change = {"status": new}
    media = None
    if action == "paid":
        m = IMAGE.fullmatch(data.receipt_url)
        f = db.get(MediaFile, m.group(1)) if m else None
        if data.amount <= 0 or not f or f.owner_id != me.id:
            raise HTTPException(400, "Enter the amount and attach your receipt.")
        change.update(paid_amount=data.amount, receipt_url=data.receipt_url)
        media = data.receipt_url
    if action == "dispute":
        if len(data.note.strip()) < 3:
            raise HTTPException(400, "Say what went wrong.")
        change["note"] = data.note.strip()
    # one conditional update, so two taps cannot both move the order
    moved = db.query(Order).filter(Order.id == o.id, Order.status.in_(froms)).update(change)
    db.commit()
    if not moved:
        raise HTTPException(409, "This order has already changed. Refresh and try again.")
    db.refresh(o)
    text = {"paid": f"I have made my payment of {o.paid_amount:,}.",
            "confirm": "I have received your payment.",
            "not_found": "I have not seen your payment in my account yet. Please check.",
            "ship": "Your order is on the way.",
            "received": "I got my goods.",
            "dispute": f"I have reported a problem with this order: {o.note}",
            "cancel": "I cancelled this order."}[action]
    other = o.seller_id if me.id == o.buyer_id else o.buyer_id
    _tell(bg, me.id, other, f"{o.product_name}: {text}", media)
    return _out(o, me.id, _names(db, [o]))


@router.get("/admin/market/orders")
def admin_orders(ctx: AdminContext = Depends(require_perm("verification.read")), db: Session = Depends(get_db)):
    orders = (db.query(Order)
              .order_by(case((Order.status == "disputed", 0), else_=1), Order.created_at.desc())
              .limit(200).all())
    names = _names(db, orders)
    return [{**_out(o, o.buyer_id, names), "buyer": names.get(o.buyer_id), "seller": names.get(o.seller_id)}
            for o in orders]


@router.post("/admin/market/orders/{order_id}/resolve")
def admin_resolve(order_id: str, data: ResolveIn,
                  ctx: AdminContext = Depends(require_perm("verification.decide")),
                  db: Session = Depends(get_db)):
    o = db.get(Order, order_id)
    if not o or o.status != "disputed":
        raise HTTPException(404, "No open complaint on this order")
    o.status, o.note = "resolved", f"{o.note} | Admin: {data.note.strip()}"[:300]
    db.commit()
    return {"ok": True}
