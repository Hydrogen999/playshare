"""Reel categories, hashtags, tagging, tag privacy and licensed music."""

import asyncio

from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, HTTPException, Query, Request, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.database import get_db
from app.deps import get_current_user
from app.models.user import User
from app.services import reel_meta as svc
from app.services import reel_meta_rules as rules
from app.services.media import MAX_AUDIO
from app.services.ratelimit import guard
from app.services.reels import ReelError

router = APIRouter(prefix="/api/v1", tags=["reel-discovery"])


def _run(fn, *a, **kw):
    try:
        return fn(*a, **kw)
    except ReelError as e:
        raise HTTPException(e.status_code, e.message)


# ---------------------------------------------------------------- lists
@router.get("/reels/categories")
def categories(me: User = Depends(get_current_user)):
    return {"categories": [{"id": k, "label": v} for k, v in rules.CATEGORIES.items()],
            "visibilities": list(rules.VISIBILITIES),
            "limits": {"hashtags": rules.MAX_HASHTAGS, "tagged": rules.MAX_TAGGED_PER_REEL}}


@router.get("/reels/trending-hashtags")
def trending(limit: int = 20, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return {"hashtags": svc.trending_hashtags(db, limit)}


@router.get("/reels/search")
def search(request: Request, q: str = Query(min_length=1, max_length=80), limit: int = 40,
           me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    guard(request, "reelsearch", 120, 600, me.id)
    return {"reels": svc.search(db, me, q, limit)}


@router.get("/discover/hashtag/{tag}")
def hashtag(tag: str, limit: int = 40, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return {"tag": tag.lstrip("#").casefold(), "reels": _run(svc.by_hashtag, db, me, tag, limit)}


@router.get("/discover/category/{category}")
def category(category: str, limit: int = 40, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return {"category": category, "reels": _run(svc.by_category, db, me, category, limit)}


@router.get("/discover/tagged/{user_id}")
def tagged(user_id: str, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return {"reels": svc.tagged_reels(db, me, user_id)}


# ---------------------------------------------------------------- tagging
@router.get("/reels/suggest-users")
def suggest(request: Request, q: str = Query("", max_length=32), limit: int = 15,
            me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    guard(request, "tagsuggest", 240, 600, me.id)
    return {"users": svc.suggest_users(db, me, q, limit)}


class TagsIn(BaseModel):
    user_ids: list[str] = Field(min_length=1, max_length=rules.MAX_TAGGED_PER_REEL)


@router.post("/reels/{reel_id}/tags")
async def add_tags(reel_id: str, data: TagsIn, request: Request, background: BackgroundTasks, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    guard(request, "tagadd", 60, 3600, me.id)
    out = await asyncio.to_thread(_run, svc.add_tags, db, me, reel_id, data.user_ids)
    if out["tagged"]:
        background.add_task(svc.push_tagged, me.username, reel_id, [t["id"] for t in out["tagged"]])
    return out


@router.delete("/reels/{reel_id}/tags/{user_id}")
def remove_tag(reel_id: str, user_id: str, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return _run(svc.remove_tag, db, me, reel_id, user_id)


class TagReportIn(BaseModel):
    reason: str = Field(default="other", max_length=20)
    details: str = Field(default="", max_length=500)


@router.post("/reels/tags/{tag_id}/report")
def report_tag(tag_id: str, data: TagReportIn, request: Request, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    guard(request, "tagreport", 30, 3600, me.id)
    return _run(svc.report_tag, db, me, tag_id, data.reason, data.details)


class TagSettingIn(BaseModel):
    who_can_tag: str


@router.get("/reels/tag-settings")
def get_tag_settings(me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return {"who_can_tag": svc.get_tag_setting(db, me.id), "choices": list(rules.TAG_PRIVACY)}


@router.post("/reels/tag-settings")
def set_tag_settings(data: TagSettingIn, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return {"who_can_tag": _run(svc.set_tag_setting, db, me, data.who_can_tag)}


# ---------------------------------------------------------------- licensed music
@router.get("/reels/music")
def music(me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return {"tracks": svc.list_music(db)}


@router.post("/admin/reel-music")
async def add_music(title: str = Form(...), artist: str = Form(""), license: str = Form(...), duration_ms: int = Form(0),
                    file: UploadFile = File(...), me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    data = await file.read(MAX_AUDIO + 1)
    return await asyncio.to_thread(_run, svc.add_music, db, me, title, artist, license, data, file.filename or "", duration_ms or None)


@router.delete("/admin/reel-music/{track_id}")
def remove_music(track_id: str, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return _run(svc.remove_music, db, me, track_id)
