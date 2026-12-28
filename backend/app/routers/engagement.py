from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.database import get_db
from app.deps import get_current_user
from app.models.engagement import ReelWatch, SupporterLevel
from app.models.monetize import GiftSend
from app.models.reels import Reel
from app.models.user import User
from app.services import daily_challenge
from app.services import reels as svc
from app.services.ratelimit import hit
from app.services.safety import blocked_ids

router = APIRouter(prefix="/api/v1", tags=["engagement"])

class WatchIn(BaseModel):
    seconds: float = Field(ge=0, le=3600)
    duration: float = Field(gt=0, le=3600)


@router.post("/reels/{reel_id}/watch")
def watched(reel_id: str, data: WatchIn, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    if not hit(f"watch:{me.id}", 600, 600) or not db.get(Reel, reel_id):
        return {"ok": False}
    ratio = min(data.seconds / data.duration, 5.0)
    row = db.get(ReelWatch, (reel_id, me.id))
    if row is None:
        db.add(ReelWatch(reel_id=reel_id, user_id=me.id, ratio=ratio))
    elif ratio > row.ratio:
        row.ratio = ratio
    db.commit()
    return {"ok": True}


@router.get("/challenge/today")
def today(me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """A new theme each day (UTC). Entries are today's reels with the tag in the caption."""
    now = datetime.now(timezone.utc)
    title, tag, start, _ = daily_challenge.current(db, now)
    q = db.query(Reel).filter(Reel.created_at >= start, Reel.caption.ilike(f"%#{tag}%"))
    hidden = blocked_ids(db, me.id)
    if hidden:
        q = q.filter(~Reel.user_id.in_(list(hidden)))
    rows = svc._meta_mod().filter_viewable(db, me, q.order_by(Reel.likes.desc()).limit(60).all())
    return {"title": title, "tag": tag, "reels": svc._present(db, rows, me.id)}


# Total a person has ever spent on gifts, in cents, needed for each level.
LEVELS = [(50000, "Diamond"), (10000, "Gold"), (2500, "Silver"), (500, "Bronze")]


def levels(db):
    """[(cents, name)], highest first."""
    saved = {r.name: int(r.cents) for r in db.query(SupporterLevel)}
    return [(saved.get(name, need), name) for need, name in LEVELS]


def _level(cents: int, table):
    return next((name for need, name in table if cents >= need), None)


@router.get("/supporters/{user_id}")
def supporters(user_id: str, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """This week's top gifters for a creator. Names and ranks only: amounts stay private."""
    monday = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    monday -= timedelta(days=monday.weekday())
    hidden = blocked_ids(db, me.id)
    total = func.sum(GiftSend.value_cents)
    rows = (db.query(GiftSend.sender_id, total).filter(GiftSend.receiver_id == user_id, GiftSend.created_at >= monday)
            .group_by(GiftSend.sender_id).order_by(total.desc()).limit(20).all())
    ids = [s for s, _ in rows if s not in hidden][:5]
    spent = dict(db.query(GiftSend.sender_id, total).filter(GiftSend.sender_id.in_(ids + [user_id]))
                 .group_by(GiftSend.sender_id).all())
    names = dict(db.query(User.id, User.username).filter(User.id.in_(ids)).all())
    table = levels(db)
    mine = None
    if user_id == me.id:       # how far to the next level is only shown to its owner
        cents = int(spent.get(me.id, 0))
        above = [(need, name) for need, name in table if need > cents]
        mine = {"next": above[-1][1], "percent": cents * 100 // above[-1][0]} if above else None
    return {"level": _level(int(spent.get(user_id, 0)), table), "progress": mine,
            "top": [{"username": names[i], "level": _level(int(spent.get(i, 0)), table)} for i in ids if i in names]}


def supporter_level(db, user_id: str):
    """The person's level name, or None."""
    spent = db.query(func.sum(GiftSend.value_cents)).filter(GiftSend.sender_id == user_id).scalar() or 0
    return _level(int(spent), levels(db))
