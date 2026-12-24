"""Flutterwave integration — global USD/EUR/GBP payments."""

import asyncio
import base64
import uuid
from datetime import datetime, timezone

import httpx
from sqlalchemy.orm import Session

from app.config import settings
from app.services.payment_checks import check_payment
from app.models.purchase import Purchase
from app.services.ledger import grant_tokens

# Coin packs come from the admin settings (Gifts and payouts > Coin packs), so a price change needs no new app.
def _packs() -> list[dict]:
    from app.services import ops
    out = []
    for p in ops.get("money")["coin_packs"]:
        coins, cents = int(p["coins"]), int(p["cents"])
        out.append({"id": f"pack_{cents}_{coins}", "coins": coins, "amount_usd": round(cents / 100, 2),
                    "label": f"{coins:,} PlayCoins", "price_label": f"${cents / 100:,.2f}"})
    return out


DEFAULT_CURRENCY = "USD"


def list_usd_packs() -> list[dict]:
    return _packs()


def get_usd_pack(pack_id: str) -> dict | None:
    return next((p for p in _packs() if p["id"] == pack_id), None)


def is_flw_configured() -> bool:
    return bool(settings.FLW_SECRET_KEY)


def _make_client() -> httpx.AsyncClient:
    """Force IPv4 to avoid DNS/network issues on some ISPs."""
    try:
        transport = httpx.AsyncHTTPTransport(local_address="0.0.0.0", retries=2)
        return httpx.AsyncClient(timeout=25, transport=transport)
    except Exception:
        # Fallback if transport trick fails
        return httpx.AsyncClient(timeout=25)


async def _post_with_retry(url: str, json_body: dict, headers: dict, attempts: int = 3):
    """POST with retry on network errors."""
    last_err = None
    for i in range(attempts):
        try:
            async with _make_client() as client:
                r = await client.post(url, json=json_body, headers=headers)
                return r.json()
        except Exception as e:
            last_err = e
            if i < attempts - 1:
                await asyncio.sleep(1.5)
    raise last_err if last_err else RuntimeError("Request failed")


async def _get_with_retry(url: str, headers: dict, attempts: int = 3):
    """GET with retry on network errors."""
    last_err = None
    for i in range(attempts):
        try:
            async with _make_client() as client:
                r = await client.get(url, headers=headers)
                return r.json()
        except Exception as e:
            last_err = e
            if i < attempts - 1:
                await asyncio.sleep(1.5)
    raise last_err if last_err else RuntimeError("Request failed")


async def initialize_transaction(
    db: Session,
    user_id: str,
    user_email: str,
    user_username: str,
    pack_id: str,
) -> dict:
    """Create Purchase row + initialize Flutterwave transaction."""
    if pack_id.startswith("gift:"):          # "gift:<id>:<qty>", price comes from the server
        from app.models.monetize import Gift
        _, gid, qty = (pack_id.split(":") + ["", ""])[:3]
        g = db.get(Gift, gid)
        ok = g is not None and g.active and qty.isdigit() and 1 <= int(qty) <= 99
        pack = {"coins": 0, "amount_usd": g.price_cents * int(qty) / 100, "label": f"{qty} x {g.name}",
                "price_label": f"${g.price_cents * int(qty) / 100:,.2f}"} if ok else None
    else:
        pack = get_usd_pack(pack_id)
    if not pack:
        return {"ok": False, "error": "Invalid pack"}

    if not is_flw_configured():
        return {"ok": False, "error": "Global payments not configured yet"}

    if pack_id.startswith("gift:"):
        pack_id = f"gift:{base64.urlsafe_b64encode(uuid.UUID(gid).bytes).decode().rstrip('=')}:{qty}"
    tx_ref = f"flw_{uuid.uuid4().hex[:24]}"
    amount_cents = int(round(pack["amount_usd"] * 100))
    from app.services.restrict import spend_problem
    problem = spend_problem(db, user_id, amount_cents)
    if problem:
        return {"ok": False, "error": problem}

    purchase = Purchase(
        user_id=user_id,
        reference=tx_ref,
        pack_id=pack_id,
        coins=pack["coins"],
        amount_kobo=amount_cents,
        currency=DEFAULT_CURRENCY,
        status="pending",
    )
    db.add(purchase)
    db.commit()

    body = {
        "tx_ref": tx_ref,
        "amount": str(pack["amount_usd"]),
        "currency": DEFAULT_CURRENCY,
        "redirect_url": settings.FLW_CALLBACK_URL,
        "customer": {
            "email": user_email,
            "name": user_username,
        },
        "customizations": {
            "title": "Zuno",
            "description": f"{pack['label']} — {pack['price_label']}",
        },
        "meta": {
            "user_id": user_id,
            "pack_id": pack_id,
            "coins": pack["coins"],
        },
    }
    headers = {
        "Authorization": f"Bearer {settings.FLW_SECRET_KEY}",
        "Content-Type": "application/json",
    }

    try:
        data = await _post_with_retry(
            f"{settings.FLW_BASE_URL}/payments",
            body,
            headers,
        )
    except Exception as e:
        return {"ok": False, "error": f"Flutterwave error: {e}"}

    if data.get("status") != "success":
        return {"ok": False, "error": data.get("message", "Init failed")}

    return {
        "ok": True,
        "reference": tx_ref,
        "authorization_url": data["data"]["link"],
    }


