"""Zuno Market, step 1: seller applications, admin approval, product listing and browsing.
No money passes through Zuno."""
import re
from datetime import datetime, timezone

from fastapi import APIRouter, BackgroundTasks, Depends, File, HTTPException, Request, Response, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import case
from sqlalchemy.orm import Session

from app.database import get_db
from app.deps import get_current_user
from app.models.market import (MarketPayment, Order, Product, Review, Shop, ShopBadge, ShopBilling,
                               SavedItem, ShopAccount, ShopDocument, ShopFollow, ShopReport)
from app.models.safety import MediaFile
from app.models.user import User
from app.services import fcm
from app.services import market_billing as billing
from app.services import market_trust as trust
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


class ProductIn(BaseModel):
    name: str = Field(min_length=3, max_length=80)
    description: str = Field("", max_length=1000)
    category: str
    price: int = Field(gt=0, le=1_000_000_000)
    image_url: str


class DecideIn(BaseModel):
    approve: bool
    note: str = Field("", max_length=200)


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
            "state": s.state, "shop_id": s.id, "seller_id": s.owner_id, "seller_username": username}


@router.get("/market/shop/me")
def my_shop(me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    s = _my_shop(db, me)
    bill = billing.status(s, db.get(ShopBilling, s.id), billing.settings_row(db)) if s else None
    return {"shop": _shop_out(s) if s else None, "billing": bill,
            "documents": _doc_kinds(db, s.id) if s else []}


@router.post("/market/shop")
def apply(data: ShopIn, request: Request, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    guard(request, "marketapply", 10, 3600, me.id)
    if not _country(me):
        raise HTTPException(400, "Set your country in your profile first.")
    s = _my_shop(db, me)
    if s and s.status != "rejected":
        raise HTTPException(409, "You already have a shop or an application.")
    s = s or Shop(owner_id=me.id)
    s.name, s.about, s.state = data.name.strip(), data.about.strip(), data.state.strip()
    s.reg_number, s.country = data.reg_number.strip(), _country(me)
    s.status, s.note = "pending", ""
    db.add(s)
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


@router.get("/market/products")
def browse(category: str = "", mine: bool = False, saved: str = "", me: User = Depends(get_current_user), db: Session = Depends(get_db)):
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
    if category:
        q = q.filter(Product.category == category)
    overdue = billing.overdue_shop_ids(db)
    if overdue and not mine:
        q = q.filter(Shop.id.notin_(overdue))
    hidden = blocked_ids(db, me.id)
    if hidden:
        q = q.filter(Shop.owner_id.notin_(hidden))
    local_first = case((Shop.country == _country(me), 0), else_=1)
    rows = q.order_by(local_first, Product.created_at.desc()).limit(100).all()
    held = trust.held_ids(db)
    info = {i: trust.summary(db, i, held) for i in {s.id for _, s, _ in rows}}
    return [{**_product_out(p, s, u), **info[s.id], "cart_qty": cart.get(p.id, 0),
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
    s.status = "approved" if data.approve else "rejected"
    s.note = data.note.strip()
    if data.approve and not db.get(ShopBilling, s.id):
        db.add(ShopBilling(shop_id=s.id))       # the free year starts now
    db.commit()
    return _shop_out(s)


class FeeIn(BaseModel):
    fee_on: bool
    monthly_fee: int = Field(ge=0, le=10_000_000)
    free_months: int = Field(ge=0, le=60)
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
        "settings": {k: getattr(cfg, k) for k in ("fee_on", "monthly_fee", "free_months", "pay_to")},
        "products": db.query(Product).count(),
        "collected": sum(a for (a,) in db.query(MarketPayment.amount).all()),
        "shops": [{**_shop_out(s), "owner": u, **({"billing": billing.status(s, b, cfg)}), "trust": trust.summary(db, s.id, held), "documents": _doc_kinds(db, s.id),
                   "account_name": getattr(db.get(ShopAccount, s.id), "holder", ""),
                   "reports": [x.reason for x in db.query(ShopReport).filter(
                       ShopReport.shop_id == s.id, ShopReport.open.is_(True))]} for s, b, u in rows],
    }


@router.post("/admin/market/settings")
def admin_settings(data: FeeIn, ctx: AdminContext = Depends(require_perm("settings.write", fresh=True)),
                   db: Session = Depends(get_db)):
    if data.fee_on and (data.monthly_fee <= 0 or not data.pay_to.strip()):
        raise HTTPException(400, "Set a price and payment details before switching the fee on.")
    cfg = billing.settings_row(db)
    if data.fee_on and not cfg.fee_on:
        cfg.fee_on_since = datetime.now(timezone.utc)
    cfg.fee_on, cfg.monthly_fee = data.fee_on, data.monthly_fee
    cfg.free_months, cfg.pay_to = data.free_months, data.pay_to.strip()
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
    free_until = billing.add_months(billing.aware(bill.approved_at), cfg.free_months)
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
def shop_reviews(shop_id: str, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    rows = (db.query(Review, User.username).join(User, Review.buyer_id == User.id)
            .filter(Review.shop_id == shop_id).order_by(Review.created_at.desc()).limit(50).all())
    return [{"stars": v.stars, "comment": v.comment, "product_name": v.product_name, "by": u} for v, u in rows]


@router.post("/market/shops/{shop_id}/report")
def report_shop(shop_id: str, data: ReportIn, request: Request, me: User = Depends(get_current_user),
                db: Session = Depends(get_db)):
    """One report puts the shop on hold at once, without waiting for an admin."""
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
