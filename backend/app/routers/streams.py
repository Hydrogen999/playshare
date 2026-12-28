"""Live streams: go live, watch, chat, send gifts."""

import asyncio

from app.routers.engagement import supporter_level
from app.services.ratelimit import hit
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.database import get_db
from app.deps import get_current_user
from app.models.user import User
from app.services import monetize
from app.services import streams as svc
from app.services.ratelimit import guard
from app.ws.dm import dm_hub

router = APIRouter(prefix="/api/v1/streams", tags=["live"])


class StartIn(BaseModel):
    title: str = ""


class ChatIn(BaseModel):
    text: str


class GiftIn(BaseModel):
    receiver_id: str | None = None
    gift_id: str
    quantity: int = 1


async def _run(fn, *a, **kw):
    try:
        return await asyncio.to_thread(fn, *a, **kw)
    except (svc.StreamError, monetize.MoneyError) as e:
        raise HTTPException(e.status_code, e.message)


async def _room(stream_id: str, host_id: str, payload: dict):
    """Send an event to the host and everybody watching."""
    await dm_hub.send_to_users(list({host_id, *svc.members(stream_id)}), {**payload, "stream_id": stream_id})


@router.get("/eligibility")
async def can_go_live(me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return await _run(svc.eligibility, db, me)


@router.get("")
async def live_now(me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return await _run(svc.live_now, db, me)


@router.post("")
async def go_live(data: StartIn, request: Request, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    guard(request, "golive", 20, 3600, me.id)
    return await _run(svc.start, db, me, data.title)


@router.post("/{stream_id}/join")
async def join(stream_id: str, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    out = await _run(svc.join, db, me, stream_id)
    level = supporter_level(db, me.id)
    # Announce supporters, but not again every time they reconnect.
    if level and me.id != out["stream"]["host_id"] and hit(f"enter:{stream_id}:{me.id}", 1, 600):
        await _room(stream_id, out["stream"]["host_id"],
                    {"type": "stream:enter", "username": me.username, "level": level})
    await _room(stream_id, out["stream"]["host_id"], {"type": "stream:viewers", "viewers": out["stream"]["viewers"]})
    return out


@router.post("/{stream_id}/ping")
async def heartbeat(stream_id: str, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return await _run(svc.ping, db, me, stream_id)


@router.post("/{stream_id}/leave")
async def leave(stream_id: str, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    await _run(svc.leave, db, me, stream_id)
    s = db.get(svc.LiveStream, stream_id)
    if s is not None and s.ended_at is None:
        await _room(stream_id, s.host_id, {"type": "stream:viewers", "viewers": svc.viewer_count(stream_id)})
    return {"ok": True}


@router.post("/{stream_id}/end")
async def end(stream_id: str, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    people = svc.members(stream_id)
    out = await _run(svc.end, db, me, stream_id)
    await dm_hub.send_to_users(people, {"type": "stream:ended", "stream_id": stream_id})
    return out


@router.post("/{stream_id}/chat")
async def chat(stream_id: str, data: ChatIn, request: Request, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    guard(request, "livechat", 40, 60, me.id)
    text = (data.text or "").strip()[:200]
    if not text:
        raise HTTPException(422, "Write something first.")
    s = await _run(svc.get_active, db, stream_id)
    if s.host_id != me.id and me.id not in svc.members(stream_id):
        raise HTTPException(403, "Join the live to chat.")
    await _room(stream_id, s.host_id, {"type": "stream:chat", "user_id": me.id, "username": me.username, "text": text, "level": supporter_level(db, me.id)})
    return {"ok": True}


@router.post("/{stream_id}/gift")
async def gift(stream_id: str, data: GiftIn, request: Request, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    guard(request, "livegift", 120, 60, me.id)
    s = await _run(svc.get_active, db, stream_id)
    out = await _run(monetize.send, db, me, s, data.gift_id, data.quantity, receiver_id=data.receiver_id)
    await _room(stream_id, s.host_id, {"type": "stream:gift", **out, "level": supporter_level(db, me.id)})
    return {"ok": True, "inventory": await _run(monetize.inventory, db, me)}


@router.get("/{stream_id}/stage")
async def stage_state(stream_id: str, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    from app.services import stage
    return stage.state(db, me, await _run(svc.get_active, db, stream_id))


@router.post("/{stream_id}/stage")
def stage_action(stream_id: str, data: dict, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    from app.services import stage
    try:
        s = svc.get_active(db, stream_id)
        stage.act(db, me, s, data.get("action"), data.get("user_id"), int(data.get("minutes") or 5), bool(data.get("teams")))
    except Exception as e:
        raise HTTPException(400, str(e) if isinstance(e, ValueError) else "Could not update the stage. Try again.")
    return stage.state(db, me, s)
