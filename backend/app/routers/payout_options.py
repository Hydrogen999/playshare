"""Country and bank picker. Banks come from Flutterwave, so nobody types a bank name."""
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.database import get_db
from app.deps import get_current_user
from app.models.payout_route import PayoutRoute
from app.models.user import User
from app.services import monetize, payouts

router = APIRouter(prefix="/api/v1/payout-options", tags=["payouts"])
NAMES = {"NG": "Nigeria", "GH": "Ghana", "KE": "Kenya", "US": "United States", "CA": "Canada", "GB": "United Kingdom"}


def _fw(method, path, **kw):
    try:
        data = payouts._call(method, path, **kw)
    except Exception:
        raise HTTPException(502, "Could not reach the bank service. Try again.")
    if data.get("status") != "success":
        raise HTTPException(400, data.get("message") or "The bank service refused that.")
    return data["data"]


def _rule(db, country):
    rule = payouts.country_rules(db).get(country)
    if not rule or country not in payouts.CURRENCY:
        raise HTTPException(400, "Withdrawals are not available in that country yet.")
    return rule


@router.get("")
def options(me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    on = payouts.country_rules(db)
    out = []
    for code, name in NAMES.items():
        rule = on.get(code) if code in payouts.CURRENCY else None
        out.append({"code": code, "name": name, "available": rule is not None,
                    "min_cents": rule[0] if rule else 0, "fee_cents": rule[1] if rule else 0})
    return out


@router.get("/banks/{country}")
def banks(country: str, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _rule(db, country)
    return sorted(({"id": b["id"], "code": b["code"], "name": b["name"]} for b in _fw("GET", f"/banks/{country}")),
                  key=lambda b: b["name"])


@router.get("/branches/{bank_id}")
def branches(bank_id: int, me: User = Depends(get_current_user)):
    return [{"code": b["branch_code"], "name": b["branch_name"]} for b in _fw("GET", f"/banks/{bank_id}/branches")]


@router.post("/check")
def check_name(data: dict, me: User = Depends(get_current_user)):
    """Nigeria: ask the bank who owns the account."""
    who = _fw("POST", "/accounts/resolve", json={"account_number": str(data.get("account_number")),
                                                 "account_bank": str(data.get("bank_code"))})
    return {"account_name": who.get("account_name", "")}


@router.post("/account")
def save(data: dict, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    country = str(data.get("country"))
    _rule(db, country)
    code, branch = str(data.get("bank_code")), str(data.get("branch_code") or "")
    bank = next((b for b in _fw("GET", f"/banks/{country}") if str(b["code"]) == code), None)
    if not bank or (country == "GH" and not branch):
        raise HTTPException(400, "Choose your bank (and branch) from the list.")
    number = str(data.get("account_number", "")).strip()
    name = check_name({"account_number": number, "bank_code": code}, me)["account_name"] if country == "NG" else str(data.get("account_name", ""))
    try:
        view = monetize.set_account(db, me, bank["name"], name, number)
    except monetize.MoneyError as e:
        raise HTTPException(e.status_code, e.message)
    saved = db.get(monetize.PayoutAccount, me.id)
    db.merge(PayoutRoute(user_id=me.id, country=country, bank_code=code, branch_code=branch, account_number=saved.account_number))
    db.commit()
    return view
