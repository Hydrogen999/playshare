"""Trip safety: share a trip with friends, get told when you arrive, SOS if something is wrong."""

import asyncio

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.database import get_db
from app.deps import get_current_user
from app.models.user import User
from app.services import trips as svc
from app.services.ratelimit import guard
from app.ws.dm import _push_dm, dm_hub

router = APIRouter(prefix="/api/v1/trips", tags=["trips"])


class StartIn(BaseModel):
    friend_ids: list[str]
    dest_name: str | None = None
    dest_lat: float
    dest_lng: float
    eta_minutes: int = 30
    lat: float
    lng: float
    accuracy: float | None = None
    heading: float | None = None
    speed: float | None = None


class PingIn(BaseModel):
    lat: float
    lng: float
    accuracy: float | None = None
    heading: float | None = None
    speed: float | None = None


class ExtendIn(BaseModel):
    minutes: int = 15


async def _run(fn, *a, **kw):
    try:
        return await asyncio.to_thread(fn, *a, **kw)
    except svc.TripError as e:
        raise HTTPException(e.status_code, e.message)


async def _deliver(owner: User, messages):
    """Chat cards for the friends (and a push when they are offline)."""
    for uid, payload in messages:
        await dm_hub.send_to_users([uid, owner.id], payload)
        if not dm_hub.is_online(uid):
            asyncio.create_task(asyncio.to_thread(_push_dm, owner.id, uid, payload.get("content") or "Trip update", None))


async def _tell(user_ids, trip):
    for uid in user_ids:
        await dm_hub.send_to_user(uid, {"type": "trip:update", "trip_id": trip["id"], "trip": {k: v for k, v in trip.items() if k != "watchers"}})


@router.post("")
async def start_trip(data: StartIn, request: Request, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    guard(request, "tripstart", 20, 3600, me.id)
    out = await _run(svc.start, db, me, data.friend_ids, data.dest_name, data.dest_lat, data.dest_lng, data.eta_minutes,
                     data.lat, data.lng, data.accuracy, data.heading, data.speed)
    await _deliver(me, out["messages"])
    return out["trip"]


@router.get("/active")
async def my_active_trip(me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return {"trip": await _run(svc.active_for, db, me)}


@router.post("/{trip_id}/ping")
async def trip_ping(trip_id: str, data: PingIn, request: Request, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    guard(request, "tripping", 90, 60, me.id)
    out = await _run(svc.ping, db, me, trip_id, data.lat, data.lng, data.accuracy, data.heading, data.speed)
    for uid, v in out["updates"]:
        await dm_hub.send_to_user(uid, {"type": "live:update", "share_id": v["id"], "owner_id": v["owner_id"], "share": v})
    for uid, v in out["ended"]:
        await dm_hub.send_to_users([uid, me.id], {"type": "live:ended", "share_id": v["id"], "owner_id": v["owner_id"], "share": v})
    if out["messages"]:
        await _deliver(me, out["messages"])
        await _tell([uid for uid, _ in out["messages"]], out["trip"])
    return {"state": out["trip"]["state"], "arrived": out["arrived"]}


@router.post("/{trip_id}/sos")
async def trip_sos(trip_id: str, request: Request, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    guard(request, "tripsos", 10, 3600, me.id)
    out = await _run(svc.sos, db, me, trip_id)
    await _deliver(me, out["messages"])
    await _tell(out["watchers"], out["trip"])
    return out["trip"]


@router.post("/{trip_id}/safe")
async def trip_safe(trip_id: str, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    out = await _run(svc.safe, db, me, trip_id)
    await _deliver(me, out["messages"])
    await _tell([uid for uid, _ in out["messages"]], out["trip"])
    return out["trip"]


@router.post("/{trip_id}/extend")
async def trip_extend(trip_id: str, data: ExtendIn, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    out = await _run(svc.extend, db, me, trip_id, data.minutes)
    await _tell(out["watchers"], out["trip"])
    return out["trip"]


@router.post("/{trip_id}/end")
async def trip_end(trip_id: str, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    out = await _run(svc.end, db, me, trip_id)
    for uid, v in out["ended"]:
        await dm_hub.send_to_users([uid, me.id], {"type": "live:ended", "share_id": v["id"], "owner_id": v["owner_id"], "share": v})
    await _tell(out["watchers"], out["trip"])
    return out["trip"]


@router.get("/{trip_id}")
async def get_trip(trip_id: str, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return await _run(svc.get_for, db, me, trip_id)
