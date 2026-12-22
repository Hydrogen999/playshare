"""Disappearing snaps: send, open once, and gone."""

import asyncio

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, Response, UploadFile
from sqlalchemy.orm import Session

from app.database import get_db
from app.deps import get_current_user
from app.models.user import User
from app.services import snaps as svc
from app.services.media import MAX_VIDEO
from app.services.ratelimit import guard
from app.ws.dm import _push_dm, dm_hub

router = APIRouter(prefix="/api/v1/snaps", tags=["snaps"])


async def _run(fn, *a, **kw):
    try:
        return await asyncio.to_thread(fn, *a, **kw)
    except svc.SnapError as e:
        raise HTTPException(e.status_code, e.message)


@router.post("")
async def send_snap(request: Request, friend_id: str = Form(...), seconds: int = Form(5), file: UploadFile = File(...),
                    me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    guard(request, "snapsend", 60, 3600, me.id)
    data = await file.read(MAX_VIDEO + 1)
    out = await _run(svc.create, db, me, friend_id, data, file.filename or "", seconds)
    await dm_hub.send_to_users([friend_id, me.id], out["message"])
    if not dm_hub.is_online(friend_id):
        asyncio.create_task(asyncio.to_thread(_push_dm, me.id, friend_id, "📸 Sent you a snap", None))
    return out["snap"]


@router.get("/{snap_id}")
async def snap_status(snap_id: str, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return await _run(svc.get_for, db, me, snap_id)


@router.post("/{snap_id}/open")
async def open_snap(snap_id: str, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    out = await _run(svc.open_snap, db, me, snap_id)
    if out["first"]:
        await dm_hub.send_to_user(out["sender_id"], {"type": "snap:opened", "snap_id": snap_id, "snap": out["snap"]})
    return {"kind": out["kind"], "seconds": out["seconds"], "snap": out["snap"]}


@router.get("/{snap_id}/media")
async def snap_media(snap_id: str, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    data, mime = await _run(svc.media, db, me, snap_id)
    return Response(content=data, media_type=mime, headers={"Cache-Control": "no-store, private", "X-Content-Type-Options": "nosniff"})


@router.post("/{snap_id}/done")
async def snap_done(snap_id: str, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    v = await _run(svc.done, db, me, snap_id)
    await dm_hub.send_to_user(v["sender_id"], {"type": "snap:opened", "snap_id": snap_id, "snap": v})
    return v
