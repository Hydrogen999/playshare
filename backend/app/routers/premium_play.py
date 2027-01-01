"""Premium bought through Google Play. Each purchase adds one month or one year."""
import hashlib
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.database import get_db
from app.deps import get_current_user
from app.models.play_purchase import PlayPurchase
from app.models.premium import PremiumSubscription
from app.models.user import User
from app.routers import market_play as play
from app.services.ratelimit import guard

router = APIRouter(prefix="/api/v1/premium/google", tags=["premium"])

PRODUCTS = {"monthly": ("zuno_premium_month", 30), "yearly": ("zuno_premium_year", 365)}


class BuyIn(BaseModel):
    token: str = Field(min_length=10, max_length=2000)
    plan: str


@router.get("")
def config(me: User = Depends(get_current_user)):
    return {"enabled": bool(play._key()), "account_id": me.id,
            "products": {plan: product for plan, (product, _) in PRODUCTS.items()}}


@router.post("")
def redeem(data: BuyIn, request: Request, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    guard(request, "playpremium", 20, 3600, me.id)
    if not play._key():
        raise HTTPException(503, "Google Play payment is not set up yet.")
    if data.plan not in PRODUCTS:
        raise HTTPException(400, "Unknown plan")
    product, days = PRODUCTS[data.plan]
    try:
        bought = play.google_purchase(data.token, product)
    except Exception:
        raise HTTPException(502, "Could not check the payment with Google. Try again.") from None
    if bought.get("purchaseState") != 0:
        raise HTTPException(402, "This payment is not complete.")
    if bought.get("obfuscatedExternalAccountId") != me.id:
        raise HTTPException(403, "This purchase belongs to another account.")

    key = hashlib.sha256(data.token.encode()).hexdigest()
    used = db.get(PlayPurchase, key)
    if used and used.user_id != me.id:
        raise HTTPException(403, "This purchase belongs to another account.")
    if not used:
        now = datetime.now(timezone.utc)
        live = (db.query(PremiumSubscription)
                .filter(PremiumSubscription.user_id == me.id, PremiumSubscription.status == "active")
                .order_by(PremiumSubscription.expires_at.desc()).first())
        end = live.expires_at if live and live.expires_at else now
        end = end if end.tzinfo else end.replace(tzinfo=timezone.utc)
        db.add(PlayPurchase(token_hash=key, user_id=me.id, order_id=str(bought.get("orderId", ""))[:64]))
        db.add(PremiumSubscription(user_id=me.id, plan=data.plan, reference=f"gp_{key[:32]}", amount_kobo=0,
                                   currency="PLAY", status="active", starts_at=now,
                                   expires_at=max(now, end) + timedelta(days=days)))
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
    try:
        play.google_consume(data.token, product)
    except Exception:
        raise HTTPException(502, "Premium is saved. Open this page again to finish.") from None
    return {"ok": True}
