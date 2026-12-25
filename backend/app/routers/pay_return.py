"""Where Flutterwave sends people after paying. No login: the server asks Flutterwave what happened."""
import re

from fastapi import APIRouter, Depends
from fastapi.responses import HTMLResponse
from sqlalchemy.orm import Session

from app.database import get_db
from app.services import battlepass, flutterwave, premium

router = APIRouter()


async def confirm(db, ref):
    if ref.startswith("psm_flw_"):
        return await premium.verify_subscription(db, ref)
    if ref.startswith("psb_"):
        return await battlepass.verify_purchase(db, ref)
    return await flutterwave.verify_transaction(db, ref)


@router.get("/buy/flw-callback")
@router.get("/premium/callback")
@router.get("/battlepass/callback")
async def pay_return(tx_ref: str = "", reference: str = "", status: str = "", db: Session = Depends(get_db)):
    ref, ok = tx_ref or reference, False
    if re.fullmatch(r"[A-Za-z0-9_:-]{4,100}", ref) and status != "cancelled":
        try:
            ok = bool((await confirm(db, ref)).get("ok"))
        except Exception as e:
            print(f"[pay-return] {ref}: {e}")
    title, text = (("Payment successful", "Your purchase is in your account.") if ok else
                   ("Payment not confirmed", "Nothing was added yet. If money left your account, contact Help and Support."))
    button = "display:inline-block;margin:8px;padding:14px 26px;border-radius:30px;text-decoration:none"
    return HTMLResponse(f"""<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{title}</title><body style="font-family:sans-serif;text-align:center;padding:60px 20px;background:#020b0c;color:#fff">
<h2>{title}</h2><p>{text}</p>
<a href="zuno://join/paid/done" style="{button};background:#0f766e;color:#fff">Back to the app</a>
<a href="/home" style="{button};border:1px solid #888;color:#fff">Continue on website</a>""")
