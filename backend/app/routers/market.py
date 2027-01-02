"""Zuno Market, step 1: seller applications, admin approval, product listing and browsing.
No money passes through Zuno."""
import re
from datetime import date, datetime, timedelta, timezone

from fastapi import APIRouter, BackgroundTasks, Depends, File, HTTPException, Request, Response, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import case, func, or_
from sqlalchemy.orm import Session

from datetime import date, timedelta
from sqlalchemy.orm import object_session
from app.models.market import BuyerState, TradeRules, VendorApplicant, WholesaleVendor
from app.services import geo_rules
from app.database import get_db
from app.deps import get_current_user
from app.models.market import (DigitalFile, Features, GiftProduct, PostProduct, ProductMedia, OrderItem, Storefront, RestockAlert, Stock, CollectionItem, PodShop, ShopIdentity, MarketPayment, Order, Product, Review, Shop, ShopBadge, ShopBilling,
                               SavedItem, ShopAccount, ShopDocument, ShopFollow, ShopReport)
from app.models.life import LifePost
from app.models.reels import Reel
from app.models.safety import MediaFile
from app.models.user import Profile, User
from app.services import fcm
from app.services import market_billing as billing
from app.services import market_safety as safety
from app.services import market_trust as trust
from app.routers.market_promos import active_deals
from app.services import verification_rules as rules
from app.services.verification import _audit
from app.services.admin_deps import AdminContext, require_perm
from app.services.ratelimit import guard
from app.services.safety import blocked_ids

router = APIRouter(prefix="/api/v1", tags=["market"])

CATEGORIES = ("fashion", "electronics", "food", "beauty", "furniture", "other")
IMAGE = re.compile(r"/media/([0-9a-f]{32})\.(jpg|jpeg|png|webp)")


class ShopIn(BaseModel):
    name: str = Field(min_length=3, max_length=60)
    about: str = Field(min_length=10, max_length=600)
    state: str = Field(min_length=2, max_length=40)
    reg_number: str = Field("", max_length=40)
    id_number: str = Field(min_length=6, max_length=30)
    phone: str = Field(min_length=10, max_length=20)
    accept_rules: bool = False


class ProductIn(BaseModel):
    name: str = Field(min_length=3, max_length=80)
    description: str = Field("", max_length=1000)
    category: str
    price: int = Field(gt=0, le=1_000_000_000)
    image_url: str


class DecideIn(BaseModel):
    approve: bool
    note: str = Field("", max_length=200)


def _bulk(s: Shop) -> dict:
    db = object_session(s)
    v = db.get(WholesaleVendor, s.id) if db else None
    return {"min_order": v.min_order, "currency": v.currency} if v else {}


def _country(user: User) -> str:
    return (user.profile.country if user.profile else "") or ""


def _shop_out(s: Shop) -> dict:
    return {k: getattr(s, k) for k in ("id", "name", "about", "country", "state", "reg_number", "status", "note")}


def _my_shop(db: Session, me: User) -> Shop | None:
    return db.query(Shop).filter(Shop.owner_id == me.id).first()


REQUIRED_DOCS = {"id", "selfie"}


def _doc_kinds(db: Session, shop_id: str) -> list[str]:
    return [k for (k,) in db.query(ShopDocument.kind).filter(ShopDocument.shop_id == shop_id)]


def _product_out(p: Product, s: Shop, username: str) -> dict:
    return {"id": p.id, "name": p.name, "description": p.description, "category": p.category,
            "price": p.price, "image_url": p.image_url, "shop_name": s.name, "country": s.country,
            **_bulk(s),
            "state": s.state, "shop_id": s.id, "seller_id": s.owner_id, "seller_username": username}


