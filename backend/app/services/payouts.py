"""Automatic Naira payouts. Anything doubtful stays in the admin's manual queue."""
import math
import re
from types import SimpleNamespace

import httpx

from app.config import settings
from app.models.monetize import Withdrawal
from app.models.payout_transfer import PayoutTransfer
from app.services import ops

SYSTEM = SimpleNamespace(id="auto")


def _call(method, path, **kw):
    r = httpx.request(method, settings.FLW_BASE_URL + path, timeout=30,
                      headers={"Authorization": f"Bearer {settings.FLW_SECRET_KEY}"}, **kw)
    if r.status_code >= 500:
        raise RuntimeError("Flutterwave is unavailable")
    return r.json()


def _words(text):
    return set(re.findall(r"[a-z0-9]{2,}", (text or "").lower())) - {"bank", "plc", "limited", "ltd"}


def _bank_code(name):
    """Only an unambiguous match. Dollar (domiciliary) accounts are paid by hand."""
    want = _words(name)
    if not want or want & {"usd", "dom", "dollar", "domiciliary"}:
        return None
    found = [b["code"] for b in _call("GET", "/banks/NG").get("data") or [] if _words(b["name"]) == want]
    return found[0] if len(found) == 1 else None


def auto(db, user_id):
    w = db.query(Withdrawal).filter(Withdrawal.user_id == user_id, Withdrawal.status == "pending").first()
    if not w or not settings.FLW_SECRET_KEY or w.amount_cents > ops.get("restrictions", db)["auto_payout_max_cents"]:
        return
    if db.get(PayoutTransfer, w.id):
        return
    try:
        code = _bank_code(w.bank_name)
        if not code:
            return
        who = _call("POST", "/accounts/resolve", json={"account_number": w.account_number, "account_bank": code})
        if len(_words((who.get("data") or {}).get("account_name")) & _words(w.account_name)) < 2:
            return
        q = _call("GET", "/transfers/rates", params={"amount": 100000, "destination_currency": "NGN", "source_currency": "USD"})
        usd_for_100k = float(q["data"]["source"]["amount"])
        naira = math.floor(w.amount_cents / 100 * 100000 / usd_for_100k)
    except Exception as e:                  # nothing has been sent yet
        print(f"[payouts] {w.id} left for manual payment: {e}")
        return
    t = PayoutTransfer(withdrawal_id=w.id, status="sending", amount_local=naira)
    db.add(t)
    db.commit()                             # recorded BEFORE sending, so it can never be sent twice
    try:
        r = _call("POST", "/transfers", json={"account_bank": code, "account_number": w.account_number, "amount": naira,
                                              "currency": "NGN", "debit_currency": "USD", "reference": f"wd_{w.id}",
                                              "narration": "Zuno earnings"})
    except Exception:
        t.status = "unknown"                # it may have gone through: an admin must check
        db.commit()
        return
    if r.get("status") == "success" and (r.get("data") or {}).get("id"):
        t.status, t.flw_id = "sent", str(r["data"]["id"])
    else:
        print(f"[payouts] {w.id} refused: {r.get('message')}")
        db.delete(t)
    db.commit()


def sync(db):
    """Ask Flutterwave how the sent transfers ended. A failed one returns the money to the creator."""
    from app.services import monetize
    for t in db.query(PayoutTransfer).filter(PayoutTransfer.status == "sent").limit(50).all():
        try:
            state = str((_call("GET", f"/transfers/{t.flw_id}").get("data") or {}).get("status", "")).upper()
            if state in ("SUCCESSFUL", "FAILED"):
                monetize.decide(db, SYSTEM, t.withdrawal_id, "paid" if state == "SUCCESSFUL" else "reject",
                                f"Flutterwave {t.flw_id}" if state == "SUCCESSFUL" else "Bank transfer failed. The money is back in your balance.")
                t.status = "done"
                db.commit()
        except Exception as e:
            db.rollback()
            print(f"[payouts] sync {t.withdrawal_id}: {e}")
