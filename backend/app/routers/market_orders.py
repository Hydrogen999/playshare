"""Zuno Market orders. Zuno never holds money: the buyer pays the seller directly and
both sides record what happened, so admins can see who paid and did not get their goods."""
import asyncio
import secrets
from datetime import date, datetime, timedelta, timezone

from fastapi import APIRouter, BackgroundTasks, Depends, File, HTTPException, Request, Response, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import case, func, or_
from sqlalchemy.orm import Session

from app.routers import market_chat
from app.services import geo_rules
from app.models.market import WholesaleVendor
from app.database import get_db
from app.deps import get_current_user
from app.models.market import Receipt, Sale, ShopBilling, DigitalFile, GiftCard, GiftProduct, GiftUse, BuyerRating, OrderItem, Stock, PodShop, CouponUse, Order, Product, Review, SavedItem, Shop, ShopAccount
from app.routers.market_promos import active_deals, use_coupon
from app.models.user import User
from app.routers.market_digital import features
from app.services import market_billing as billing
from app.services import market_safety as safety
from app.services import market_trust as trust
from app.services import verification_rules as rules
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
    "ship": ("seller", ("confirmed", "cod_pending"), "shipped"),
    "received": ("buyer", ("confirmed", "shipped", "disputed"), "received"),
    "dispute": ("buyer", ("paid_claimed", "payment_not_found", "confirmed", "shipped"), "disputed"),
    "release": ("seller", ("awaiting_payment", "payment_not_found"), "cancelled"),
    "refused": ("seller", ("shipped",), "cancelled"),
    "cancel": ("buyer", ("awaiting_payment", "cod_pending"), "cancelled"),
}


class AccountIn(BaseModel):
    bank: str = Field(min_length=2, max_length=60)
    number: str = Field(min_length=6, max_length=34)
    holder: str = Field(min_length=3, max_length=80)
    pod: bool = False


class OrderIn(BaseModel):
    product_id: str
    quantity: int = Field(1, ge=1, le=10000)
    address: str = Field("", max_length=300)
    phone: str = Field("", max_length=20)
    coupon: str = Field("", max_length=20)
    pod: bool = False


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
            "actions": [a for a, (who, froms, _) in ACTIONS.items() if who == mine and o.status in froms
                        and (a != "refused" or o.account == "Pay on delivery")]}


def _names(db: Session, orders) -> dict:
    ids = {i for o in orders for i in (o.buyer_id, o.seller_id)}
    return dict(db.query(User.id, User.username).filter(User.id.in_(ids)).all()) if ids else {}


def _tell(bg: BackgroundTasks, sender: str, target: str, text: str, media=None):
    bg.add_task(market_chat.deliver, market_chat.save(sender, target, text, media), sender, target, text)


