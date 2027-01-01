"""Coins, gifts, ad boosts and verification bought through Google Play.

The server sets every price. A price of N US cents is the Play product zuno_usd_N."""
import base64
import hashlib
import uuid
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.database import get_db
from app.deps import get_current_user
from app.models.money import Checkout
from app.models.monetize import Gift, GiftLot
from app.models.play_purchase import PlayIntent, PlayPurchase, PlayRefund
from app.models.purchase import Purchase
from app.models.user import User
from app.routers import market_play as play
from app.services import checkout
from app.services.admin_deps import AdminContext, require_perm
from app.services.flutterwave import get_usd_pack
from app.services.ledger import grant_tokens
from app.services.ratelimit import guard
from app.services.restrict import spend_problem

router = APIRouter(prefix="/api/v1/pay/play", tags=["payments"])


class StartIn(BaseModel):
    kind: str
    ref: str = Field(max_length=80)


class RedeemIn(BaseModel):
    product_id: str = Field(max_length=40)
    token: str = Field(min_length=10, max_length=2000)


def _cents(db: Session, me: User, kind: str, ref: str) -> int:
    if kind == "coins":
        pack = get_usd_pack(ref)
        if pack:
            return int(round(pack["amount_usd"] * 100))
    elif kind == "gift":
        g = db.get(Gift, ref)
        if g and g.active:
            return int(g.price_cents)
    elif kind in ("ads", "verification"):
        try:
            return checkout._price(db, me, kind, ref)[0]
        except checkout.CheckoutError as e:
            raise HTTPException(e.status_code, e.message) from None
    raise HTTPException(404, "This item is not available.")


def _deliver(db: Session, me: User, kind: str, ref: str, cents: int, key: str) -> None:
    """Adds the goods to the current transaction. The caller commits."""
    now = datetime.now(timezone.utc)
    if kind in ("ads", "verification"):
        ch = Checkout(user_id=me.id, kind=kind, ref=ref, amount_cents=cents, currency="USD",
                      provider="google_play", provider_ref=f"gp_{key[:28]}", status="paid", paid_at=now, meta={})
        db.add(ch)
        db.flush()
        checkout._fulfil(db, ch)
        return
    if kind == "coins":
        pack = get_usd_pack(ref)
        coins, pack_id = pack["coins"], ref
        grant_tokens(db, me.id, coins, reason=f"purchase_{ref}", idempotency_key=f"gp:{key[:40]}")
    else:
        short = base64.urlsafe_b64encode(uuid.UUID(ref).bytes).decode().rstrip("=")
        coins, pack_id = 0, f"gift:{short}:1"
        lot = db.query(GiftLot).filter_by(user_id=me.id, gift_id=ref, unit_cents=cents).with_for_update().first()
        if not lot:
            lot = GiftLot(user_id=me.id, gift_id=ref, unit_cents=cents, quantity=0)
            db.add(lot)
        lot.quantity += 1
    db.add(Purchase(user_id=me.id, reference=f"gp_{key[:28]}", pack_id=pack_id, coins=coins,
                    amount_kobo=cents, currency="USD", status="paid", paid_at=now))


@router.post("/start")
def start(data: StartIn, request: Request, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    guard(request, "playstart", 40, 3600, me.id)
    if not play._key():
        raise HTTPException(503, "Google Play payment is not set up yet.")
    cents = _cents(db, me, data.kind, data.ref)
    problem = spend_problem(db, me.id, cents)
    if problem:
        raise HTTPException(403, problem)
    product = f"zuno_usd_{cents}"
    db.merge(PlayIntent(user_id=me.id, product_id=product, kind=data.kind, ref=data.ref))
    db.commit()
    return {"product_id": product, "account_id": me.id}


@router.post("/redeem")
def redeem(data: RedeemIn, request: Request, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    guard(request, "playredeem", 40, 3600, me.id)
    if not play._key():
        raise HTTPException(503, "Google Play payment is not set up yet.")
    key = hashlib.sha256(data.token.encode()).hexdigest()
    used = db.get(PlayPurchase, key)
    if used and used.user_id != me.id:
        raise HTTPException(403, "This purchase belongs to another account.")
    if not used:
        intent = db.get(PlayIntent, (me.id, data.product_id))
        if not intent:
            raise HTTPException(404, "We could not match this payment. Contact support.")
        try:
            bought = play.google_purchase(data.token, data.product_id)
        except Exception:
            raise HTTPException(502, "Could not check the payment with Google. Try again.") from None
        if bought.get("purchaseState") != 0:
            raise HTTPException(402, "This payment is not complete.")
        if bought.get("obfuscatedExternalAccountId") != me.id:
            raise HTTPException(403, "This purchase belongs to another account.")
        cents = _cents(db, me, intent.kind, intent.ref)  # refuses an ad or application already paid
        if f"zuno_usd_{cents}" != data.product_id:
            raise HTTPException(409, "The price has changed. Google will refund a payment we do not accept.")
        db.add(PlayPurchase(token_hash=key, user_id=me.id, order_id=str(bought.get("orderId", ""))[:64]))
        try:
            db.flush()
            _deliver(db, me, intent.kind, intent.ref, cents, key)
            db.commit()
        except IntegrityError:  # the same purchase arrived twice at once
            db.rollback()
    try:
        play.google_consume(data.token, data.product_id)
    except Exception:
        raise HTTPException(502, "Your purchase is saved. Try again to finish.") from None
    return {"ok": True}


@router.get("/admin/refunds")
def admin_refunds(ctx: AdminContext = Depends(require_perm("verification.read")), db: Session = Depends(get_db)):
    rows = (db.query(PlayRefund, User.username).join(User, User.id == PlayRefund.user_id)
            .filter(PlayRefund.cleared == "").order_by(PlayRefund.created_at.desc()).limit(200).all())
    return [{"id": x.token_hash, "user": u, "taken_back": x.taken_back,
             "date": x.created_at.date().isoformat()} for x, u in rows]


@router.post("/admin/refunds/{key}/clear")
def admin_clear(key: str, ctx: AdminContext = Depends(require_perm("settings.write", fresh=True)),
                db: Session = Depends(get_db)):
    row = db.get(PlayRefund, key)
    if not row:
        raise HTTPException(404, "Not found")
    row.cleared = ctx.user.id
    db.commit()
    return {"ok": True}
