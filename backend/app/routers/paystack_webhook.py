"""Paystack tells us a transfer changed; we then ask Paystack ourselves."""
import hashlib
import hmac

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.database import get_db
from app.services import payouts, payouts_paystack

router = APIRouter(prefix="/api/v1/paystack", tags=["payouts"])


@router.post("/webhook")
async def webhook(request: Request, db: Session = Depends(get_db)):
    secret = payouts_paystack.key()
    body = await request.body()
    expected = hmac.new(secret.encode(), body, hashlib.sha512).hexdigest()
    if not secret or not hmac.compare_digest(expected, request.headers.get("x-paystack-signature", "")):
        raise HTTPException(401, "Invalid signature")
    await run_in_threadpool(payouts.sync, db)
    return {"ok": True}