@router.get("/market/shop/me")
def my_shop(me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    s = _my_shop(db, me)
    bill = billing.status(s, db.get(ShopBilling, s.id), billing.settings_row(db)) if s else None
    if bill:
        bill.pop("free_end")
    return {"shop": _shop_out(s) if s else None, "billing": bill,
            "documents": _doc_kinds(db, s.id) if s else []}


@router.post("/market/shop")
def apply(data: ShopIn, request: Request, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    guard(request, "marketapply", 10, 3600, me.id)
    if not _country(me):
        raise HTTPException(400, "Set your country in your profile first.")
    if not data.accept_rules:
        raise HTTPException(400, "Accept the seller rules first.")
    s = _my_shop(db, me)
    if s and s.status != "rejected":
        raise HTTPException(409, "You already have a shop or an application.")
    safety.check(db, id=data.id_number, phone=data.phone, cac=data.reg_number)
    s = s or Shop(owner_id=me.id)
    s.name, s.about, s.state = data.name.strip(), data.about.strip(), data.state.strip()
    s.reg_number, s.country = data.reg_number.strip(), _country(me)
    s.status, s.note = "pending", ""
    db.add(s)
    db.flush()
    who = db.get(ShopIdentity, s.id) or ShopIdentity(shop_id=s.id)
    who.id_number, who.phone = data.id_number.strip(), data.phone.strip()
    db.add(who)
    db.commit()
    return {"shop": _shop_out(s)}


def _tell_followers(users: list[str], shop: str, product: str):
    for u in users[:500]:
        fcm.send_to_user(u, {"type": "market"}, title=shop, body=f"New product: {product}", kind="market")


@router.post("/market/products")
def add_product(data: ProductIn, request: Request, bg: BackgroundTasks, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    guard(request, "marketproduct", 60, 3600, me.id)
    s = _my_shop(db, me)
    if not s or s.status != "approved":
        raise HTTPException(403, "Your shop must be approved first.")
    if billing.status(s, db.get(ShopBilling, s.id), billing.settings_row(db))["due"]:
        raise HTTPException(402, "Your monthly seller fee is due.")
    if data.category not in CATEGORIES:
        raise HTTPException(400, "Pick a category from the list.")
    m = IMAGE.fullmatch(data.image_url)
    f = db.get(MediaFile, m.group(1)) if m else None
    if not f or f.owner_id != me.id:
        raise HTTPException(400, "Upload a product photo first.")
    p = Product(shop_id=s.id, **data.model_dump())
    db.add(p)
    db.commit()
    followers = [u for (u,) in db.query(ShopFollow.user_id).filter(ShopFollow.shop_id == s.id)]
    if followers and s.id not in trust.held_ids(db):
        bg.add_task(_tell_followers, followers, s.name, p.name)
    return _product_out(p, s, me.username)


@router.delete("/market/products/{product_id}")
def delete_product(product_id: str, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    s = _my_shop(db, me)
    p = db.get(Product, product_id)
    if not s or not p or p.shop_id != s.id:
        raise HTTPException(404, "Product not found")
    db.delete(p)
    db.commit()
    return {"ok": True}


class StateIn(BaseModel):
    state: str = Field(min_length=2, max_length=60)


@router.get("/market/where")
def where(me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    row = db.get(BuyerState, me.id)
    return {"country": _country(me), "state": row.state if row else ""}


@router.post("/market/where")
def set_where(data: StateIn, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    db.merge(BuyerState(user_id=me.id, state=data.state.strip()))
    db.commit()
    return {"ok": True}


@router.post("/market/vendor-applicant")
def vendor_applicant(me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    if db.query(Shop.id).filter(Shop.owner_id == me.id, Shop.status == "approved").first():
        raise HTTPException(409, "This account already sells on Zuno. Use a new account for wholesale.")
    db.merge(VendorApplicant(user_id=me.id))
    db.commit()
    return {"ok": True}


@router.get("/market/vendors")
def vendors(me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    if not geo_rules.is_seller(db, me.id):
        raise HTTPException(403, "China Vendors is for approved sellers only.")
    rows = (db.query(WholesaleVendor, Shop).join(Shop, Shop.id == WholesaleVendor.shop_id)
            .filter(Shop.status == "approved", WholesaleVendor.checked_until >= date.today().isoformat()).all())
    hidden = set(blocked_ids(db, me.id))
    return [{"shop_id": s.id, "name": s.name, "about": s.about, "state": s.state, "min_order": v.min_order,
             "currency": v.currency} for v, s in rows if s.owner_id not in hidden and s.id not in trust.held_ids(db)]


class VendorIn(BaseModel):
    shop_id: str
    min_order: int = Field(0, ge=0, le=10000)      # 0 removes the vendor
    currency: str = Field("USD", pattern="^(USD|CNY)$")


@router.get("/admin/market/vendors")
def admin_vendors(ctx: AdminContext = Depends(require_perm("reports.resolve")), db: Session = Depends(get_db)):
    have = {v.shop_id: v for v in db.query(WholesaleVendor)}
    rows = db.query(Shop).filter(Shop.status == "approved", (Shop.country == "CN") | Shop.id.in_(list(have)) | Shop.owner_id.in_(db.query(VendorApplicant.user_id))).all()
    return [{"shop_id": s.id, "name": s.name, "state": s.state, "about": s.about,
             "min_order": have[s.id].min_order if s.id in have else 0,
             "currency": have[s.id].currency if s.id in have else "USD",
             "checked_until": have[s.id].checked_until if s.id in have else ""} for s in rows]


@router.post("/admin/market/vendors")
def set_vendor(data: VendorIn, ctx: AdminContext = Depends(require_perm("reports.resolve")), db: Session = Depends(get_db)):
    ctx.require_fresh()
    s = db.get(Shop, data.shop_id)
    if not s or s.status != "approved" or not (s.country == "CN" or db.get(VendorApplicant, s.owner_id)):
        raise HTTPException(400, "Only an approved shop in China can be a vendor.")
    old = db.get(WholesaleVendor, s.id)
    if data.min_order == 0:
        if old:
            db.delete(old)
    else:
        s.country = "CN"          # the admin has checked where they are
        db.merge(WholesaleVendor(shop_id=s.id, min_order=data.min_order, currency=data.currency,
                                 checked_until=(date.today() + timedelta(days=90)).isoformat()))
    db.commit()
    return {"ok": True}


class TradeRulesIn(BaseModel):
    text: str = Field("", max_length=4000)


@router.get("/admin/market/trade-rules")
def get_rules(ctx: AdminContext = Depends(require_perm("reports.resolve")), db: Session = Depends(get_db)):
    return {"text": geo_rules.rules_text(db)}


@router.post("/admin/market/trade-rules")
def set_rules(data: TradeRulesIn, ctx: AdminContext = Depends(require_perm("reports.resolve")), db: Session = Depends(get_db)):
    ctx.require_fresh()
    try:
        geo_rules.parse(data.text)
    except ValueError as e:
        raise HTTPException(400, str(e))
    db.merge(TradeRules(id="main", text=data.text.strip()))
    db.commit()
    return {"ok": True}


@router.get("/market/products")
def browse(category: str = "", mine: bool = False, saved: str = "", search: str = "", product: str = "", shop: str = "", collection: str = "", me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    q = (db.query(Product, Shop, User.username)
         .join(Shop, Product.shop_id == Shop.id)
         .join(User, Shop.owner_id == User.id)
         .filter(Shop.status == "approved", User.is_banned.is_(False)))
    if mine:
        q = q.filter(Shop.owner_id == me.id)
    cart = dict(db.query(SavedItem.product_id, SavedItem.quantity).filter(
        SavedItem.user_id == me.id, SavedItem.kind == "cart").all())
    wished = {i for (i,) in db.query(SavedItem.product_id).filter(SavedItem.user_id == me.id, SavedItem.kind == "wish")}
    followed = {i for (i,) in db.query(ShopFollow.shop_id).filter(ShopFollow.user_id == me.id)}
    if saved == "cart":
        q = q.filter(Product.id.in_(cart))
    elif saved == "wish":
        q = q.filter(Product.id.in_(wished))
    elif saved == "following":
        q = q.filter(Shop.id.in_(followed))
    words = search.strip()[:60].split()
    for word in words:  # every word must appear somewhere
        q = q.filter(or_(Product.name.icontains(word, autoescape=True),
                         Product.description.icontains(word, autoescape=True),
                         Shop.name.icontains(word, autoescape=True)))
    digital = db.query(DigitalFile.product_id)
    gifts = db.query(GiftProduct.product_id)
    on = db.get(Features, 1)
    if not mine and not (on and on.digital):
        q = q.filter(Product.id.notin_(digital))
    if not mine and not (on and on.gifts):
        q = q.filter(Product.id.notin_(gifts))
    if product:
        q = q.filter(Product.id == product)
    if shop:
        q = q.filter(Shop.id == shop)
    if collection:
        q = q.filter(Product.id.in_(
            db.query(CollectionItem.product_id).filter(CollectionItem.name == collection)))
    if category:
        q = q.filter(Product.category == category)
    overdue = billing.overdue_shop_ids(db)
    if overdue and not mine:
        q = q.filter(Shop.id.notin_(overdue))
    hidden = blocked_ids(db, me.id)
    if hidden:
        q = q.filter(Shop.owner_id.notin_(hidden))
    if not mine:
        closed = geo_rules.hidden_shop_ids(db, me.id, _country(me))
        if closed:
            q = q.filter(Shop.id.notin_(closed))
    if not mine and not shop:      # wholesale stock is only listed inside China Vendors
        q = q.filter(Shop.id.notin_(db.query(WholesaleVendor.shop_id)))
    home = db.get(BuyerState, me.id)
    near = func.lower(Shop.state) == (home.state.lower() if home else "")
    local_first = case(((Shop.country == _country(me)) & near, 0), (Shop.country == _country(me), 1), else_=2)
    rows = q.order_by(local_first, Product.created_at.desc()).limit(100).all()
    held = trust.held_ids(db)
    info = {i: trust.summary(db, i, held) for i in {s.id for _, s, _ in rows}}
    deals = active_deals(db)
    digital_ids = {i for (i,) in digital}
    gift_ids = {i for (i,) in gifts}
    extra: dict = {}
    for x in (db.query(ProductMedia).filter(ProductMedia.product_id.in_([p.id for p, _, _ in rows]))
              .order_by(ProductMedia.position)):
        extra.setdefault(x.product_id, []).append(x)
    stars = {pid: (round(float(avg), 1), n) for pid, avg, n in
             db.query(OrderItem.product_id, func.avg(Review.stars), func.count(Review.order_id))
             .join(Review, Review.order_id == OrderItem.order_id)
             .filter(OrderItem.product_id.in_([p.id for p, _, _ in rows]))
             .group_by(OrderItem.product_id)}
    stock = {x.product_id: x for x in db.query(Stock)}
    alerts = {i for (i,) in db.query(RestockAlert.product_id).filter(RestockAlert.user_id == me.id)}
    pod = {i for (i,) in db.query(PodShop.shop_id)}
    names = dict(db.query(CollectionItem.product_id, CollectionItem.name).all())
    return [{**_product_out(p, s, u), **info[s.id], "collection": names.get(p.id, ""), "digital": p.id in digital_ids, "gift": p.id in gift_ids,
             "photos": [p.image_url] + [x.url for x in extra.get(p.id, []) if x.kind == "image"],
             "video": next((x.url for x in extra.get(p.id, []) if x.kind == "video"), ""),
             "product_rating": stars.get(p.id, (0, 0))[0], "product_reviews": stars.get(p.id, (0, 0))[1], "alerting": p.id in alerts,
             "stock": stock[p.id].quantity if p.id in stock else None,
             "release": stock[p.id].release_on.isoformat() if p.id in stock and stock[p.id].release_on
             and stock[p.id].release_on > date.today() else "", "pod": s.id in pod,
             **({"price": deals[p.id].sale_price, "old_price": p.price,
                 "sale_ends": billing.aware(deals[p.id].ends_at).isoformat()} if p.id in deals else {}), "cart_qty": cart.get(p.id, 0),
             "wished": p.id in wished, "following": s.id in followed} for p, s, u in rows]


@router.get("/admin/market/shops")
def admin_shops(status: str = "pending", ctx: AdminContext = Depends(require_perm("verification.read")),
                db: Session = Depends(get_db)):
    rows = (db.query(Shop, User.username).join(User, Shop.owner_id == User.id)
            .filter(Shop.status == status).order_by(Shop.created_at).limit(200).all())
    return [{**_shop_out(s), "owner": u} for s, u in rows]


@router.post("/admin/market/shops/{shop_id}/decide")
def admin_decide(shop_id: str, data: DecideIn,
                 ctx: AdminContext = Depends(require_perm("verification.decide")),
                 db: Session = Depends(get_db)):
    s = db.get(Shop, shop_id)
    if not s:
        raise HTTPException(404, "Shop not found")
    first_time = not db.get(ShopBilling, s.id)
    if data.approve and first_time and not REQUIRED_DOCS <= set(_doc_kinds(db, s.id)):
        raise HTTPException(400, "The seller has not uploaded an ID and a selfie yet.")
    if data.approve:
        if s.status == "blocked":
            safety.unblock(db, s)       # the admin is lifting the block
            db.flush()
        safety.check(db, **safety.shop_details(db, s))
    s.status = "approved" if data.approve else "rejected"
    s.note = data.note.strip()
    if data.approve and not db.get(ShopBilling, s.id):
        db.add(ShopBilling(shop_id=s.id))       # the free year starts now
    db.commit()
    return _shop_out(s)


class FeeIn(BaseModel):
    fee_on: bool
    monthly_fee: int = Field(ge=0, le=10_000_000)
    launch_on: date | None = None
    app_months: int = Field(ge=0, le=60)
    trial_months: int = Field(ge=0, le=12)
    pay_to: str = Field("", max_length=300)


class PaidIn(BaseModel):
    months: int = Field(ge=1, le=12)


@router.get("/admin/market/overview")
def admin_overview(ctx: AdminContext = Depends(require_perm("verification.read")), db: Session = Depends(get_db)):
    cfg = billing.settings_row(db)
    rows = (db.query(Shop, ShopBilling, User.username)
            .join(User, Shop.owner_id == User.id)
            .outerjoin(ShopBilling, ShopBilling.shop_id == Shop.id)
            .order_by(case((Shop.status == "pending", 0), else_=1), Shop.created_at.desc()).limit(500).all())
    held = trust.held_ids(db)
    rows.sort(key=lambda x: x[0].id not in held)
    return {
        "new_limit": safety.rules_row(db).new_limit,
        "settings": {"fee_on": cfg.fee_on, "monthly_fee": cfg.monthly_fee, "pay_to": cfg.pay_to,
                     "launch_on": cfg.period.launch_on, "app_months": cfg.period.app_months,
                     "trial_months": cfg.period.trial_months},
        "products": db.query(Product).count(),
        "collected": sum(a for (a,) in db.query(MarketPayment.amount).all()),
        "shops": [{**_shop_out(s), "owner": u, **({"billing": billing.status(s, b, cfg)}), "trust": trust.summary(db, s.id, held), "documents": _doc_kinds(db, s.id),
                   "identity": safety.shop_details(db, s),
                   "account_name": getattr(db.get(ShopAccount, s.id), "holder", ""),
                   "reports": [x.reason for x in db.query(ShopReport).filter(
                       ShopReport.shop_id == s.id, ShopReport.open.is_(True))]} for s, b, u in rows],
    }


@router.post("/admin/market/settings")
def admin_settings(data: FeeIn, ctx: AdminContext = Depends(require_perm("settings.write", fresh=True)),
                   db: Session = Depends(get_db)):
    if data.fee_on and data.monthly_fee <= 0:
        raise HTTPException(400, "Set a price before switching the fee on.")
    if data.fee_on and not data.launch_on:
        raise HTTPException(400, "Set the app launch date before switching the fee on.")
    cfg = billing.settings_row(db)
    cfg.period.launch_on = data.launch_on
    cfg.period.app_months, cfg.period.trial_months = data.app_months, data.trial_months
    if data.fee_on and not cfg.fee_on:
        cfg.fee_on_since = datetime.now(timezone.utc)
    cfg.fee_on, cfg.monthly_fee = data.fee_on, data.monthly_fee
    cfg.pay_to = data.pay_to.strip()
    db.commit()
    return {"ok": True}


@router.post("/admin/market/shops/{shop_id}/paid")
def admin_paid(shop_id: str, data: PaidIn,
               ctx: AdminContext = Depends(require_perm("settings.write", fresh=True)),
               db: Session = Depends(get_db)):
    s = db.get(Shop, shop_id)
    if not s or s.status != "approved":
        raise HTTPException(404, "Approved shop not found")
    cfg = billing.settings_row(db)
    bill = db.get(ShopBilling, s.id)
    if not bill:
        bill = ShopBilling(shop_id=s.id, approved_at=s.created_at)
        db.add(bill)
    now = datetime.now(timezone.utc)
    free_until = billing.status(s, bill, cfg)["free_end"]
    start = max(now, free_until, billing.aware(bill.paid_until) or now)
    bill.paid_until = billing.add_months(start, data.months)
    db.add(MarketPayment(shop_id=s.id, admin_id=ctx.user.id, months=data.months,
                         amount=cfg.monthly_fee * data.months))
    db.commit()
    return billing.status(s, bill, cfg)


class ReportIn(BaseModel):
    reason: str = Field(min_length=5, max_length=300)


class ReviewDecisionIn(BaseModel):
    decision: str
    note: str = Field(min_length=3, max_length=200)


@router.get("/market/shops/{shop_id}/reviews")
def shop_reviews(shop_id: str, product_id: str = "", me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    q = db.query(Review, User.username).join(User, Review.buyer_id == User.id).filter(Review.shop_id == shop_id)
    if product_id:
        q = q.filter(Review.order_id.in_(db.query(OrderItem.order_id).filter(OrderItem.product_id == product_id)))
    rows = q.order_by(Review.created_at.desc()).limit(50).all()
    return [{"stars": v.stars, "comment": v.comment, "product_name": v.product_name, "by": u} for v, u in rows]


@router.post("/market/shops/{shop_id}/report")
def report_shop(shop_id: str, data: ReportIn, request: Request, me: User = Depends(get_current_user),
                db: Session = Depends(get_db)):
    """A real buyer's report puts the shop on hold at once; others wait for an admin."""
    guard(request, "marketreport", 5, 86400, me.id)
    s = db.get(Shop, shop_id)
    if not s:
        raise HTTPException(404, "Shop not found")
    if s.owner_id == me.id:
        raise HTTPException(400, "You cannot report your own shop.")
    mine_open = db.query(ShopReport).filter(ShopReport.shop_id == s.id, ShopReport.reporter_id == me.id,
                                            ShopReport.open.is_(True)).first()
    if not mine_open:
        db.add(ShopReport(shop_id=s.id, reporter_id=me.id, reason=data.reason.strip()))
        db.commit()
    return {"ok": True}


@router.post("/admin/market/shops/{shop_id}/review")
def admin_review(shop_id: str, data: ReviewDecisionIn,
                 ctx: AdminContext = Depends(require_perm("verification.decide")),
                 db: Session = Depends(get_db)):
    s = db.get(Shop, shop_id)
    if not s:
        raise HTTPException(404, "Shop not found")
    if data.decision not in ("clear", "suspend", "block"):
        raise HTTPException(400, "Choose clear, suspend or block.")
    if data.decision != "clear":
        s.status = "suspended" if data.decision == "suspend" else "blocked"
        s.note = data.note.strip()
        db.query(ShopBadge).filter(ShopBadge.shop_id == s.id).delete()
        if data.decision == "block":
            safety.block(db, s)
    db.query(ShopReport).filter(ShopReport.shop_id == s.id, ShopReport.open.is_(True)).update({"open": False})
    db.query(Order).filter(Order.shop_id == s.id, Order.status == "disputed").update({"status": "resolved"})
    db.commit()
    return {"ok": True}


@router.post("/admin/market/shops/{shop_id}/badge")
def admin_badge(shop_id: str, give: bool = True,
                ctx: AdminContext = Depends(require_perm("verification.decide")),
                db: Session = Depends(get_db)):
    s = db.get(Shop, shop_id)
    if not s:
        raise HTTPException(404, "Shop not found")
    if not give:
        db.query(ShopBadge).filter(ShopBadge.shop_id == s.id).delete()
    elif s.status != "approved" or not trust.summary(db, s.id)["eligible"]:
        raise HTTPException(400, "This shop does not meet the badge rules yet.")
    elif not db.get(ShopBadge, s.id):
        db.add(ShopBadge(shop_id=s.id))
    db.commit()
    return {"ok": True}


@router.post("/market/shop/documents/{kind}")
async def upload_document(kind: str, request: Request, file: UploadFile = File(...),
                          me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    guard(request, "marketdoc", 20, 3600, me.id)
    s = _my_shop(db, me)
    if kind not in ("id", "selfie", "cac") or not s:
        raise HTTPException(404, "Apply to sell first.")
    if s.status not in ("pending", "rejected"):
        raise HTTPException(409, "Documents can't be changed right now.")
    data = await file.read(rules.MAX_DOC_BYTES + 1)
    if not data or len(data) > rules.MAX_DOC_BYTES:
        raise HTTPException(413, "The file is empty or larger than 8 MB.")
    mime = rules.sniff_mime(data)
    if mime is None:
        raise HTTPException(415, "Only JPG, PNG, WEBP or PDF files are accepted.")
    doc = db.get(ShopDocument, (s.id, kind)) or ShopDocument(shop_id=s.id, kind=kind)
    doc.mime, doc.data = mime, data
    db.add(doc)
    db.commit()
    return {"documents": _doc_kinds(db, s.id)}


@router.get("/admin/market/shops/{shop_id}/documents/{kind}")
def admin_document(shop_id: str, kind: str, ctx: AdminContext = Depends(require_perm("verification.read")),
                   db: Session = Depends(get_db)):
    doc = db.get(ShopDocument, (shop_id, kind))
    if not doc:
        raise HTTPException(404, "File not found")
    _audit(db, ctx.user.id, "shop_document_viewed", None, shop=shop_id, kind=kind)
    db.commit()
    return Response(content=doc.data, media_type=doc.mime, headers={
        "Content-Disposition": 'attachment; filename="document"',
        "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})


class SaveIn(BaseModel):
    product_id: str
    kind: str
    quantity: int = Field(1, ge=0, le=100)  # 0 removes it


@router.post("/market/saved")
def save_item(data: SaveIn, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    if data.kind not in ("cart", "wish"):
        raise HTTPException(400, "Unknown list")
    row = db.get(SavedItem, (me.id, data.product_id, data.kind))
    if data.quantity == 0:
        if row:
            db.delete(row)
    else:
        if not db.get(Product, data.product_id):
            raise HTTPException(404, "Product not found")
        if not row:
            count = db.query(SavedItem).filter(SavedItem.user_id == me.id, SavedItem.kind == data.kind).count()
            if count >= (20 if data.kind == "cart" else 100):
                raise HTTPException(409, "Your list is full. Remove something first.")
            row = SavedItem(user_id=me.id, product_id=data.product_id, kind=data.kind)
            db.add(row)
        row.quantity = data.quantity
    db.commit()
    return {"ok": True}


@router.post("/market/shops/{shop_id}/follow")
def follow_shop(shop_id: str, on: bool = True, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    if not db.get(Shop, shop_id):
        raise HTTPException(404, "Shop not found")
    row = db.get(ShopFollow, (me.id, shop_id))
    if on and not row:
        db.add(ShopFollow(user_id=me.id, shop_id=shop_id))
    elif not on and row:
        db.delete(row)
    db.commit()
    return {"ok": True}


class RulesIn(BaseModel):
    new_limit: int = Field(ge=0, le=1_000_000_000)


@router.post("/admin/market/rules")
def admin_rules(data: RulesIn, ctx: AdminContext = Depends(require_perm("settings.write", fresh=True)),
                db: Session = Depends(get_db)):
    safety.rules_row(db).new_limit = data.new_limit
    db.commit()
    return {"ok": True}


class CoverIn(BaseModel):
    cover_url: str


@router.get("/market/shops/{shop_id}")
def storefront(shop_id: str, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    s = db.get(Shop, shop_id)
    owner = db.get(User, s.owner_id) if s else None
    mine = bool(s) and s.owner_id == me.id
    hidden = bool(s) and not mine and (s.id in billing.overdue_shop_ids(db) or s.owner_id in blocked_ids(db, me.id))
    if not s or s.status != "approved" or not owner or owner.is_banned or hidden:
        raise HTTPException(404, "This store is not available.")
    if not mine and not geo_rules.can_see(db, _country(me), s, me.id):
        raise HTTPException(404, "This store is not available in your country.")
    collections = [n for (n,) in db.query(CollectionItem.name).join(Product, Product.id == CollectionItem.product_id)
                   .filter(Product.shop_id == s.id).distinct().order_by(CollectionItem.name)]
    front = db.get(Storefront, s.id)
    return {"id": s.id, "name": s.name, "about": s.about, "state": s.state, "country": s.country,
            "seller_id": s.owner_id, "seller_username": owner.username, "mine": mine,
            "cover_url": front.cover_url if front else "", "collections": collections,
            "followers": db.query(ShopFollow).filter(ShopFollow.shop_id == s.id).count(),
            "following": db.get(ShopFollow, (me.id, s.id)) is not None,
            **trust.summary(db, s.id)}


@router.post("/market/shop/cover")
def set_cover(data: CoverIn, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    s = _my_shop(db, me)
    if not s or s.status != "approved":
        raise HTTPException(403, "Your shop must be approved first.")
    m = IMAGE.fullmatch(data.cover_url)
    f = db.get(MediaFile, m.group(1)) if m else None
    if not f or f.owner_id != me.id:
        raise HTTPException(400, "Upload a photo first.")
    front = db.get(Storefront, s.id) or Storefront(shop_id=s.id)
    front.cover_url = data.cover_url
    db.add(front)
    db.commit()
    return {"ok": True}

MEDIA = re.compile(r"/media/([0-9a-f]{32})\.(jpg|jpeg|png|webp|mp4|mov|webm)")


class MediaIn(BaseModel):
    photos: list[str] = Field(default_factory=list, max_length=4)  # besides the first photo
    video: str = ""


@router.post("/market/products/{product_id}/media")
def set_media(product_id: str, data: MediaIn, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    s = _my_shop(db, me)
    p = db.get(Product, product_id)
    if not s or s.status != "approved" or not p or p.shop_id != s.id:
        raise HTTPException(404, "Product not found")
    wanted = [(u, "image") for u in data.photos] + ([(data.video, "video")] if data.video else [])
    for url, kind in wanted:
        m = MEDIA.fullmatch(url)
        f = db.get(MediaFile, m.group(1)) if m else None
        if not f or f.owner_id != me.id or not f.mime.startswith(kind + "/"):
            raise HTTPException(400, "Upload your own photos and video first.")
    db.query(ProductMedia).filter(ProductMedia.product_id == p.id).delete()
    for i, (url, kind) in enumerate(wanted):
        db.add(ProductMedia(product_id=p.id, position=i, url=url, kind=kind))
    db.commit()
    return {"ok": True}


class AttachIn(BaseModel):
    product_id: str = ""  # empty removes the button


@router.get("/market/my-posts")
def my_posts(me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """The seller's recent posts and reels, to choose where the Buy button goes."""
    linked = dict(db.query(PostProduct.post_id, PostProduct.product_id).all())
    out = []
    for model, kind in ((LifePost, "Post"), (Reel, "Reel")):
        q = db.query(model).filter(model.user_id == me.id)
        if model is LifePost:
            q = q.filter(LifePost.expires_at > datetime.now(timezone.utc))
        out += [{"id": x.id, "kind": kind, "caption": x.caption[:80], "product_id": linked.get(x.id, ""),
                 "date": x.created_at.date().isoformat()}
                for x in q.order_by(model.created_at.desc()).limit(20)]
    return out


@router.post("/market/posts/{post_id}/product")
def attach_product(post_id: str, data: AttachIn, me: User = Depends(get_current_user),
                   db: Session = Depends(get_db)):
    post = db.get(LifePost, post_id) or db.get(Reel, post_id)
    s = _my_shop(db, me)
    if not post or post.user_id != me.id or not s or s.status != "approved":
        raise HTTPException(404, "Post not found")
    row = db.get(PostProduct, post_id)
    if not data.product_id:
        if row:
            db.delete(row)
    else:
        p = db.get(Product, data.product_id)
        if not p or p.shop_id != s.id:
            raise HTTPException(404, "Product not found")
        row = row or PostProduct(post_id=post_id)
        row.product_id = p.id
        db.add(row)
    db.commit()
    return {"ok": True}


@router.get("/market/posts/{post_id}/product")
def post_product(post_id: str, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    row = db.get(PostProduct, post_id)
    found = browse(category="", mine=False, saved="", search="", product=row.product_id, shop="",
                   collection="", me=me, db=db) if row else []
    return {"product": found[0] if found else None}


@router.get("/admin/market/growth")
def admin_growth(ctx: AdminContext = Depends(require_perm("verification.read")), db: Session = Depends(get_db)):
    now = datetime.now(timezone.utc)
    week, month = now - timedelta(days=7), now - timedelta(days=30)
    orders = db.query(func.count(Order.id))
    total = orders.scalar()
    complaints = orders.filter(Order.status.in_(("disputed", "resolved"))).scalar()
    delivered = db.query(Order).filter(Order.status == "received")
    return {
        "users": db.query(func.count(User.id)).scalar(),
        "new_users_30": db.query(func.count(User.id)).filter(User.created_at >= month).scalar(),
        "active_7": db.query(func.count(Profile.user_id)).filter(Profile.last_seen >= week).scalar(),
        "active_30": db.query(func.count(Profile.user_id)).filter(Profile.last_seen >= month).scalar(),
        "sellers": db.query(func.count(Shop.id)).filter(Shop.status == "approved").scalar(),
        "badges": db.query(func.count(ShopBadge.shop_id)).scalar(),
        "buyers": db.query(func.count(func.distinct(Order.buyer_id))).filter(Order.status == "received").scalar(),
        "delivered": delivered.count(),
        "sales_value": db.query(func.coalesce(func.sum(Order.total), 0)).filter(Order.status == "received").scalar(),
        "complaint_rate": round(100 * complaints / total, 1) if total else 0,
    }
