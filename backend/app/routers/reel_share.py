"""Send Reels to friends inside the app, and the Reels streak."""

import asyncio

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.database import get_db
from app.deps import get_current_user
from app.models.user import User
from app.services import reel_streaks as svc
from app.services.ratelimit import guard
from app.services.reels import ReelError
from app.ws.dm import _push_dm, dm_hub

router = APIRouter(prefix="/api/v1", tags=["reel-share"])


class ShareToIn(BaseModel):
    recipient_ids: list[str] = Field(min_length=1, max_length=20)


async def _deliver(me_id: str, result: dict) -> None:
    """Live delivery: chat messages and streak updates to every phone that is online; push to the rest."""
    for rid, payload in result.pop("messages", []):
        await dm_hub.send_to_users([rid, me_id], payload)
        if not dm_hub.is_online(rid):
            asyncio.create_task(asyncio.to_thread(_push_dm, me_id, rid, payload["content"], payload["media_url"]))
    for ev in result.pop("events", []):
        await dm_hub.send_to_user(ev["user_id"], ev["message"])


@router.post("/reels/{reel_id}/share-to")
async def share_to(reel_id: str, data: ShareToIn, request: Request,
                   me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    guard(request, "reelshareto", 60, 3600, me.id)
    try:
        result = await asyncio.to_thread(svc.share_reel, db, me, reel_id, data.recipient_ids)
    except ReelError as e:
        raise HTTPException(e.status_code, e.message)
    await _deliver(me.id, result)
    return result


@router.get("/streaks")
def my_streaks(me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return {"streaks": svc.list_streaks(db, me.id), "restore_cost": svc.rules.restore_cost()}


@router.get("/streaks/{friend_id}")
def one_streak(friend_id: str, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    row = svc.streaks_map(db, me.id, [friend_id]).get(friend_id)
    return row or svc.view_for(None, me.id, friend_id)


@router.post("/streaks/{friend_id}/restore")
async def restore_streak(friend_id: str, request: Request, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    guard(request, "streakrestore", 20, 3600, me.id)
    try:
        result = await asyncio.to_thread(svc.restore, db, me, friend_id)
    except ReelError as e:
        raise HTTPException(e.status_code, e.message)
    await _deliver(me.id, result)
    return result
