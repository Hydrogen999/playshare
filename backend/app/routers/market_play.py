"""The seller's monthly fee, paid through Google Play Billing and checked with Google."""
import hashlib
import json
import os
from datetime import datetime, timezone
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.database import get_db
from app.deps import get_current_user
from app.models.market import MarketPayment, Shop, ShopBilling
from app.models.play_purchase import PlayPurchase
from app.models.user import User
from app.services import market_billing as billing
from app.services.ratelimit import guard

router = APIRouter(prefix="/api/v1/market/fee/google", tags=["market fee"])

PACKAGE = "com.zuno87a64"
PRODUCT = "zuno_seller_month"


def _key() -> str:
    return os.environ.get("GOOGLE_PLAY_SERVICE_ACCOUNT", "").strip()


def _session():
    from google.auth.transport.requests import AuthorizedSession
    from google.oauth2 import service_account

    creds = service_account.Credentials.from_service_account_info(
        json.loads(_key()), scopes=["https://www.googleapis.com/auth/androidpublisher"])
    return AuthorizedSession(creds)


def _url(token: str, product: str) -> str:
    return (f"https://androidpublisher.googleapis.com/androidpublisher/v3/applications/{PACKAGE}"
            f"/purchases/products/{product}/tokens/{quote(token, safe='')}")


def google_purchase(token: str, product: str = PRODUCT) -> dict:
    r = _session().get(_url(token, product), timeout=20)
    r.raise_for_status()
    return r.json()


def google_consume(token: str, product: str = PRODUCT) -> None:
    _session().post(_url(token, product) + ":consume", timeout=20).raise_for_status()


class TokenIn(BaseModel):
    token: str = Field(min_length=10, max_length=2000)


@router.get("")
def config(me: User = Depends(get_current_user)):
    return {"enabled": bool(_key()), "product_id": PRODUCT, "account_id": me.id}


@router.post("")
def redeem(data: TokenIn, request: Request, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    guard(request, "playfee", 20, 3600, me.id)
    if not _key():
        raise HTTPException(503, "Google Play payment is not set up yet.")
    shop = db.query(Shop).filter(Shop.owner_id == me.id, Shop.status == "approved").first()
    if not shop:
        raise HTTPException(403, "Your shop must be approved first.")
    try:
        bought = google_purchase(data.token)
    except Exception:
        raise HTTPException(502, "Could not check the payment with Google. Try again.") from None
    if bought.get("purchaseState") != 0:
        raise HTTPException(402, "This payment is not complete.")
    if bought.get("obfuscatedExternalAccountId") != me.id:
        raise HTTPException(403, "This purchase belongs to another account.")

    key = hashlib.sha256(data.token.encode()).hexdigest()
    if not db.get(PlayPurchase, key):
        cfg = billing.settings_row(db)
        bill = db.get(ShopBilling, shop.id)
        if not bill:
            bill = ShopBilling(shop_id=shop.id, approved_at=shop.created_at)
            db.add(bill)
            db.flush()
        start = max(datetime.now(timezone.utc), billing.status(shop, bill, cfg)["free_end"],
                    billing.aware(bill.paid_until) or datetime.now(timezone.utc))
        bill.paid_until = billing.add_months(start, 1)
        db.add(PlayPurchase(token_hash=key, user_id=me.id, order_id=str(bought.get("orderId", ""))[:64]))
        db.add(MarketPayment(shop_id=shop.id, admin_id="google_play", months=1, amount=cfg.monthly_fee))
        try:
            db.commit()
        except IntegrityError:      # the same purchase arrived twice at once
            db.rollback()
    elif db.get(PlayPurchase, key).user_id != me.id:
        raise HTTPException(403, "This purchase belongs to another account.")
    try:
        google_consume(data.token)  # lets the seller buy the next month
    except Exception as e:
        print(f"[play] consume failed, the app will retry: {e.__class__.__name__}")
        raise HTTPException(502, "Payment saved. Open this page again to finish.") from None
    return {"ok": True}
