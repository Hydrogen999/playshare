"""Sound Relay: up to 10 people each add 5 seconds on the same sound."""
import uuid
from types import SimpleNamespace

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.database import get_db
from app.deps import get_current_user
from app.models.coin_alert import CoinAlert
from app.models.relay import RelayClip, RelayReport
from app.models.user import User
from app.services import monetize, sounds
from app.services.media import save_media
from app.services.video_probe import probe_bytes

router = APIRouter(prefix="/api/v1/relays", tags=["relays"])
MAX_PARTS, MAX_BYTES = 10, 25 * 1024 * 1024
HIDE_AT = 3      # this many people reporting hides a part until an admin looks


def hidden_ids(db):
    q = db.query(RelayReport.part_id).group_by(RelayReport.part_id).having(func.count() >= HIDE_AT)
    return {i for (i,) in q.all()}


@router.get("")
def relays(me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    latest = db.query(RelayClip.relay_id).order_by(RelayClip.created_at.desc()).limit(300).all()
    ids = list(dict.fromkeys(i for (i,) in latest))[:30]
    rows = (db.query(RelayClip, User.username).join(User, User.id == RelayClip.user_id)
            .filter(RelayClip.relay_id.in_(ids), User.is_banned.is_(False)).order_by(RelayClip.position).all())
    out = {i: [] for i in ids}
    hidden = hidden_ids(db)
    mine = {i for (i,) in db.query(RelayReport.part_id).filter(RelayReport.user_id == me.id)}
    for c, name in rows:
        if c.id in hidden or c.id in mine:
            continue
        out[c.relay_id].append({"id": c.id, "name": name, "media_url": c.media_url, "sound_url": c.sound_url,
                                "mine": c.user_id == me.id})
    counts = dict(db.query(RelayClip.relay_id, func.count()).filter(RelayClip.relay_id.in_(ids)).group_by(RelayClip.relay_id).all())
    joined = {i for (i,) in db.query(RelayClip.relay_id).filter(RelayClip.user_id == me.id)}
    return [{"id": i, "parts": p, "full": counts[i] >= MAX_PARTS, "joined": i in joined} for i, p in out.items() if p]


@router.post("")
def add_part(file: UploadFile = File(...), relay_id: str = Form(""), sound_ref: str = Form(""),
             me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    parts = db.query(RelayClip).filter(RelayClip.relay_id == relay_id).order_by(RelayClip.position).all() if relay_id else []
    if relay_id and not parts:
        raise HTTPException(404, "That relay is gone.")
    if len(parts) >= MAX_PARTS or any(p.user_id == me.id for p in parts):
        raise HTTPException(409, "This relay is full, or you already added your part.")
    data = file.file.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise HTTPException(413, "That clip is too big.")
    try:
        info = probe_bytes(data)              # None if the server cannot measure; the player also cuts at 5s
        if info and info.duration_s > 6:
            raise HTTPException(400, "Your part must be 5 seconds. Trim it and try again.")
        sound_url = parts[0].sound_url if parts else sounds.resolve(db, me, sound_ref)["media_url"]
        url = save_media(db, me.id, data, file.filename or "part.mp4", only=("video",))
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(400, str(getattr(e, "detail", "")) or "Could not use that video or sound.")
    new_id = str(uuid.uuid4())
    db.add(RelayClip(id=new_id, relay_id=relay_id or new_id, user_id=me.id, media_url=url, sound_url=sound_url,
                     position=parts[-1].position + 1 if parts else 0))
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "Someone passed it on at the same moment. Try again.")
    return {"ok": True}


@router.delete("/parts/{part_id}")
def delete_part(part_id: str, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    c = db.get(RelayClip, part_id)
    if not c or (c.user_id != me.id and me.role != "admin"):
        raise HTTPException(404, "Not found.")
    db.delete(c)
    db.commit()
    return {"ok": True}


@router.post("/parts/{part_id}/report")
def report_part(part_id: str, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    c = db.get(RelayClip, part_id)
    if not c or c.user_id == me.id:
        raise HTTPException(404, "Not found.")
    if not db.get(RelayReport, (part_id, me.id)):
        db.add(RelayReport(part_id=part_id, user_id=me.id))
        db.flush()
        if db.query(RelayReport).filter(RelayReport.part_id == part_id).count() == HIDE_AT:
            db.add(CoinAlert(user_id=c.user_id, amount=0, reason="Sound Relay part hidden after reports"))
        db.commit()
    return {"ok": True}


@router.post("/parts/{part_id}/gift")
def gift_part(part_id: str, data: dict, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    c = db.get(RelayClip, part_id)
    if not c or part_id in hidden_ids(db):
        raise HTTPException(404, "Not found.")
    target = SimpleNamespace(id=c.relay_id, host_id=c.user_id, ended_at=None, gifts_cents=0, creator_cents=0)
    try:
        monetize.send(db, me, target, str(data.get("gift_id")), 1)
    except monetize.MoneyError as e:
        raise HTTPException(e.status_code, e.message)
    return {"ok": True}
