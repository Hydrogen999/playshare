"""One way to pay for anything (Premium, ads), in US dollars. The server decides the price;
a purchase only becomes 'paid' after the provider confirms it. Safe to call settle twice."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

from sqlalchemy.orm import Session

from app.models.money import Checkout, RevenueEvent
from app.models.premium import PremiumSubscription
from app.models.promo import AdCampaign
from app.models.social import Notification
from app.models.user import User
from app.services import gateway, premium as prem
from app.services import gateway_rules as gr
from app.services import verification_payments as fp
from app.config import settings


class CheckoutError(Exception):
    def __init__(self, status_code: int, message: str):
        super().__init__(message)
        self.status_code = status_code
        self.message = message


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _aware(d):
    return d if d is None or d.tzinfo else d.replace(tzinfo=timezone.utc)


def _price(db: Session, user: User, kind: str, ref: str) -> tuple[int, str]:
    if kind == "premium":
        plan = prem.get_plan(ref)
        if not plan:
            raise CheckoutError(404, "Unknown plan.")
        return int(plan["amount_cents"]), plan["label"]
    if kind == "ads":
        c = db.get(AdCampaign, ref)
        if not c or c.advertiser_id != user.id:
            raise CheckoutError(404, "Ad not found.")
        if c.status != "awaiting_payment":
            raise CheckoutError(409, "This ad does not need a payment.")
        return int(c.price_cents), f"Ad: {c.business_name} ({c.package})"
    if kind == "verification":
        from app.models.verification import VerificationApplication as VA, VerificationDocument as VD
        from app.services import verification_rules as vr
        a = db.get(VA, ref)
        if not a or a.user_id != user.id:
            raise CheckoutError(404, "Application not found.")
        if a.status != "payment_pending":
            raise CheckoutError(409, "This application does not need a payment.")
        if not db.query(VD).filter(VD.application_id == a.id, VD.deleted_at.is_(None)).count():
            raise CheckoutError(422, "Upload at least one supporting document first.")
        return vr.fee_cents(), "Account verification"
    raise CheckoutError(400, "Unknown product.")


def create(db: Session, user: User, kind: str, ref: str, method: str) -> dict:
    amount, title = _price(db, user, kind, ref)
    if method not in {m["id"] for m in gateway.methods()}:
        raise CheckoutError(503, "That payment method is not available yet.")
    since = _now() - timedelta(minutes=20)
    existing = db.query(Checkout).filter(
        Checkout.user_id == user.id, Checkout.kind == kind, Checkout.ref == ref,
        Checkout.provider == ("nowpayments" if method == "usdt" else "flutterwave"),
        Checkout.status == "pending", Checkout.created_at >= since, Checkout.pay_url.is_not(None)).first()
    if existing:
        return _public(existing, method)
    ch = Checkout(user_id=user.id, kind=kind, ref=ref, amount_cents=amount, currency="USD",
                  provider="nowpayments" if method == "usdt" else "flutterwave", provider_ref="", meta={"title": title})
    db.add(ch)
    db.flush()
    try:
        if method == "usdt":
            ch.provider_ref, ch.pay_url = gateway.nowpayments_invoice(ch.id, amount, title)
        else:
            ch.provider_ref = f"chk_{ch.id.replace('-', '')[:24]}"
            ch.pay_url = gateway.flutterwave_checkout(ch.provider_ref, amount, user.email, user.username, title,
                                                      {"checkout_id": ch.id, "kind": kind})
    except gateway.GatewayError as e:
        db.rollback()
        raise CheckoutError(503, str(e)) from None
    db.commit()
    return _public(ch, method)


def _public(ch: Checkout, method: str | None = None) -> dict:
    return {"checkout_id": ch.id, "url": ch.pay_url, "amount_cents": ch.amount_cents, "currency": "USD",
            "status": ch.status, "method": method or ("usdt" if ch.provider == "nowpayments" else "card")}


def status(db: Session, user: User, checkout_id: str, refresh: bool = False) -> dict:
    ch = db.get(Checkout, checkout_id)
    if not ch or ch.user_id != user.id:
        raise CheckoutError(404, "Payment not found.")
    if refresh and ch.status == "pending" and ch.provider == "flutterwave":
        try:
            settle_card(db, ch.provider_ref)
            db.refresh(ch)
        except fp.PaymentUnavailable:
            pass
    return _public(ch)


# --------------------------------------------------------------- fulfilment
def _fulfil(db: Session, ch: Checkout) -> None:
    now = _now()
    if ch.kind == "premium":
        plan = prem.get_plan(ch.ref)
        days = plan["days"] if plan else 30
        live = (db.query(PremiumSubscription)
                .filter(PremiumSubscription.user_id == ch.user_id, PremiumSubscription.status == "active")
                .order_by(PremiumSubscription.expires_at.desc()).first())
        base = max(now, _aware(live.expires_at)) if live and live.expires_at else now
        db.add(PremiumSubscription(user_id=ch.user_id, plan=ch.ref, reference=f"chk_{ch.id}", amount_kobo=ch.amount_cents,
                                   currency="USD", status="active", starts_at=now, expires_at=base + timedelta(days=days)))
        _note(db, ch.user_id, "premium", "Premium is active. Enjoy no ads, 2x rewards and more!")
    elif ch.kind == "verification":
        from app.models.verification import VerificationApplication as VA, VerificationPayment as VP
        from app.services import verification_rules as vr
        a = db.get(VA, ch.ref)
        if a and a.status == "payment_pending":
            db.add(VP(application_id=a.id, provider=ch.provider, provider_reference=f"chk_{ch.id}",
                      amount_cents=ch.amount_cents, currency="USD", status="paid"))
            a.status = vr.next_status(a.status, "payment_confirmed")
            _note(db, ch.user_id, "verification", "Payment confirmed. Your verification application is under review.")
    elif ch.kind == "ads":
        c = db.get(AdCampaign, ch.ref)
        if c and c.status == "awaiting_payment":
            c.status, c.paid_at = "pending_review", now
            _note(db, ch.user_id, "ads", "Payment received. Your ad is now waiting for approval.")
    db.add(RevenueEvent(kind=ch.kind, user_id=ch.user_id, amount_cents=ch.amount_cents, provider=ch.provider, ref=ch.id))


def _note(db: Session, user_id: str, kind: str, message: str) -> None:
    db.add(Notification(user_id=user_id, type=kind, payload=json.dumps({"message": message})))


def _mark(db: Session, ch: Checkout, verdict: str) -> str:
    if ch.status != "pending":
        return ch.status
    if verdict == "paid":
        ch.status, ch.paid_at = "paid", _now()
        _fulfil(db, ch)
    elif verdict in ("failed", "underpaid"):
        ch.status = verdict
        if verdict == "underpaid":
            _note(db, ch.user_id, ch.kind, "Your payment was less than the price, so it was not applied. Contact support.")
    db.commit()
    return ch.status


# ---------------------------------------------------------------- USDT
def on_nowpayments_ipn(db: Session, signature: str | None, body: dict) -> str:
    """Webhook. The signature must be genuine, and we still confirm the payment with NOWPayments' API."""
    if not gr.ipn_is_genuine(body, signature, settings.NOWPAYMENTS_IPN_SECRET):
        raise CheckoutError(400, "Invalid signature.")
    order_id = str(body.get("order_id", ""))
    ch = db.query(Checkout).filter(Checkout.id == order_id).with_for_update().first()
    if not ch or ch.provider != "nowpayments":
        return "ignored"
    if ch.status != "pending":
        db.rollback()
        return ch.status
    try:
        record = gateway.nowpayments_payment(body.get("payment_id"))
    except gateway.GatewayError:
        db.rollback()
        raise CheckoutError(503, "Try again later.") from None     # the provider will resend
    return _mark(db, ch, gr.judge_payment(record, ch.amount_cents, ch.id))


# ---------------------------------------------------------------- card
def settle_card(db: Session, tx_ref: str) -> str:
    ch = db.query(Checkout).filter(Checkout.provider_ref == tx_ref, Checkout.provider == "flutterwave").with_for_update().first()
    if not ch:
        return "unknown"
    if ch.status != "pending":
        db.rollback()
        return ch.status
    v = fp.verify_by_reference(tx_ref)          # raises PaymentUnavailable on a temporary problem
    if v is None:
        db.rollback()
        return "pending"
    if v["status"] == "successful":
        ok = v["amount_cents"] >= ch.amount_cents and v["currency"].upper() == "USD"
        return _mark(db, ch, "paid" if ok else "failed")
    if v["status"] in ("failed", "cancelled"):
        return _mark(db, ch, "failed")
    db.rollback()
    return "pending"
