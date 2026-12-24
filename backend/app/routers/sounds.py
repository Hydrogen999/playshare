"""Sounds for Reels: upload / record, browse, save, report."""

import asyncio

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Request, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.database import get_db
from app.deps import get_current_user
from app.models.user import User
from app.services import sounds as svc
from app.services.media import MAX_AUDIO
from app.services.ratelimit import guard
from app.services.reels import ReelError

router = APIRouter(prefix="/api/v1", tags=["sounds"])


def _run(fn, *a, **kw):
    try:
        return fn(*a, **kw)
    except ReelError as e:
        raise HTTPException(e.status_code, e.message)


@router.get("/sounds")
def list_sounds(request: Request, tab: str = Query("featured"), q: str = Query("", max_length=60), limit: int = 40,
                me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    guard(request, "soundlist", 240, 600, me.id)
    return {"sounds": _run(svc.list_sounds, db, me, tab, q, limit)}


@router.post("/sounds")
async def create_sound(request: Request, title: str = Form(...), share: bool = Form(False), rights: bool = Form(False),
                       source: str = Form("upload"), file: UploadFile = File(...),
                       me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    guard(request, "soundnew", 30, 3600, me.id)
    data = await file.read(MAX_AUDIO + 1)
    # The file is parsed with ffprobe, so run it off the event loop.
    return await asyncio.to_thread(_run, svc.create, db, me, title, data, file.filename or "", share=share, rights=rights, source=source)


@router.post("/sounds/{sound_id}/share")
def share_sound(sound_id: str, data: dict, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    s = db.get(svc.Sound, sound_id)
    if not s or s.owner_id != me.id or s.status != "ok":
        raise HTTPException(404, "Sound not found.")
    share = data.get("share") is True
    if share and data.get("rights") is not True:
        raise HTTPException(400, "Confirm that you made this sound or have permission to share it.")
    s.visibility = "public" if share else "private"
    db.commit()
    return {"visibility": s.visibility}


@router.delete("/sounds/{sound_id}")
def delete_sound(sound_id: str, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return _run(svc.delete, db, me, sound_id)


@router.post("/sounds/{ref}/save")
def save_sound(ref: str, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return _run(svc.save, db, me, ref)


@router.delete("/sounds/{ref}/save")
def unsave_sound(ref: str, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return _run(svc.unsave, db, me, ref)


class ReportIn(BaseModel):
    reason: str = Field(default="other", max_length=20)
    details: str = Field(default="", max_length=500)


@router.post("/sounds/{sound_id}/report")
def report_sound(sound_id: str, data: ReportIn, request: Request, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    guard(request, "soundreport", 30, 3600, me.id)
    return _run(svc.report, db, me, sound_id, data.reason, data.details)


@router.get("/discover/sound/{ref}")
def reels_with_sound(ref: str, limit: int = 40, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return {"reels": _run(svc.reels_using, db, me, ref, limit)}


class ReviewIn(BaseModel):
    action: str


@router.post("/admin/sounds/{sound_id}/review")
def review_sound(sound_id: str, data: ReviewIn, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return _run(svc.review, db, me, sound_id, data.action)
