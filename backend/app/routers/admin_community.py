"""Admin console: communities, and reported chat messages and statuses."""
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.database import get_db
from app.models.community import Community, CommunityBan, CommunityProfile
from app.models.reels import Reel, ReelComment
from app.models.engagement import ChallengeSent, ReelWatch, SupporterLevel, UserDay
from app.routers.engagement import levels
from app.models.monetize import GiftSend
from app.models.safety import UserReport
from app.models.social import ChatGroup, ChatGroupMember, DirectMessage, Status
from app.models.user import User
from app.services import admin_auth, daily_challenge, fcm
from app.services.admin_deps import require_perm

MODELS = {"message": DirectMessage, "status": Status, "comment": ReelComment}
router = APIRouter(prefix="/api/v1/admin", tags=["admin-community"])


def _names(db, ids):
    return dict(db.query(User.id, User.username).filter(User.id.in_(list(ids))).all())


@router.get("/communities")
def communities(ctx=Depends(require_perm("content.read")), db: Session = Depends(get_db)):
    rows = db.query(Community, ChatGroup).filter(Community.group_id == ChatGroup.id).all()
    counts = dict(db.query(ChatGroupMember.group_id, func.count()).group_by(ChatGroupMember.group_id).all())
    names = _names(db, {g.creator_id for _, g in rows})
    badged = {p.group_id for p in db.query(CommunityProfile).filter_by(verified="1")}
    return [{"verified": g.id in badged, "id": g.id, "name": g.name, "category": c.category, "description": c.description,
             "creator": names.get(g.creator_id), "members": counts.get(g.id, 0)} for c, g in rows]


@router.post("/communities/{group_id}/shutdown")
def shutdown(group_id: str, ctx=Depends(require_perm("content.moderate")), db: Session = Depends(get_db)):
    group, community = db.get(ChatGroup, group_id), db.get(Community, group_id)
    if not group or not community:
        raise HTTPException(404, "Community not found")
    detail = f"{group.name} ({group_id}), created by {group.creator_id}"
    db.query(ChatGroupMember).filter_by(group_id=group_id).delete()
    db.query(CommunityBan).filter_by(group_id=group_id).delete()
    db.delete(community)
    db.delete(group)
    db.commit()
    admin_auth.log_event(db, "community_shutdown", user_id=ctx.user.id, ok=True, detail=detail)
    return {"ok": True}


@router.get("/reported-items")
def reported_items(ctx=Depends(require_perm("reports.read")), db: Session = Depends(get_db)):
    reports = db.query(UserReport).filter(
        UserReport.status == "open", UserReport.target_type.in_(("message", "status", "comment"))
    ).order_by(UserReport.created_at.desc()).limit(100).all()
    names = _names(db, {r.reported_user_id for r in reports})
    out = []
    for r in reports:
        item = db.get(MODELS[r.target_type], r.target_id)
        text = next((getattr(item, f) for f in ("content", "text", "caption") if getattr(item, f, None)), "")
        out.append({"id": r.id, "type": r.target_type, "reason": r.reason, "details": r.details,
                    "author": names.get(r.reported_user_id), "text": text[:500],
                    "media_url": getattr(item, "media_url", None), "gone": item is None})
    return out


@router.post("/reported-items/{report_id}/{action}")
def act(report_id: str, action: str, ctx=Depends(require_perm("content.moderate")), db: Session = Depends(get_db)):
    r = db.get(UserReport, report_id)
    if not r or r.target_type not in ("message", "status", "comment") or action not in ("remove", "dismiss"):
        raise HTTPException(404, "Report not found")
    if action == "remove":
        item = db.get(MODELS[r.target_type], r.target_id)
        if item is not None:
            if r.target_type == "message":
                item.deleted_at = datetime.now(timezone.utc)   # kept as evidence, hidden from users
            else:
                if r.target_type == "comment":
                    reel = db.get(Reel, item.reel_id)
                    if reel:
                        reel.comments = max(0, reel.comments - 1)
                db.delete(item)
    r.status = "actioned" if action == "remove" else "dismissed"
    r.reviewed_by, r.reviewed_at = ctx.user.id, datetime.now(timezone.utc)
    db.commit()
    admin_auth.log_event(db, f"report_{action}", user_id=ctx.user.id, ok=True, detail=f"{r.target_type} {r.target_id}")
    return {"ok": True}


@router.post("/communities/{group_id}/verify")
def verify(group_id: str, ctx=Depends(require_perm("content.moderate")), db: Session = Depends(get_db)):
    if not db.get(Community, group_id):
        raise HTTPException(404, "Community not found")
    p = db.get(CommunityProfile, group_id)
    if not p:
        p = CommunityProfile(group_id=group_id, rules="", verified="0")
        db.add(p)
    p.verified = "0" if p.verified == "1" else "1"
    db.commit()
    admin_auth.log_event(db, "community_verify", user_id=ctx.user.id, ok=True, detail=f"{group_id} {p.verified}")
    return {"ok": True}


