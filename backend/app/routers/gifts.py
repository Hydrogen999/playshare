"""The gift shop: see gifts, buy them with coins, see the ones you own."""

import asyncio

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.database import get_db
from app.deps import get_current_user
from app.models.user import User
from app.services import monetize as svc
from app.services.ledger import get_balance
from app.services.ratelimit import guard

router = APIRouter(prefix="/api/v1/gifts", tags=["gifts"])


class BuyIn(BaseModel):
    quantity: int = 1


async def _run(fn, *a, **kw):
    try:
        return await asyncio.to_thread(fn, *a, **kw)
    except svc.MoneyError as e:
        raise HTTPException(e.status_code, e.message)


@router.get("")
async def shop(me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    gifts = await _run(svc.catalog, db)
    return {"gifts": gifts, "balance": get_balance(db, me.id), "inventory": await _run(svc.inventory, db, me)}


@router.get("/mine")
async def mine(me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return await _run(svc.inventory, db, me)


@router.post("/{gift_id}/buy")
async def buy(gift_id: str, data: BuyIn, request: Request, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    guard(request, "giftbuy", 60, 600, me.id)
    return await _run(svc.buy, db, me, gift_id, data.quantity)
