"""Asks Google which purchases were refunded, takes back what is left and holds the account."""
import asyncio
import base64
import uuid
from datetime import datetime, timedelta, timezone

from app.database import SessionLocal
from app.models.market import Shop, ShopBilling
from app.models.money import Checkout
from app.models.monetize import GiftLot
from app.models.play_purchase import PlayPurchase, PlayRefund
from app.models.premium import PremiumSubscription
from app.models.purchase import Purchase
from app.routers import market_play as play
from app.services import market_billing as billing
from app.services.checkout import AdCampaign
from app.services.ledger import TREASURY_ACCOUNT, get_balance, post_transaction

URL = (f"https://androidpublisher.googleapis.com/androidpublisher/v3/applications/{play.PACKAGE}"
       "/purchases/voidedpurchases")


def voided_tokens() -> list[str]:
    session, tokens, page = play._session(), [], None
    for _ in range(20):
        r = session.get(URL, params={"type": 0, **({"token": page} if page else {})}, timeout=30)
        r.raise_for_status()
        body = r.json()
        tokens += [x["purchaseToken"] for x in body.get("voidedPurchases", [])]
        page = (body.get("tokenPagination") or {}).get("nextPageToken")
        if not page:
            break
    return tokens


def _take_back(db, user_id: str, key: str) -> str:
    sub = db.query(PremiumSubscription).filter(PremiumSubscription.reference == f"gp_{key[:32]}").first()
    if sub:
        sub.status = "refunded"
        return "Premium removed"
    ch = db.query(Checkout).filter(Checkout.provider == "google_play", Checkout.provider_ref == f"gp_{key[:28]}").first()
    if ch:
        ch.status = "failed"
        if ch.kind == "ads":
            ad = db.get(AdCampaign, ch.ref)
            if ad:
                ad.status = "rejected"
            return "Ad stopped"
        return "Verification fee refunded: review the application or badge"
    bought = db.query(Purchase).filter(Purchase.reference == f"gp_{key[:28]}").first()
    if bought:
        bought.status = "refunded"
        if bought.pack_id.startswith("gift:"):
            short = bought.pack_id.split(":")[1]
            gift_id = str(uuid.UUID(bytes=base64.urlsafe_b64decode(short + "==")))
            lot = db.query(GiftLot).filter_by(user_id=user_id, gift_id=gift_id, unit_cents=bought.amount_kobo).first()
            if lot and lot.quantity > 0:
                lot.quantity -= 1
                return "Unsent gift removed"
            return "Gift was already sent: check the receiver's earnings"
        take = max(0, min(bought.coins, get_balance(db, user_id)))
        if take:
            post_transaction(db, "refund", [(user_id, -take), (TREASURY_ACCOUNT, take)],
                             idempotency_key=f"gpr:{key[:40]}")
        return f"{take} of {bought.coins} coins removed"
    shop = db.query(Shop).filter(Shop.owner_id == user_id).first()
    bill = db.get(ShopBilling, shop.id) if shop else None
    if bill and bill.paid_until:
        bill.paid_until = billing.aware(bill.paid_until) - timedelta(days=30)
        return "One seller month removed"
    return "Nothing found to remove"


def check(db) -> int:
    """Handles each refund once. Returns how many were new."""
    new = 0
    import hashlib
    for token in voided_tokens():
        key = hashlib.sha256(token.encode()).hexdigest()
        bought = db.get(PlayPurchase, key)
        if not bought or db.get(PlayRefund, key):
            continue
        row = PlayRefund(token_hash=key, user_id=bought.user_id)
        db.add(row)
        db.flush()
        row.taken_back = _take_back(db, bought.user_id, key)[:200]
        db.commit()
        new += 1
    return new


def _run():
    with SessionLocal() as db:
        return check(db)


async def loop():
    while True:
        if play._key():
            try:
                await asyncio.to_thread(_run)
            except Exception as e:
                print(f"[play] refund check failed: {e.__class__.__name__}")
        await asyncio.sleep(6 * 3600)
