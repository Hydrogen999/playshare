"""Live location sharing between friends: start, update, stop, and look."""

import asyncio

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.database import get_db
from app.deps import get_current_user
from app.models.user import User
from app.services import live_location as svc
from app.services.ratelimit import guard
from app.ws.dm import _push_dm, dm_hub

router = APIRouter(prefix="/api/v1/live", tags=["live-location"])


class StartIn(BaseModel):
    friend_id: str
    minutes: int = 60
    lat: float
    lng: float
    accuracy: float | None = None
    heading: float | None = None
    speed: float | None = None
    dest_name: str | None = None
    dest_lat: float | None = None
    dest_lng: float | None = None


class PingIn(BaseModel):
    lat: float
    lng: float
    accuracy: float | None = None
    heading: float | None = None
    speed: float | None = None


class DestIn(BaseModel):
    name: str | None = None
    lat: float | None = None          # leave out lat and lng to clear the destination
    lng: float | None = None


async def _run(fn, *a, **kw):
    try:
        return await asyncio.to_thread(fn, *a, **kw)
    except svc.LiveError as e:
        raise HTTPException(e.status_code, e.message)


def _event(kind: str, v: dict) -> dict:
    return {"type": kind, "share_id": v["id"], "owner_id": v["owner_id"], "share": v}


@router.post("/shares")
async def start_share(data: StartIn, request: Request, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    guard(request, "livestart", 30, 3600, me.id)
    out = await _run(svc.start, db, me, data.friend_id, data.minutes, data.lat, data.lng, data.accuracy, data.heading,
                     data.speed, data.dest_name, data.dest_lat, data.dest_lng)
    msg = out["message"]
    await dm_hub.send_to_users([data.friend_id, me.id], msg)          # the chat card appears on both phones
    if not dm_hub.is_online(data.friend_id):
        asyncio.create_task(asyncio.to_thread(_push_dm, me.id, data.friend_id, "📍 Is sharing live location with you", None))
    return out["share"]


@router.post("/shares/{share_id}/ping")
async def send_ping(share_id: str, data: PingIn, request: Request, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    guard(request, "liveping", 90, 60, me.id)
    v = await _run(svc.ping, db, me, share_id, data.lat, data.lng, data.accuracy, data.heading, data.speed)
    await dm_hub.send_to_user(v["recipient_id"], _event("live:update", v))
    return {"ok": True, "expires_at": v["expires_at"]}


@router.post("/shares/{share_id}/stop")
async def stop_share(share_id: str, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    v = await _run(svc.stop, db, me, share_id)
    await dm_hub.send_to_users([v["recipient_id"], me.id], _event("live:ended", v))
    return v


@router.patch("/shares/{share_id}/destination")
async def put_destination(share_id: str, data: DestIn, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    v = await _run(svc.set_destination, db, me, share_id, data.name, data.lat, data.lng)
    await dm_hub.send_to_user(v["recipient_id"], _event("live:update", v))
    return v


@router.get("/shares/mine")
async def my_shares(me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return await _run(svc.mine, db, me)


@router.get("/shares/{share_id}")
async def get_share(share_id: str, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return await _run(svc.get_for, db, me, share_id)


@router.get("/with/{friend_id}")
async def with_friend(friend_id: str, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return await _run(svc.between, db, me, friend_id)
