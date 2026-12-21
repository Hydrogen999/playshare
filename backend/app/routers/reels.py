import asyncio
import html

from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.database import get_db
from app.deps import get_current_user
from app.models.reels import Reel
from app.models.user import User
from app.services import reels as svc
from app.services.media import MAX_ANY, MAX_IMAGE
from app.services.ratelimit import guard

router = APIRouter(prefix="/api/v1/reels", tags=["reels"])
public = APIRouter(tags=["reels"])


def _run(fn, *a, **kw):
    try:
        return fn(*a, **kw)
    except svc.ReelError as e:
        raise HTTPException(e.status_code, e.message)


@router.get("/feed")
def feed(tab: str = "foryou", offset: int = 0, limit: int = 10, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return svc.feed(db, me, "following" if tab == "following" else "foryou", offset, limit)


@router.get("/item/{reel_id}")
def get_one(reel_id: str, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """One Reel by id (used by Reel cards in chat). 404 when it was deleted."""
    r = _run(svc.get_reel, db, me, reel_id)
    return svc._present(db, [r], me.id)[0]


@router.get("/users/{user_id}")
def user_reels(user_id: str, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return svc.user_reels(db, me, user_id)


@router.post("")
async def create(background: BackgroundTasks,
                 caption: str = Form(""), allow_download: bool = Form(True),
                 category: str = Form(""), hashtags: str = Form(""), tagged_user_ids: str = Form(""),
                 visibility: str = Form("public"), duration_ms: int = Form(0), sound_ref: str = Form(""),
                 file: UploadFile = File(...), cover: UploadFile | None = File(None),
                 me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    data = await file.read(MAX_ANY + 1)
    cover_data = await cover.read(MAX_IMAGE + 1) if cover is not None else None
    # The file is parsed with ffprobe, so run it off the event loop.
    out = await asyncio.to_thread(
        _run, svc.create_reel, db, me, caption, data, file.filename or "", allow_download,
        category=category, hashtags=hashtags, tagged_ids=tagged_user_ids, visibility=visibility,
        cover=cover_data or None, cover_name=(cover.filename or "") if cover is not None else "",
        duration_ms=duration_ms or None, sound_ref=sound_ref)
    notify = out.pop("_notify", [])
    if notify:
        from app.services.reel_meta import push_tagged
        background.add_task(push_tagged, me.username, out["id"], notify)
    return out


@router.delete("/{reel_id}")
def delete(reel_id: str, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _run(svc.delete_reel, db, me, reel_id)
    return {"ok": True}


@router.post("/{reel_id}/view")
def view(reel_id: str, request: Request, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    guard(request, "reelview", 1500, 3600, me.id)
    return _run(svc.register_view, db, me, reel_id)


@router.post("/{reel_id}/like")
def like(reel_id: str, request: Request, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    guard(request, "reellike", 800, 3600, me.id)
    return _run(svc.toggle_like, db, me, reel_id)


@router.post("/{reel_id}/share")
def share(reel_id: str, request: Request, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    guard(request, "reelshare", 200, 3600, me.id)
    return _run(svc.add_share, db, me, reel_id)


class CommentIn(BaseModel):
    text: str


@router.get("/{reel_id}/comments")
def comments(reel_id: str, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return _run(svc.list_comments, db, me, reel_id)


@router.post("/{reel_id}/comments")
def add_comment(reel_id: str, data: CommentIn, request: Request, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    guard(request, "reelcomment", 60, 3600, me.id)
    return _run(svc.add_comment, db, me, reel_id, data.text)


@router.delete("/comments/{comment_id}")
def delete_comment(comment_id: str, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return _run(svc.delete_comment, db, me, comment_id)


@public.get("/r/{reel_id}", response_class=HTMLResponse)
def public_page(reel_id: str, db: Session = Depends(get_db)):
    """Link people can open in a browser when you share a reel."""
    r = db.get(Reel, reel_id)
    if not r:
        raise HTTPException(404, "Reel not found")
    from app.services.reel_meta import visibility_of
    if visibility_of(db, r.id) != "public":          # followers-only / only-me reels have no public page
        raise HTTPException(404, "Reel not found")
    u = db.get(User, r.user_id)
    name = html.escape(u.username if u else "someone")
    cap = html.escape(r.caption[:200])
    src = html.escape(r.media_url)
    return HTMLResponse(
        "<!doctype html><html><head><meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1'>"
        f"<title>{name} on Zuno</title><meta property='og:title' content='{name} on Zuno'>"
        f"<meta property='og:description' content='{cap}'><meta property='og:video' content='{src}'></head>"
        "<body style='margin:0;background:#000;color:#fff;font-family:system-ui;display:flex;min-height:100vh;"
        "align-items:center;justify-content:center;flex-direction:column'>"
        f"<video src='{src}' controls playsinline autoplay muted loop style='max-width:100%;max-height:80vh'></video>"
        f"<p style='padding:12px;text-align:center'><b>@{name}</b><br>{cap}</p></body></html>",
        headers={"X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer"},
    )