@router.get("/market/account")
def get_account(me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    s = db.query(Shop).filter(Shop.owner_id == me.id).first()
    a = db.get(ShopAccount, s.id) if s else None
    return {"account": {"bank": a.bank, "number": a.number, "holder": a.holder} if a else None,
            "pod": bool(s and db.get(PodShop, s.id))}


@router.post("/market/account")
def set_account(data: AccountIn, request: Request, me: User = Depends(get_current_user),
                db: Session = Depends(get_db)):
    guard(request, "marketaccount", 10, 3600, me.id)
    s = db.query(Shop).filter(Shop.owner_id == me.id, Shop.status == "approved").first()
    if not s:
        raise HTTPException(403, "Your shop must be approved first.")
    safety.check(db, account=data.number)
    row = db.get(PodShop, s.id)
    if data.pod and not row:
        db.add(PodShop(shop_id=s.id))
    elif not data.pod and row:
        db.delete(row)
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
    coupon: str = Field("", max_length=20)
    pod: bool = False


@router.post("/market/cart/checkout")
def checkout(data: CheckoutIn, request: Request, bg: BackgroundTasks,
             me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """One order per cart item, so each seller is paid separately. Items that fail stay in the cart."""
    guard(request, "marketcheckout", 10, 3600, me.id)
    items = db.query(SavedItem).filter(SavedItem.user_id == me.id, SavedItem.kind == "cart").all()
    placed, problems, used = 0, [], False
    for item in items:
        p = db.get(Product, item.product_id)
        try:
            order = OrderIn(product_id=item.product_id, quantity=item.quantity, **data.model_dump())
            if data.coupon.strip().upper().startswith("GC-"):
                card = db.get(GiftCard, data.coupon.strip().upper())
                if p and card and card.shop_id == p.shop_id and card.balance > 0 and not db.get(GiftProduct, p.id):
                    used = True
                else:
                    order.coupon = ""
            elif data.coupon:
                try:
                    use_coupon(db, p.shop_id if p else "", data.coupon, me.id)
                    used = True
                except HTTPException:
                    order.coupon = ""   # not this seller's code, or already used above
            order.pod = data.pod and bool(p) and db.get(PodShop, p.shop_id) is not None \
                and not db.get(DigitalFile, p.id) and not db.get(GiftProduct, p.id)
            _place(order, bg, me, db)
        except HTTPException as e:
            problems.append(f"{p.name if p else 'A product'}: {e.detail}")
            continue
        db.delete(item)
        db.commit()
        placed += 1
    if data.coupon and placed and not used:
        problems.append("The coupon did not apply to any item.")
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
    if not geo_rules.can_see(db, (me.profile.country if me.profile else "") or "", s, me.id):
        raise HTTPException(403, "This seller does not sell to your country.")
    vendor = db.get(WholesaleVendor, s.id)
    if vendor and data.quantity < vendor.min_order:
        raise HTTPException(400, f"This vendor sells in bulk: order at least {vendor.min_order}.")
    if vendor and data.pod:
        raise HTTPException(409, "Pay on delivery is not available from vendors.")
    a = db.get(ShopAccount, s.id)
    virtual = db.get(DigitalFile, p.id) is not None
    gift = db.get(GiftProduct, p.id)
    if (virtual and not features(db).digital) or (gift and not features(db).gifts):
        raise HTTPException(404, "This product is not available.")
    if virtual or gift:
        if data.pod:
            raise HTTPException(409, "Pay on delivery is not available for this item.")
        if data.coupon and gift:
            raise HTTPException(400, "Codes cannot be used to buy gift cards.")
        data.quantity = 1
    elif len(data.address.strip()) < 8 or len(data.phone.strip()) < 7:
        raise HTTPException(400, "Enter your delivery address and phone number.")
    if data.pod and not db.get(PodShop, s.id):
        raise HTTPException(409, "This seller does not offer pay on delivery.")
    if not a and not data.pod:
        raise HTTPException(409, "This seller has not added payment details yet.")
    deal = active_deals(db).get(p.id)
    total = (deal.sale_price if deal else p.price) * data.quantity
    code, card, spent = data.coupon.strip().upper(), None, 0
    if code.startswith("GC-"):
        card = db.get(GiftCard, code)
        if not card or card.shop_id != s.id or card.balance <= 0 or not features(db).gifts:
            raise HTTPException(400, "This gift card cannot be used here.")
        spent = min(card.balance, total)
        total -= spent
    elif code:
        total -= total * use_coupon(db, s.id, code, me.id) // 100
    safety.check_limit(db, s.id, total)
    if spent:
        taken = db.query(GiftCard).filter(GiftCard.code == code, GiftCard.balance >= spent).update(
            {"balance": GiftCard.balance - spent})
        if not taken:
            raise HTTPException(409, "The gift card balance has changed. Try again.")
    stock = db.get(Stock, p.id)
    release = stock.release_on if stock and stock.release_on and stock.release_on > date.today() else None
    if stock and stock.quantity is not None:
        # conditional update, so two buyers cannot take the last item
        taken = db.query(Stock).filter(Stock.product_id == p.id, Stock.quantity >= data.quantity).update(
            {"quantity": Stock.quantity - data.quantity})
        if not taken:
            raise HTTPException(409, "Not enough in stock.")
    o = Order(shop_id=s.id, seller_id=s.owner_id, buyer_id=me.id, product_name=p.name,
              quantity=data.quantity, total=total, address=data.address.strip(),
              phone=data.phone.strip(), account="Pay on delivery" if data.pod else f"{a.bank} · {a.number} · {a.holder}",
              status="cod_pending" if data.pod else "confirmed" if total == 0 else "awaiting_payment")
    db.add(o)
    db.flush()
    db.add(OrderItem(order_id=o.id, product_id=p.id, release_on=release))
    if spent:
        db.add(GiftUse(order_id=o.id, code=code, amount=spent))
    elif code:
        db.add(CouponUse(order_id=o.id, shop_id=s.id, code=code, buyer_id=me.id))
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
    later = dict(db.query(OrderItem.order_id, OrderItem.release_on).filter(
        OrderItem.order_id.in_(ids), OrderItem.release_on > date.today()).all())
    judged = {i for (i,) in db.query(BuyerRating.order_id).filter(BuyerRating.order_id.in_(ids))}
    records = {i: buyer_record(db, i) for i in {o.buyer_id for o in orders if o.seller_id == me.id}}
    products = dict(db.query(OrderItem.order_id, OrderItem.product_id).filter(OrderItem.order_id.in_(ids)).all())
    pictures = {p.id: (p.image_url, s.country) for p, s in db.query(Product, Shop)
                .join(Shop, Shop.id == Product.shop_id).filter(Product.id.in_(list(products.values())))}
    wholesale = {o.id: v.currency for o in orders if (v := db.get(WholesaleVendor, o.shop_id))}
    files = {i for (i,) in db.query(DigitalFile.product_id)}
    gift_products = {i for (i,) in db.query(GiftProduct.product_id)}
    cards = {c.order_id: c for c in db.query(GiftCard).filter(GiftCard.order_id.in_(ids))}

    def extras(o):
        pid = products.get(o.id)
        out = _out(o, me.id, names)
        if pid in files or pid in gift_products:
            out["actions"] = [a for a in out["actions"] if a != "ship"]
        card = cards.get(o.id) if o.buyer_id == me.id else None
        image, country = pictures.get(pid, ("", "NG"))
        return {**out, "image_url": image, "country": country, "currency": wholesale.get(o.id, ""), "file": o.buyer_id == me.id and pid in files and o.status in ("confirmed", "received", "disputed"),
                "gift_code": f"{card.code} · balance {card.balance:,}" if card else ""}

    return [{**extras(o),
             "buyer_record": records.get(o.buyer_id, "") if o.seller_id == me.id else "",
             "can_rate_buyer": o.seller_id == me.id and o.id not in judged
             and (o.status == "received" or o.note in ("Never paid", "Buyer refused delivery")),
             "release": later[o.id].isoformat() if o.id in later else "",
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


def buyer_record(db: Session, buyer_id: str) -> str:
    """What a seller sees about a buyer before sending goods."""
    count, avg = db.query(func.count(BuyerRating.order_id), func.avg(BuyerRating.stars)).filter(
        BuyerRating.buyer_id == buyer_id).one()
    q = db.query(func.count(Order.id)).filter(Order.buyer_id == buyer_id)
    done = q.filter(Order.status == "received").scalar()
    unpaid = q.filter(Order.note == "Never paid").scalar()
    refused = q.filter(Order.note == "Buyer refused delivery").scalar()
    rating = f"{float(avg):.1f} ★ ({count})" if count else "No ratings"
    return f"Buyer: {rating} · {done} completed · {unpaid} never paid · {refused} refused delivery"


class BuyerIn(BaseModel):
    stars: int = Field(ge=1, le=5)


@router.post("/market/orders/{order_id}/rate-buyer")
def rate_buyer(order_id: str, data: BuyerIn, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    o = db.get(Order, order_id)
    closed = o and (o.status == "received" or o.note in ("Never paid", "Buyer refused delivery"))
    if not o or o.seller_id != me.id or not closed:
        raise HTTPException(403, "You can rate a buyer only after the order ends.")
    if db.get(BuyerRating, o.id):
        raise HTTPException(409, "You already rated this buyer for this order.")
    db.add(BuyerRating(order_id=o.id, buyer_id=o.buyer_id, stars=data.stars))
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
    item = db.get(OrderItem, o.id)
    if action == "paid" and item and item.release_on and item.release_on > date.today():
        raise HTTPException(409, f"This is a pre-order. Do not pay before {item.release_on:%d %b %Y}.")
    if action == "release":
        created = o.created_at if o.created_at.tzinfo else o.created_at.replace(tzinfo=timezone.utc)
        opens = created
        if item and item.release_on:
            opens = max(created, datetime.combine(item.release_on, datetime.min.time(), timezone.utc))
        if datetime.now(timezone.utc) < opens + timedelta(hours=24):
            raise HTTPException(409, "Give the buyer 24 hours to pay first.")
    bought_gift = db.get(GiftProduct, item.product_id) if item else None
    if action == "ship" and item and (bought_gift or db.get(DigitalFile, item.product_id)):
        raise HTTPException(409, "There is nothing to send for this order.")
    change = {"status": new}
    if action == "refused":
        if o.account != "Pay on delivery":
            raise HTTPException(409, "Only for pay on delivery orders.")
        change["note"] = "Buyer refused delivery"
    if action == "release":
        change["note"] = "Never paid"
    media = None  # receipts are never posted into chat
    if action == "paid":
        receipt = db.get(Receipt, data.receipt_url.removeprefix("receipt:"))
        if data.amount <= 0 or not receipt or receipt.uploader_id != me.id or receipt.order_id not in ("", o.id):
            raise HTTPException(400, "Enter the amount and attach your receipt.")
        change.update(paid_amount=data.amount, receipt_url=data.receipt_url)
        receipt.order_id = o.id
    if action == "dispute":
        if len(data.note.strip()) < 3:
            raise HTTPException(400, "Say what went wrong.")
        change["note"] = data.note.strip()
    # one conditional update, so two taps cannot both move the order
    moved = db.query(Order).filter(Order.id == o.id, Order.status.in_(froms)).update(change)
    if moved and new == "cancelled" and item:
        db.query(Stock).filter(Stock.product_id == item.product_id, Stock.quantity.is_not(None)).update(
            {"quantity": Stock.quantity + o.quantity})
    if moved and action == "confirm" and bought_gift and not db.query(GiftCard).filter(GiftCard.order_id == o.id).first():
        db.add(GiftCard(code="GC-" + secrets.token_hex(6).upper(), shop_id=o.shop_id, order_id=o.id,
                        balance=bought_gift.value * o.quantity))
    if moved and new == "received" and not db.get(Sale, o.id):
        db.add(Sale(order_id=o.id, shop_id=o.shop_id, amount=o.total))
    spent = db.get(GiftUse, o.id) if moved and new == "cancelled" else None
    if spent:
        db.query(GiftCard).filter(GiftCard.code == spent.code).update({"balance": GiftCard.balance + spent.amount})
        db.delete(spent)
    if moved and new == "cancelled":
        db.query(CouponUse).filter(CouponUse.order_id == o.id).delete()  # give the coupon back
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
            "release": "I cancelled this unpaid order.",
            "refused": "You did not accept the delivery, so I closed this order.",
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


@router.post("/market/receipts")
async def upload_receipt(request: Request, file: UploadFile = File(...), me: User = Depends(get_current_user),
                         db: Session = Depends(get_db)):
    guard(request, "marketreceipt", 20, 3600, me.id)
    data = await file.read(rules.MAX_DOC_BYTES + 1)
    mime = rules.sniff_mime(data) if data and len(data) <= rules.MAX_DOC_BYTES else None
    if not mime or not mime.startswith("image/"):
        raise HTTPException(415, "Attach a photo or screenshot under 8 MB.")
    row = Receipt(uploader_id=me.id, mime=mime, data=data)
    db.add(row)
    db.commit()
    return {"url": f"receipt:{row.id}"}


def _receipt(db: Session, o: Order) -> Response:
    row = db.get(Receipt, o.receipt_url.removeprefix("receipt:"))
    if not row or row.order_id != o.id:
        raise HTTPException(404, "Receipt not found")
    return Response(content=row.data, media_type=row.mime, headers={
        "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})


@router.get("/market/orders/{order_id}/receipt")
def get_receipt(order_id: str, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    o = db.get(Order, order_id)
    if not o or me.id not in (o.buyer_id, o.seller_id):
        raise HTTPException(404, "Receipt not found")
    return _receipt(db, o)


@router.get("/admin/market/orders/{order_id}/receipt")
def admin_receipt(order_id: str, ctx: AdminContext = Depends(require_perm("verification.read")),
                  db: Session = Depends(get_db)):
    o = db.get(Order, order_id)
    if not o:
        raise HTTPException(404, "Receipt not found")
    return _receipt(db, o)


@router.get("/market/sales")
def my_sales(me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """This month and last month (Nigeria time). Locked only when the seller fee is due."""
    s = db.query(Shop).filter(Shop.owner_id == me.id).first()
    if not s:
        raise HTTPException(404, "You do not have a shop.")
    if billing.status(s, db.get(ShopBilling, s.id), billing.settings_row(db))["due"]:
        raise HTTPException(402, "Pay your monthly seller fee to see your sales record.")
    wat = timezone(timedelta(hours=1))
    this = datetime.now(wat).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    last = (this - timedelta(days=1)).replace(day=1)
    # older rows are deleted; the orders themselves stay for complaints
    db.query(Sale).filter(Sale.completed_at < last.astimezone(timezone.utc)).delete(synchronize_session=False)
    db.commit()
    totals = {this: [0, 0], last: [0, 0]}
    for sale in db.query(Sale).filter(Sale.shop_id == s.id):
        key = this if billing.aware(sale.completed_at) >= this else last
        totals[key][0] += sale.amount
        totals[key][1] += 1
    return [{"month": k.strftime("%B %Y"), "total": v[0], "orders": v[1]} for k, v in totals.items()]
