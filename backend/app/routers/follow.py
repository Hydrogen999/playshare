from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.orm import Session

from app.database import get_db
from app.deps import get_current_user
from app.models.user import User
from app.services import follow as svc
from app.services.ratelimit import guard

router = APIRouter(prefix="/api/v1/follow", tags=["follow"])


def _run(fn, *a, **kw):
    try:
        return fn(*a, **kw)
    except svc.FollowError as e:
        raise HTTPException(e.status_code, e.message)


@router.get("/stats/{user_id}")
def stats(user_id: str, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return svc.stats(db, me.id, user_id)


@router.get("/{user_id}/followers")
def followers(user_id: str, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return svc.followers(db, me, user_id)


@router.get("/{user_id}/following")
def following(user_id: str, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return svc.following(db, me, user_id)


@router.post("/{user_id}")
def follow(user_id: str, request: Request, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    guard(request, "follow", 200, 3600, me.id)
    return _run(svc.follow, db, me, user_id)


@router.delete("/{user_id}")
def unfollow(user_id: str, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return _run(svc.unfollow, db, me, user_id)
