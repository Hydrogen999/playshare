"""Talks to the payment providers. Prices are always US dollars.
 - USDT (crypto): NOWPayments hosted invoice, confirmed by a signed webhook AND by asking their API.
 - Card / Google Pay: Flutterwave hosted checkout in USD (verified with verify_by_reference)."""

from __future__ import annotations

from urllib.parse import urlparse

import httpx

from app.config import settings
from app.services import verification_payments as fp


class GatewayError(Exception):
    pass


def public_base() -> str:
    if settings.PUBLIC_BASE_URL.startswith("https://"):
        return settings.PUBLIC_BASE_URL.rstrip("/")
    u = urlparse(settings.FLW_CALLBACK_URL)
    return f"{u.scheme}://{u.netloc}" if u.scheme and u.netloc else "http://localhost:8000"


def methods() -> list[dict]:
    out = []
    if settings.NOWPAYMENTS_API_KEY and settings.NOWPAYMENTS_IPN_SECRET:
        out.append({"id": "usdt", "label": "USDT (crypto)"})
    if settings.FLW_SECRET_KEY:
        out.append({"id": "card", "label": "Card or Google Pay"})
    return out


def _np_headers() -> dict:
    return {"x-api-key": settings.NOWPAYMENTS_API_KEY, "Content-Type": "application/json"}


def nowpayments_invoice(order_id: str, amount_cents: int, description: str) -> tuple[str, str]:
    if not (settings.NOWPAYMENTS_API_KEY and settings.NOWPAYMENTS_IPN_SECRET):
        raise GatewayError("USDT payments are not set up yet.")
    base = public_base()
    body = {
        "price_amount": round(amount_cents / 100, 2),
        "price_currency": "usd",
        "order_id": order_id,
        "order_description": description[:120],
        "ipn_callback_url": f"{base}/api/v1/pay/nowpayments/ipn",
        "success_url": f"{base}/pay/done",
        "cancel_url": f"{base}/pay/done",
    }
    if settings.NOWPAYMENTS_PAY_CURRENCY:
        body["pay_currency"] = settings.NOWPAYMENTS_PAY_CURRENCY
    try:
        r = httpx.post(f"{settings.NOWPAYMENTS_BASE_URL}/invoice", headers=_np_headers(), json=body, timeout=20)
        d = r.json()
    except Exception:
        raise GatewayError("The payment service is unreachable. Try again soon.") from None
    url = d.get("invoice_url")
    if not isinstance(url, str) or not url.startswith("https://"):
        raise GatewayError("Could not start the USDT payment. Try again later.")
    return str(d.get("id", "")), url


def nowpayments_payment(payment_id) -> dict:
    """NOWPayments' own record of a payment (the only thing we trust)."""
    try:
        r = httpx.get(f"{settings.NOWPAYMENTS_BASE_URL}/payment/{payment_id}", headers=_np_headers(), timeout=20)
        d = r.json()
    except Exception:
        raise GatewayError("Could not verify the payment right now.") from None
    if not isinstance(d, dict) or "payment_status" not in d:
        raise GatewayError("Could not verify the payment right now.")
    return d


def flutterwave_checkout(tx_ref: str, amount_cents: int, email: str, name: str, title: str, meta: dict) -> str:
    if not settings.FLW_SECRET_KEY:
        raise GatewayError("Card payments are not set up yet.")
    resp = fp._default_http("POST", f"{settings.FLW_BASE_URL}/payments", {
        "tx_ref": tx_ref,
        "amount": str(amount_cents / 100),
        "currency": "USD",
        "redirect_url": f"{public_base()}/pay/done",
        "customer": {"email": email, "name": name or "Customer"},
        "customizations": {"title": settings.APP_NAME, "description": title[:100]},
        "meta": meta,
        "configurations": {"session_duration": 30},
    })
    link = (resp.get("data") or {}).get("link")
    if resp.get("status") != "success" or not isinstance(link, str) or not link.startswith("https://"):
        raise GatewayError("Could not start the card payment. Try again later.")
    return link
