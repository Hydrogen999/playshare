from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.database import get_db
from app.deps import get_current_user
from app.models.user import User
from app.services import life as svc
from app.services.media import MAX_ANY
from app.services.ratelimit import guard

router = APIRouter(prefix="/api/v1/life", tags=["lifestyle"])


def _run(fn, *a, **kw):
    try:
        return fn(*a, **kw)
    except svc.LifeError as e:
        raise HTTPException(e.status_code, e.message)


@router.get("/feed")
def feed(before: str | None = None, limit: int = 15, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return svc.feed(db, me, before, limit)


@router.get("/users/{user_id}")
def user_posts(user_id: str, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return svc.user_posts(db, me, user_id)


@router.post("/posts")
async def create_post(caption: str = Form(""), file: UploadFile = File(...),
                      me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    data = await file.read(MAX_ANY + 1)
    return _run(svc.create_post, db, me, caption, data, file.filename or "")


@router.delete("/posts/{post_id}")
def delete_post(post_id: str, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _run(svc.delete_post, db, me, post_id)
    return {"ok": True}


@router.post("/posts/{post_id}/view")
def view(post_id: str, request: Request, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    guard(request, "lifeview", 900, 3600, me.id)       # a person cannot inflate counts by scripting
    return _run(svc.register_view, db, me, post_id)


@router.post("/posts/{post_id}/like")
def like(post_id: str, request: Request, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    guard(request, "lifelike", 600, 3600, me.id)
    return _run(svc.toggle_like, db, me, post_id)


class CommentIn(BaseModel):
    text: str


@router.get("/posts/{post_id}/comments")
def comments(post_id: str, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return _run(svc.list_comments, db, me, post_id)


@router.post("/posts/{post_id}/comments")
def add_comment(post_id: str, data: CommentIn, request: Request, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    guard(request, "lifecomment", 60, 3600, me.id)
    return _run(svc.add_comment, db, me, post_id, data.text)


@router.delete("/comments/{comment_id}")
def delete_comment(comment_id: str, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return _run(svc.delete_comment, db, me, comment_id)


@router.get("/me/dashboard")
def dashboard(me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return svc.dashboard(db, me)


@router.get("/awards")
def awards():
    """The full award ladder (what views earn which award)."""
    return svc.ladder()