@router.get("/daily-challenge")
def daily(ctx=Depends(require_perm("content.read")), db: Session = Depends(get_db)):
    now = datetime.now(timezone.utc)
    title, tag, start, from_admin = daily_challenge.current(db, now)
    rows = (db.query(Reel, User.username).join(User, User.id == Reel.user_id)
            .filter(Reel.created_at >= start, Reel.caption.ilike(f"%#{tag}%"))
            .order_by(Reel.likes.desc()).limit(30).all())
    upcoming = []
    for n in range(1, 8):
        day = now.replace(hour=17, minute=0, second=0, microsecond=0) + timedelta(days=n)
        t, g, _, mine = daily_challenge.current(db, day)
        upcoming.append({"day": day.date().isoformat(), "title": t, "tag": g, "from_admin": mine})
    today_row = db.get(ChallengeSent, datetime.now(daily_challenge.LAGOS).date().isoformat())
    return {"title": title, "tag": tag, "from_admin": from_admin, "push_ready": fcm.enabled(),
            "sent_phones": int(today_row.phones) if today_row else None,
            "entries": [{"username": u, "likes": r.likes, "caption": r.caption} for r, u in rows],
            "upcoming": upcoming}


@router.get("/growth")
def growth(ctx=Depends(require_perm("overview.read")), db: Session = Depends(get_db)):
    today = datetime.now(timezone.utc).date()
    day = lambda n: (today - timedelta(days=n)).isoformat()
    since = lambda n: datetime.now(timezone.utc) - timedelta(days=n)

    def active(n):      # different people seen in the last n days, today included
        return db.query(func.count(func.distinct(UserDay.user_id))).filter(UserDay.day >= day(n - 1)).scalar() or 0

    per_day = dict(db.query(UserDay.day, func.count()).filter(UserDay.day >= day(13)).group_by(UserDay.day).all())
    seen = set(db.query(UserDay.user_id, UserDay.day).filter(UserDay.day >= day(40)).all())
    joined = db.query(User.id, User.created_at).filter(User.created_at >= since(38)).all()

    def came_back(n):   # of people who joined, how many were active exactly n days later
        group = [(u, c.date() + timedelta(days=n)) for u, c in joined
                 if today - timedelta(days=30 + n) <= c.date() + timedelta(days=0) < today - timedelta(days=n)]
        back = sum((u, d.isoformat()) in seen for u, d in group)
        return {"percent": round(100 * back / len(group)) if group else None, "people": len(group)}

    def count(model, column):
        return db.query(func.count()).select_from(model).filter(column >= since(7)).scalar() or 0

    return {
        "active": {"today": active(1), "week": active(7), "month": active(30)},
        "daily": [{"date": day(n), "count": per_day.get(day(n), 0)} for n in range(13, -1, -1)],
        "back": {"next_day": came_back(1), "week": came_back(7)},
        "week": {"New accounts": count(User, User.created_at), "Reels posted": count(Reel, Reel.created_at),
                 "Videos watched": count(ReelWatch, ReelWatch.created_at),
                 "Chat messages": count(DirectMessage, DirectMessage.created_at),
                 "Gifts sent": count(GiftSend, GiftSend.created_at)},
        "communities": db.query(func.count(Community.group_id)).scalar() or 0,
    }


class LevelsIn(BaseModel):
    Bronze: float = Field(gt=0, le=1_000_000)     # dollars
    Silver: float = Field(gt=0, le=1_000_000)
    Gold: float = Field(gt=0, le=1_000_000)
    Diamond: float = Field(gt=0, le=1_000_000)


@router.get("/supporter-levels")
def get_levels(ctx=Depends(require_perm("settings.read")), db: Session = Depends(get_db)):
    return {name: cents / 100 for cents, name in reversed(levels(db))}


@router.post("/supporter-levels")
def set_levels(data: LevelsIn, ctx=Depends(require_perm("settings.write")), db: Session = Depends(get_db)):
    cents = {k: round(v * 100) for k, v in data.model_dump().items()}
    if not 0 < cents["Bronze"] < cents["Silver"] < cents["Gold"] < cents["Diamond"]:
        raise HTTPException(400, "Each level must cost more than the one before it.")
    for name, value in cents.items():
        db.merge(SupporterLevel(name=name, cents=value))
    db.commit()
    admin_auth.log_event(db, "supporter_levels", user_id=ctx.user.id, ok=True, detail=str(data.model_dump()))
    return {"ok": True}
