"""Pure helpers for the crypto (USDT) payment provider NOWPayments."""

from __future__ import annotations

import hashlib
import hmac
import json

PAID_STATES = ("finished", "confirmed")        # money has arrived
FAILED_STATES = ("failed", "expired", "refunded")


def sign_ipn(payload: dict, ipn_secret: str) -> str:
    """NOWPayments signs the JSON body (keys sorted, no spaces) with HMAC-SHA512."""
    msg = json.dumps(payload, separators=(",", ":"), sort_keys=True)
    return hmac.new(ipn_secret.encode(), msg.encode(), hashlib.sha512).hexdigest()


def ipn_is_genuine(payload: dict, signature: str | None, ipn_secret: str) -> bool:
    if not ipn_secret or not signature:
        return False
    return hmac.compare_digest(sign_ipn(payload, ipn_secret), signature.strip().lower())


def judge_payment(api_payment: dict, expected_cents: int, expected_order_id: str) -> str:
    """Decide from NOWPayments' own record (never from the webhook body):
    'paid' | 'underpaid' | 'failed' | 'pending'."""
    if str(api_payment.get("order_id")) != str(expected_order_id):
        return "failed"
    state = str(api_payment.get("payment_status", "")).lower()
    if state in FAILED_STATES:
        return "failed"
    if state == "partially_paid":
        return "underpaid"
    if state not in PAID_STATES:
        return "pending"
    try:
        price = round(float(api_payment.get("price_amount", 0)) * 100)
    except (TypeError, ValueError):
        return "failed"
    if str(api_payment.get("price_currency", "")).lower() != "usd" or price < expected_cents:
        return "failed"
    return "paid"
