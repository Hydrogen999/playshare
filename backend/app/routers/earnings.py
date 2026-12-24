"""A creator's earnings, bank account and withdrawals."""

import asyncio

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.database import get_db
from app.deps import get_current_user
from app.models.user import User
from app.services import monetize as svc
from app.services import ops as ops_service
from app.services.ratelimit import guard

router = APIRouter(prefix="/api/v1/earnings", tags=["earnings"])


class AccountIn(BaseModel):
    bank_name: str
    account_name: str
    account_number: str


class WithdrawIn(BaseModel):
    amount_cents: int


async def _run(fn, *a, **kw):
    try:
        return await asyncio.to_thread(fn, *a, **kw)
    except svc.MoneyError as e:
        raise HTTPException(e.status_code, e.message)


@router.get("")
async def my_earnings(me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    out = await _run(svc.summary, db, me)
    out["cashout_on"] = bool(ops_service.get("features").get("cashout"))
    return out


@router.post("/account")
async def save_account(data: AccountIn, request: Request, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    guard(request, "payacct", 10, 3600, me.id)
    return await _run(svc.set_account, db, me, data.bank_name, data.account_name, data.account_number)


@router.post("/withdraw", dependencies=[Depends(ops_service.feature_on("cashout"))])
async def withdraw(data: WithdrawIn, request: Request, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    guard(request, "withdraw", 10, 3600, me.id)
    out = await _run(svc.withdraw, db, me, data.amount_cents)
    from app.services import payouts
    await _run(payouts.auto, db, me.id)
    return out
