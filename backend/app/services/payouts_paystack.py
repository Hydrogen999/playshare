"""Naira withdrawals through Paystack Transfers. Anything doubtful stays in the admin's queue.

Needs PAYSTACK_SECRET_KEY and PAYOUT_NGN_PER_USD (earnings are kept in US cents)."""
import math
import os

import httpx

from app.models.monetize import Withdrawal
from app.models.payout_transfer import PayoutTransfer
from app.services import ops
from app.services import payouts as base

API = "https://api.paystack.co"
MARK = "paystack"  # stored in PayoutTransfer.flw_id


def key() -> str:
    return os.environ.get("PAYSTACK_SECRET_KEY", "").strip()


def rate() -> float:
    try:
        return float(os.environ.get("PAYOUT_NGN_PER_USD", "0"))
    except ValueError:
        return 0.0


def call(method: str, path: str, **kw) -> dict:
    r = httpx.request(method, API + path, timeout=30, headers={"Authorization": f"Bearer {key()}"}, **kw)
    if r.status_code >= 500:
        raise RuntimeError("Paystack is unavailable")
    return r.json()


def bank_code(name: str):
    """Only an unambiguous match on the bank's name."""
    want = base._words(name)
    if not want or want & {"usd", "dom", "dollar", "domiciliary"}:
        return None
    banks = call("GET", "/bank", params={"currency": "NGN", "perPage": 100}).get("data") or []
    found = {b["code"] for b in banks if base._words(b["name"]) == want}
    return found.pop() if len(found) == 1 else None


def auto(db, user_id: str) -> None:
    w = db.query(Withdrawal).filter(Withdrawal.user_id == user_id, Withdrawal.status == "pending").first()
    if not w or not rate() or w.amount_cents > ops.get("restrictions", db)["auto_payout_max_cents"]:
        return
    if db.get(PayoutTransfer, w.id):
        return
    try:
        route = base.route_for(db, w)
        rule = base.country_rules(db).get("NG")
        if (route and route.country != "NG") or not rule or w.amount_cents <= rule[1]:
            return
        code = bank_code(w.bank_name)
        if not code:
            return
        who = call("GET", "/bank/resolve", params={"account_number": w.account_number, "bank_code": code})
        if len(base._words((who.get("data") or {}).get("account_name")) & base._words(w.account_name)) < 2:
            return
        naira = math.floor((w.amount_cents - rule[1]) / 100 * rate())
        made = call("POST", "/transferrecipient", json={
            "type": "nuban", "name": w.account_name, "account_number": w.account_number,
            "bank_code": code, "currency": "NGN"})
        recipient = (made.get("data") or {}).get("recipient_code")
        if not made.get("status") or not recipient:
            return
    except Exception as e:  # nothing has been sent yet
        print(f"[paystack] {w.id} left for manual payment: {e.__class__.__name__}")
        return
    t = PayoutTransfer(withdrawal_id=w.id, status="sending", amount_local=naira, flw_id=MARK)
    db.add(t)
    db.commit()  # recorded BEFORE sending, so it can never be sent twice
    try:
        r = call("POST", "/transfer", json={"source": "balance", "amount": naira * 100, "recipient": recipient,
                                            "reference": f"wd_{w.id}", "reason": "Zuno earnings"})
    except Exception:
        t.status = "unknown"  # it may have gone through
        db.commit()
        return
    if r.get("status"):
        t.status = "sent"
    else:
        print(f"[paystack] {w.id} refused: {r.get('message')}")
        db.delete(t)
    db.commit()


def settle(db, t: PayoutTransfer) -> None:
    """Asks Paystack how one transfer ended. A failed one returns the money to the creator."""
    from app.services import monetize

    found = call("GET", f"/transfer/verify/wd_{t.withdrawal_id}")
    state = str((found.get("data") or {}).get("status", "")).lower()
    if state not in ("success", "failed", "reversed"):
        return
    ok = state == "success"
    monetize.decide(db, base.SYSTEM, t.withdrawal_id, "paid" if ok else "reject",
                    f"Paystack wd_{t.withdrawal_id}" if ok else "Bank transfer failed. The money is back in your balance.")
    t.status = "done"
    db.commit()
