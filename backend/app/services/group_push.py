"""Phone notifications for group and community messages."""
from app.database import SessionLocal
from app.models.community import Community, CommunityCoAdmin, GroupMute
from app.models.social import ChatGroup, ChatGroupMember
from app.models.user import User
from app.services import fcm
from app.services.ratelimit import hit


def muted_ids(group_id: str) -> set:
    with SessionLocal() as db:
        return {str(u) for (u,) in db.query(GroupMute.user_id).filter(GroupMute.group_id == group_id)}


def notify(sender_id: str, group_id: str, text: str, recipients: list) -> None:
    """Runs in a thread. In communities only the creator's and co-admins' posts notify."""
    if not fcm.enabled() or not recipients:
        return
    with SessionLocal() as db:
        group, sender = db.get(ChatGroup, group_id), db.get(User, sender_id)
        if not group or not sender:
            return
        public = db.get(Community, group_id) is not None
        if public and str(group.creator_id) != sender_id and not db.get(CommunityCoAdmin, (group_id, sender_id)):
            return
        title, body = group.name, f"{sender.username}: {text[:120] or 'sent an attachment'}"
    skip = muted_ids(group_id) | {sender_id}
    for uid in map(str, recipients):
        # At most one alert a minute per group, so a busy chat doesn't flood phones.
        if uid not in skip and hit(f"gpush:{group_id}:{uid}", 1, 60):
            fcm.send_to_user(uid, {"type": "group_message", "group_id": group_id}, title=title, body=body)
