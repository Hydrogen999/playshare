"""Admin console: communities, and reported chat messages and statuses."""
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.database import get_db
from app.models.community import Community, CommunityBan
from app.models.safety import UserReport
from app.models.social import ChatGroup, ChatGroupMember, DirectMessage, Status
from app.models.user import User
from app.services import admin_auth
from app.services.admin_deps import require_perm

router = APIRouter(prefix="/api/v1/admin", tags=["admin-community"])


def _names(db, ids):
    return dict(db.query(User.id, User.username).filter(User.id.in_(list(ids))).all())


@router.get("/communities")
def communities(ctx=Depends(require_perm("content.read")), db: Session = Depends(get_db)):
    rows = db.query(Community, ChatGroup).filter(Community.group_id == ChatGroup.id).all()
    counts = dict(db.query(ChatGroupMember.group_id, func.count()).group_by(ChatGroupMember.group_id).all())
    names = _names(db, {g.creator_id for _, g in rows})
    return [{"id": g.id, "name": g.name, "category": c.category, "description": c.description,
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
        UserReport.status == "open", UserReport.target_type.in_(("message", "status"))
    ).order_by(UserReport.created_at.desc()).limit(100).all()
    names = _names(db, {r.reported_user_id for r in reports})
    out = []
    for r in reports:
        item = db.get(DirectMessage if r.target_type == "message" else Status, r.target_id)
        text = next((getattr(item, f) for f in ("content", "text", "caption") if getattr(item, f, None)), "")
        out.append({"id": r.id, "type": r.target_type, "reason": r.reason, "details": r.details,
                    "author": names.get(r.reported_user_id), "text": text[:500],
                    "media_url": getattr(item, "media_url", None), "gone": item is None})
    return out


@router.post("/reported-items/{report_id}/{action}")
def act(report_id: str, action: str, ctx=Depends(require_perm("content.moderate")), db: Session = Depends(get_db)):
    r = db.get(UserReport, report_id)
    if not r or r.target_type not in ("message", "status") or action not in ("remove", "dismiss"):
        raise HTTPException(404, "Report not found")
    if action == "remove":
        item = db.get(DirectMessage if r.target_type == "message" else Status, r.target_id)
        if item is not None:
            if r.target_type == "message":
                item.deleted_at = datetime.now(timezone.utc)   # kept as evidence, hidden from users
            else:
                db.delete(item)
    r.status = "actioned" if action == "remove" else "dismissed"
    r.reviewed_by, r.reviewed_at = ctx.user.id, datetime.now(timezone.utc)
    db.commit()
    admin_auth.log_event(db, f"report_{action}", user_id=ctx.user.id, ok=True, detail=f"{r.target_type} {r.target_id}")
    return {"ok": True}
