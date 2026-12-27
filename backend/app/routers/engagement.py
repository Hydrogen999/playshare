from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.database import get_db
from app.deps import get_current_user
from app.models.engagement import ReelWatch
from app.models.ops import Challenge
from app.models.reels import Reel
from app.models.user import User
from app.services import reels as svc
from app.services.ratelimit import hit
from app.services.safety import blocked_ids

router = APIRouter(prefix="/api/v1", tags=["engagement"])

THEMES = [
    ("Show your dance move", "DanceMove"), ("Cook something", "CookIt"), ("Your best football skill", "SkillShow"),
    ("Outfit of the day", "OutfitToday"), ("Make us laugh", "MakeUsLaugh"), ("Show your city", "MyCity"),
    ("Sing one line", "SingOne"), ("Something you made", "IMadeThis"), ("Your pet or favourite animal", "AnimalTime"),
    ("A tip everyone should know", "QuickTip"),
]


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
    title, tag = THEMES[now.date().toordinal() % len(THEMES)]
    start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    # A challenge created on the admin page wins over the built-in daily themes.
    official = (db.query(Challenge).filter(Challenge.active.is_(True), Challenge.starts_at <= now, Challenge.ends_at > now)
                .order_by(Challenge.ends_at).first())
    if official:
        title, tag, start = official.title, official.hashtag, official.starts_at
    q = db.query(Reel).filter(Reel.created_at >= start, Reel.caption.ilike(f"%#{tag}%"))
    hidden = blocked_ids(db, me.id)
    if hidden:
        q = q.filter(~Reel.user_id.in_(list(hidden)))
    rows = svc._meta_mod().filter_viewable(db, me, q.order_by(Reel.likes.desc()).limit(60).all())
    return {"title": title, "tag": tag, "reels": svc._present(db, rows, me.id)}
