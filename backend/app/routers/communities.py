from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.database import get_db
from app.deps import get_current_user
from app.models.community import Community, CommunityAdminsOnly, CommunityBan
from app.models.social import ChatGroup, ChatGroupMember, DirectMessage
from app.models.user import User
from app.services import admin_auth
from app.services.admin_deps import require_perm_user
from app.services.premium import is_premium
from app.services.ratelimit import hit
from app.services.safety import blocked_ids
from app.ws.dm import dm_hub

router = APIRouter(prefix="/api/v1/communities", tags=["communities"])

CATEGORIES = ["Football", "Music", "Gaming", "Movies", "Tech", "Fashion", "Other"]
MAX_MEMBERS = 500


class CommunityIn(BaseModel):
    name: str
    category: str
    description: str = ""


@router.get("")
def list_communities(q: str = "", me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    counts = dict(db.query(ChatGroupMember.group_id, func.count()).group_by(ChatGroupMember.group_id).all())
    mine = {r.group_id for r in db.query(ChatGroupMember).filter_by(user_id=me.id)}
    hidden = blocked_ids(db, me.id)
    rows = db.query(Community, ChatGroup).filter(Community.group_id == ChatGroup.id).all()
    words = q.lower().split()[:6]     # every word must appear in the name, purpose or category
    rows = [(c, g) for c, g in rows
            if all(w in f"{g.name} {c.description} {c.category}".lower() for w in words)]
    out = [
        {"id": g.id, "name": g.name, "category": c.category, "description": c.description,
         "member_count": counts.get(g.id, 0), "joined": g.id in mine, "owner": g.creator_id == me.id}
        for c, g in rows if g.creator_id not in hidden
    ]
    return sorted(out, key=lambda x: -x["member_count"])[:100]


@router.post("")
def create_community(data: CommunityIn, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    if not is_premium(db, me.id):
        raise HTTPException(403, "Creating a community is a Premium feature.")
    name, description = data.name.strip(), data.description.strip()
    if not 3 <= len(name) <= 64 or not 10 <= len(description) <= 200 or data.category not in CATEGORIES:
        raise HTTPException(400, "Add a name (3-64 characters) and its purpose (10-200 characters).")
    if not hit(f"community:{me.id}", 3, 86400):
        raise HTTPException(429, "You can create 3 communities a day.")
    group = ChatGroup(name=name, creator_id=me.id)
    db.add(group)
    db.flush()
    db.add(ChatGroupMember(group_id=group.id, user_id=me.id))
    db.add(Community(group_id=group.id, category=data.category, description=description))
    db.commit()
    return {"id": group.id}


@router.post("/{group_id}/join")
def join(group_id: str, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    group = db.get(ChatGroup, group_id)
    if not db.get(Community, group_id) or not group or group.creator_id in blocked_ids(db, me.id):
        raise HTTPException(404, "Community not found")
    if db.get(CommunityBan, (group_id, me.id)):
        raise HTTPException(403, "You were removed from this community.")
    if not db.query(ChatGroupMember).filter_by(group_id=group_id, user_id=me.id).first():
        if db.query(ChatGroupMember).filter_by(group_id=group_id).count() >= MAX_MEMBERS:
            raise HTTPException(409, "This community is full.")
        db.add(ChatGroupMember(group_id=group_id, user_id=me.id))
        db.commit()
    return {"ok": True}


@router.post("/{group_id}/leave")
def leave(group_id: str, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    group = db.get(ChatGroup, group_id)
    if not db.get(Community, group_id) or not group:
        raise HTTPException(404, "Community not found")
    if group.creator_id == me.id:
        raise HTTPException(400, "You created this community, so you can't leave it.")
    db.query(ChatGroupMember).filter_by(group_id=group_id, user_id=me.id).delete()
    db.commit()
    return {"ok": True}


def _owned(db, group_id, user_id):
    group = db.get(ChatGroup, group_id)
    if not db.get(Community, group_id) or not group or group.creator_id != user_id:
        raise HTTPException(403, "Only the community creator can do that.")


@router.get("/{group_id}/role")
def role(group_id: str, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    group = db.get(ChatGroup, group_id)
    c = db.get(Community, group_id)
    if not c or not group or not db.query(ChatGroupMember).filter_by(group_id=group_id, user_id=me.id).first():
        return {"community": False, "owner": False}
    return {"community": True, "owner": group.creator_id == me.id, "name": group.name, "category": c.category,
            "description": c.description, "admins_only": db.get(CommunityAdminsOnly, group_id) is not None,
            "members": db.query(ChatGroupMember).filter_by(group_id=group_id).count()}


@router.delete("/{group_id}/messages/{message_id}")
async def delete_message(group_id: str, message_id: str, me: User = Depends(get_current_user),
                         db: Session = Depends(get_db)):
    _owned(db, group_id, me.id)
    msg = db.get(DirectMessage, message_id)
    if not msg or msg.group_id != group_id:
        raise HTTPException(404, "Message not found")
    msg.deleted_at = datetime.now(timezone.utc)
    event = {"type": "dm:deleted", "message_id": msg.id, "sender_id": msg.sender_id,
             "recipient_id": None, "group_id": group_id}
    db.commit()
    for row in db.query(ChatGroupMember).filter_by(group_id=group_id).all():
        await dm_hub.send_to_user(row.user_id, event)
    return {"ok": True}


@router.post("/{group_id}/remove/{user_id}")
def remove(group_id: str, user_id: str, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _owned(db, group_id, me.id)
    if user_id == me.id:
        raise HTTPException(400, "You can't remove yourself.")
    db.merge(CommunityBan(group_id=group_id, user_id=user_id))
    db.query(ChatGroupMember).filter_by(group_id=group_id, user_id=user_id).delete()
    db.commit()
    return {"ok": True}


@router.get("/{group_id}/removed")
def removed(group_id: str, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _owned(db, group_id, me.id)
    rows = db.query(User).join(CommunityBan, CommunityBan.user_id == User.id).filter(
        CommunityBan.group_id == group_id).all()
    return [{"id": u.id, "username": u.username} for u in rows]


@router.delete("/{group_id}/removed/{user_id}")
def allow_back(group_id: str, user_id: str, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _owned(db, group_id, me.id)
    db.query(CommunityBan).filter_by(group_id=group_id, user_id=user_id).delete()
    db.commit()
    return {"ok": True}


@router.delete("/{group_id}")
def shut_down(group_id: str, admin: User = Depends(require_perm_user("content.moderate", allow_app_token=True)),
              db: Session = Depends(get_db)):
    """App admins only. Messages are kept, so reports can still be checked."""
    group = db.get(ChatGroup, group_id)
    community = db.get(Community, group_id)
    if not group or not community:
        raise HTTPException(404, "Community not found")
    detail = f"{group.name} ({group_id}), created by {group.creator_id}"
    db.query(ChatGroupMember).filter_by(group_id=group_id).delete()
    db.query(CommunityBan).filter_by(group_id=group_id).delete()
    db.delete(community)
    db.delete(group)
    db.commit()
    admin_auth.log_event(db, "community_shutdown", user_id=admin.id, ok=True, detail=detail)
    return {"ok": True}


class SettingsIn(BaseModel):
    description: str
    category: str
    admins_only: bool


@router.patch("/{group_id}/settings")
def save_settings(group_id: str, data: SettingsIn, me: User = Depends(get_current_user),
                  db: Session = Depends(get_db)):
    _owned(db, group_id, me.id)
    description = data.description.strip()
    if not 10 <= len(description) <= 200 or data.category not in CATEGORIES:
        raise HTTPException(400, "The purpose must be 10-200 characters.")
    c = db.get(Community, group_id)
    c.description, c.category = description, data.category
    row = db.get(CommunityAdminsOnly, group_id)
    if data.admins_only and not row:
        db.add(CommunityAdminsOnly(group_id=group_id))
    elif row and not data.admins_only:
        db.delete(row)
    db.commit()
    return {"ok": True}


@router.get("/{group_id}/media")
def media(group_id: str, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    if not db.query(ChatGroupMember).filter_by(group_id=group_id, user_id=me.id).first():
        raise HTTPException(403, "Subscribe to see the media.")
    q = db.query(DirectMessage).filter(DirectMessage.group_id == group_id, DirectMessage.media_url.isnot(None),
                                       DirectMessage.deleted_at.is_(None))
    hidden = blocked_ids(db, me.id)
    if hidden:
        q = q.filter(~DirectMessage.sender_id.in_(list(hidden)))
    return [{"url": m.media_url} for m in q.order_by(DirectMessage.created_at.desc()).limit(60).all()]