async def verify_transaction(db: Session, tx_ref: str) -> dict:
    """Verify via Flutterwave API, then grant coins (idempotent)."""
    if not is_flw_configured():
        return {"ok": False, "error": "Not configured"}

    purchase = db.query(Purchase).filter(Purchase.reference == tx_ref).with_for_update().first()
    if not purchase:
        return {"ok": False, "error": "Unknown reference"}

    if purchase.status == "paid":
        return {"ok": True, "already_paid": True, "coins": purchase.coins}

    headers = {"Authorization": f"Bearer {settings.FLW_SECRET_KEY}"}
    try:
        data = await _get_with_retry(
            f"{settings.FLW_BASE_URL}/transactions/verify_by_reference?tx_ref={tx_ref}",
            headers,
        )
    except Exception as e:
        return {"ok": False, "error": f"Verify failed: {e}"}

    if data.get("status") != "success":
        return {"ok": False, "error": data.get("message", "Verify failed")}

    tx = data.get("data", {})
    if tx.get("status") != "successful":
        purchase.status = "failed"
        db.commit()
        return {"ok": False, "error": f"Payment not successful: {tx.get('status')}"}

    problem = check_payment(tx, expected_amount_minor=purchase.amount_kobo, expected_currency=purchase.currency,
                            reference=tx_ref, amount_in_major_units=True)
    if problem:
        return {"ok": False, "error": f"{problem} — contact support"}

    # one commit: "paid" and the goods are saved together, or neither is
    try:
        purchase.status = "paid"
        purchase.paystack_ref = str(tx.get("id"))
        purchase.paid_at = datetime.now(timezone.utc)
        if purchase.pack_id.startswith("gift:"):
            from app.models.monetize import GiftLot
            _, key, qty = purchase.pack_id.split(":")
            gid = str(uuid.UUID(bytes=base64.urlsafe_b64decode(key + "==")))
            unit = purchase.amount_kobo // int(qty)
            lot = db.query(GiftLot).filter_by(user_id=purchase.user_id, gift_id=gid, unit_cents=unit).with_for_update().first()
            if lot is None:
                lot = GiftLot(user_id=purchase.user_id, gift_id=gid, unit_cents=unit, quantity=0)
                db.add(lot)
            lot.quantity += int(qty)
        else:
            grant_tokens(db, purchase.user_id, purchase.coins, reason=f"purchase_{purchase.pack_id}",
                         idempotency_key=f"flw_grant:{purchase.reference}")
        db.commit()
    except Exception as e:
        db.rollback()
        return {"ok": False, "error": f"Grant failed: {e}"}

    return {"ok": True, "coins": purchase.coins}


def verify_webhook_hash(header_value: str) -> bool:
    """Flutterwave sends verif-hash header that matches the secret hash you set."""
    if not settings.FLW_SECRET_HASH or not header_value:
        return False
    import hmac
    return hmac.compare_digest(header_value.encode(), settings.FLW_SECRET_HASH.encode())