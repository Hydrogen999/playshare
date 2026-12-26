from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.database import get_db
from app.deps import get_current_user
from app.models.reel_meta import ReelMeta
from app.models.reel_social import ReelDuet, ReelDuetOff, ReelRepost, ReelRepostTime, ReelSaved
from app.models.reels import Reel, UserFollow
from app.models.user import User
from app.services import reels as svc
from app.services.ratelimit import hit
from app.services.safety import blocked_ids

router = APIRouter(prefix="/api/v1/reels", tags=["reel social"])


def _reel(db, me, reel_id):
    try:
        return svc.get_reel(db, me, reel_id)    # checks blocks and who may watch
    except Exception as e:
        raise HTTPException(404, "Video not found") from e


def _public(db, reel):
    meta = db.get(ReelMeta, reel.id)
    return meta is None or meta.visibility == "public"


def _social(db, me, reel):
    reposters = db.query(User).join(ReelRepost, ReelRepost.user_id == User.id).filter(ReelRepost.reel_id == reel.id)
    followed = db.query(UserFollow.following_id).filter(UserFollow.follower_id == me.id)
    hidden = blocked_ids(db, me.id)
    # Only people the viewer follows are ever named. Everyone else is just part of the number.
    names = [u.username for u in reposters.filter(User.id.in_(followed)) if u.id not in hidden]
    duet = db.get(ReelDuet, reel.id)
    source = db.get(Reel, duet.source_id) if duet else None
    creator = db.get(User, source.user_id) if source else None
    return {
        "saved": db.get(ReelSaved, (reel.id, me.id)) is not None,
        "count": reposters.count(),
        "reposted": db.get(ReelRepost, (reel.id, me.id)) is not None,
        "names": names[:20],
        "duet_with": creator.username if creator else None,
        "allow_duet": _public(db, reel) and db.get(ReelDuetOff, reel.id) is None,
        "public": _public(db, reel),
    }


@router.get("/{reel_id}/social")
def social(reel_id: str, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return _social(db, me, _reel(db, me, reel_id))


@router.post("/{reel_id}/repost")
def toggle_repost(reel_id: str, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    reel = _reel(db, me, reel_id)
    row = db.get(ReelRepost, (reel.id, me.id))
    if row:
        db.delete(row)
        db.query(ReelRepostTime).filter_by(reel_id=reel.id, user_id=me.id).delete()
    else:
        if reel.user_id == me.id or not _public(db, reel):
            raise HTTPException(400, "You can only repost other people's public videos.")
        if not hit(f"repost:{me.id}", 100, 3600):
            raise HTTPException(429, "Slow down a little.")
        db.add(ReelRepost(reel_id=reel.id, user_id=me.id))
        db.merge(ReelRepostTime(reel_id=reel.id, user_id=me.id))
    db.commit()
    return _social(db, me, reel)


class DuetIn(BaseModel):
    source_id: str


@router.post("/{reel_id}/duet")
def link_duet(reel_id: str, data: DuetIn, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    mine, source = _reel(db, me, reel_id), _reel(db, me, data.source_id)
    if mine.user_id != me.id or mine.id == source.id:
        raise HTTPException(403, "That isn't your video.")
    if not _social(db, me, source)["allow_duet"]:
        raise HTTPException(403, "Duets are turned off for that video.")
    db.merge(ReelDuet(reel_id=mine.id, source_id=source.id))
    db.commit()
    return {"ok": True}


@router.post("/{reel_id}/duet-toggle")
def toggle_duet(reel_id: str, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    reel = _reel(db, me, reel_id)
    if reel.user_id != me.id:
        raise HTTPException(403, "Only the creator can change this.")
    row = db.get(ReelDuetOff, reel.id)
    if row:
        db.delete(row)
    else:
        db.add(ReelDuetOff(reel_id=reel.id))
    db.commit()
    return _social(db, me, reel)


@router.post("/{reel_id}/save")
def toggle_save(reel_id: str, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    reel = _reel(db, me, reel_id)
    row = db.get(ReelSaved, (reel.id, me.id))
    if row:
        db.delete(row)
    else:
        db.add(ReelSaved(reel_id=reel.id, user_id=me.id))
    db.commit()
    return _social(db, me, reel)


@router.get("/saved/mine")
def my_saved(me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Only ever the caller's own list. Videos they may no longer watch are left out."""
    rows = db.query(Reel).join(ReelSaved, ReelSaved.reel_id == Reel.id).filter(
        ReelSaved.user_id == me.id).order_by(ReelSaved.created_at.desc()).limit(60).all()
    hidden = blocked_ids(db, me.id)
    rows = [r for r in rows if r.user_id not in hidden]
    return svc._present(db, svc._meta_mod().filter_viewable(db, me, rows), me.id)
