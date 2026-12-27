from datetime import datetime, timezone

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from pydantic import BaseModel
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.database import get_db
from app.deps import get_current_user
from app.models.community import Community, CommunityAdminsOnly, CommunityBan, CommunityCoAdmin, CommunityProfile
from app.services.media import BadMedia, save_media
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
MAX_MEMBERS = 5000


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
    profiles = {p.group_id: p for p in db.query(CommunityProfile)}
    out = [
        {"id": g.id, "name": g.name, "category": c.category, "description": c.description,
         "member_count": counts.get(g.id, 0), "joined": g.id in mine, "owner": g.creator_id == me.id,
         "rules": getattr(profiles.get(g.id), "rules", ""), "photo_url": getattr(profiles.get(g.id), "photo_url", None),
         "verified": getattr(profiles.get(g.id), "verified", "0") == "1"}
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
    p = db.get(CommunityProfile, group_id)
    pin = db.get(DirectMessage, p.pinned_id) if p and p.pinned_id else None
    owner = group.creator_id == me.id
    return {"community": True, "owner": owner, "staff": owner or db.get(CommunityCoAdmin, (group_id, me.id)) is not None,
            "rules": p.rules if p else "", "photo_url": p.photo_url if p else None,
            "pinned": pin.content if pin and pin.deleted_at is None else None, "name": group.name, "category": c.category,
            "description": c.description, "admins_only": db.get(CommunityAdminsOnly, group_id) is not None,
            "members": db.query(ChatGroupMember).filter_by(group_id=group_id).count()}


@router.delete("/{group_id}/messages/{message_id}")
async def delete_message(group_id: str, message_id: str, me: User = Depends(get_current_user),
                         db: Session = Depends(get_db)):
    _staff(db, group_id, me.id)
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
    _staff(db, group_id, me.id)
    group = db.get(ChatGroup, group_id)
    if user_id == group.creator_id or (db.get(CommunityCoAdmin, (group_id, user_id)) and me.id != group.creator_id):
        raise HTTPException(403, "Only the creator can remove an admin.")
    db.query(CommunityCoAdmin).filter_by(group_id=group_id, user_id=user_id).delete()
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


def _staff(db, group_id, user_id):
    member = db.query(ChatGroupMember).filter_by(group_id=group_id, user_id=user_id).first()
    if not (member and db.get(CommunityCoAdmin, (group_id, user_id))):
        _owned(db, group_id, user_id)


def _profile(db, group_id):
    p = db.get(CommunityProfile, group_id)
    if not p:
        p = CommunityProfile(group_id=group_id, rules="", verified="0")
        db.add(p)
    return p


class RulesIn(BaseModel):
    rules: str


@router.patch("/{group_id}/rules")
def set_rules(group_id: str, data: RulesIn, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _owned(db, group_id, me.id)
    _profile(db, group_id).rules = data.rules.strip()[:1000]
    db.commit()
    return {"ok": True}


@router.post("/{group_id}/pin/{message_id}")
def pin(group_id: str, message_id: str, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Pinning the pinned message again unpins it."""
    _staff(db, group_id, me.id)
    msg = db.get(DirectMessage, message_id)
    if not msg or msg.group_id != group_id:
        raise HTTPException(404, "Message not found")
    p = _profile(db, group_id)
    p.pinned_id = None if p.pinned_id == message_id else message_id
    db.commit()
    return {"ok": True}


@router.post("/{group_id}/co-admin/{user_id}")
def co_admin(group_id: str, user_id: str, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Creator only. Calling it again takes the role away."""
    _owned(db, group_id, me.id)
    if user_id == me.id or not db.query(ChatGroupMember).filter_by(group_id=group_id, user_id=user_id).first():
        raise HTTPException(400, "Pick a subscriber.")
    row = db.get(CommunityCoAdmin, (group_id, user_id))
    if row:
        db.delete(row)
    else:
        db.add(CommunityCoAdmin(group_id=group_id, user_id=user_id))
    db.commit()
    return {"admin": row is None}


@router.post("/{group_id}/photo")
def photo(group_id: str, file: UploadFile = File(...), me: User = Depends(get_current_user),
          db: Session = Depends(get_db)):
    _owned(db, group_id, me.id)
    if not hit(f"cphoto:{me.id}", 10, 3600):
        raise HTTPException(429, "Try again later.")
    try:
        url = save_media(db, me.id, file.file.read(8 * 1024 * 1024 + 1), file.filename or "", only=("image",))
    except BadMedia as e:
        raise HTTPException(400, str(e))
    _profile(db, group_id).photo_url = url
    db.commit()
    return {"photo_url": url}
