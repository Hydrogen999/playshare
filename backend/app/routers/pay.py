import json

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.database import get_db
from app.deps import get_current_user
from app.models.user import User
from app.services import checkout as co
from app.services import gateway
from app.services import premium as prem
from app.services.ratelimit import guard

router = APIRouter(prefix="/api/v1/pay", tags=["payments"])


def _run(fn, *a, **kw):
    try:
        return fn(*a, **kw)
    except co.CheckoutError as e:
        raise HTTPException(e.status_code, e.message)


@router.get("/methods")
def methods(me: User = Depends(get_current_user)):
    """Which ways to pay are switched on right now (all prices are in US dollars)."""
    return {"currency": "USD", "methods": gateway.methods()}


class PremiumIn(BaseModel):
    plan: str
    method: str


@router.post("/premium")
def buy_premium(data: PremiumIn, request: Request, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    guard(request, "paypremium", 30, 3600, me.id)
    return _run(co.create, db, me, "premium", data.plan, data.method)


@router.get("/checkouts/{checkout_id}")
def checkout_status(checkout_id: str, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return _run(co.status, db, me, checkout_id, True)


@router.post("/nowpayments/ipn")
async def nowpayments_ipn(request: Request, db: Session = Depends(get_db)):
    raw = await request.body()
    try:
        body = json.loads(raw.decode())
    except Exception:
        raise HTTPException(400, "Bad request")
    sig = request.headers.get("x-nowpayments-sig")
    from starlette.concurrency import run_in_threadpool
    result = await run_in_threadpool(_run, co.on_nowpayments_ipn, db, sig, body)
    return {"result": result}
