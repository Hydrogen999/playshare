import json
from datetime import datetime, timezone, date, timedelta
from fastapi import APIRouter, Depends, HTTPException, UploadFile, File, Form
from sqlalchemy import and_, or_
from sqlalchemy.orm import Session

from app.database import get_db
from app.deps import get_current_user
from app.models.social import DirectMessage, Notification, Friendship
from app.models.user import User
from sqlalchemy import select
from app.models.market import MarketDM
from app.schemas.social import ConversationOut, DMOut, SendDMIn
from app.services.media import BadMedia, MAX_ANY, save_media
from app.services import reel_streaks
from app.services.premium import premium_bulk
from app.services.safety import blocked_ids, check_interaction
from app.services.userextra import extras

router = APIRouter(prefix="/api/v1/dm", tags=["dm"])

def _is_premium(db: Session, user_id: str) -> bool:
    return premium_bulk(db, [user_id]).get(user_id, False)

def _preview(m) -> str:
    mu = m.media_url or ""
    if mu.startswith("live:"):
        return "📍 Live location"
    if mu.startswith("snap:"):
        return "📸 Snap"
    if mu.startswith("trip:"):
        return "🛡️ Trip"
    return m.content[:80] or "📷 Image"


@router.post("/streak/{friend_id}/restore")
def restore_streak_old(friend_id: str, me: User = Depends(get_current_user)):
    """Old free restore (anyone could restore any streak for nothing). Streaks now come from sharing Reels."""
    raise HTTPException(410, "Streaks now work by sharing Reels. Restore from the streak screen in the chat.")


@router.get("", response_model=list[ConversationOut])
def list_conversations(me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    # --- FIX: ONLY GET DIRECT MESSAGES (group_id is null) ---
    rows = (
        db.query(DirectMessage)
        .filter(
            or_(DirectMessage.sender_id == me.id, DirectMessage.recipient_id == me.id),
            DirectMessage.group_id.is_(None),
            ~DirectMessage.id.in_(select(MarketDM.message_id)),
        )
        .order_by(DirectMessage.created_at.desc())
        .all()
    )

    seen: set[str] = set()
    convos: list[ConversationOut] = []
    hidden = blocked_ids(db, me.id)
    ex_all = extras(db, list({(m.recipient_id if m.sender_id == me.id else m.sender_id) for m in rows if (m.recipient_id if m.sender_id == me.id else m.sender_id)}))
    
    streak_map = reel_streaks.streaks_map(db, me.id, list({(m.recipient_id if m.sender_id == me.id else m.sender_id) for m in rows if (m.recipient_id if m.sender_id == me.id else m.sender_id)}))

    for m in rows:
        other = m.recipient_id if m.sender_id == me.id else m.sender_id
        if not other or other in seen or other in hidden: # Safety check
            continue
        seen.add(other)
        u = db.get(User, other)
        unread = db.query(DirectMessage).filter(
            DirectMessage.sender_id == other,
            DirectMessage.recipient_id == me.id,
            DirectMessage.read_at.is_(None),
            ~DirectMessage.id.in_(select(MarketDM.message_id)),
        ).count()
        
        convos.append(ConversationOut(
            user_id=other,
            username=u.username if u else "unknown",
            avatar_id=u.profile.avatar_id if u and u.profile else "fox",
            last_message=_preview(m),
            last_at=m.created_at.isoformat(),
            unread_count=unread,
            streak=streak_map.get(other, {}).get("count", 0),
            streak_state=streak_map.get(other, {}).get("state", "none"),
            streak_at_risk=bool(streak_map.get(other, {}).get("at_risk", False)),
            avatar_url=ex_all.get(other, {}).get("avatar_url"),
            is_verified=ex_all.get(other, {}).get("is_verified", False),
        ))
    return convos

@router.post("/upload")
async def upload_chat_media(
    file: UploadFile = File(...),
    me: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Photos, voice notes and videos for chat. The real file type is checked
    from the bytes; the returned URL is served safely from /media/."""
    data = await file.read(MAX_ANY + 1)
    try:
        url = save_media(db, me.id, data, file.filename or "")
    except BadMedia as e:
        raise HTTPException(status_code=400, detail=str(e))
    db.commit()
    return {"url": url}

@router.get("/{user_id}", response_model=list[DMOut])
def get_conversation(user_id: str, limit: int = 100, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    retention = me.profile.chat_retention_days or 1
    if not _is_premium(db, me.id) and retention > 1:
        retention = 1
        
    cutoff = datetime.now(timezone.utc) - timedelta(days=retention)

    # --- FIX: ONLY GET DIRECT MESSAGES (group_id is null) ---
    rows = (
        db.query(DirectMessage)
        .filter(
            or_(
                and_(DirectMessage.sender_id == me.id, DirectMessage.recipient_id == user_id),
                and_(DirectMessage.sender_id == user_id, DirectMessage.recipient_id == me.id),
            ),
            DirectMessage.group_id.is_(None),
            DirectMessage.created_at >= cutoff,
            ~DirectMessage.id.in_(select(MarketDM.message_id)),
        )
        .order_by(DirectMessage.created_at.asc())
        .limit(min(limit, 500))
        .all()
    )

    changed = False
    for m in rows:
        if m.recipient_id == me.id and m.read_at is None:
            m.read_at = datetime.now(timezone.utc)
            changed = True
    if changed: db.commit()

    return [
        DMOut(
            id=m.id, sender_id=m.sender_id, recipient_id=m.recipient_id,
            content=m.content, media_url=m.media_url, read=m.read_at is not None,
            created_at=m.created_at.isoformat(),
        )
        for m in rows
    ]

@router.post("/{user_id}", response_model=DMOut)
async def send_dm(
    user_id: str,
    content: str = Form(""),
    media: UploadFile | None = File(None),
    me: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if user_id == me.id:
        raise HTTPException(400, "Cannot DM yourself")
    if not db.get(User, user_id):
        raise HTTPException(404, "User not found")
    why = check_interaction(db, me.id, user_id, "message")
    if why:
        raise HTTPException(403, why)

    media_url = None
    if media:
        data = await media.read(MAX_ANY + 1)
        try:
            media_url = save_media(db, me.id, data, media.filename or "",
                                   only=None if _is_premium(db, me.id) else ("image",))
        except BadMedia as e:
            raise HTTPException(400, str(e))

    if not content and not media_url:
        raise HTTPException(400, "Empty message")

    m = DirectMessage(sender_id=me.id, recipient_id=user_id, content=content[:1000], media_url=media_url)
    db.add(m)
    db.flush()


    notif = Notification(
        user_id=user_id, type="dm",
        payload=json.dumps({
            "from_id": me.id, "from_username": me.username,
            "from_avatar": me.profile.avatar_id if me.profile else "fox",
            "message_id": m.id, "preview": content[:60] if content else "📷 Image",
        }),
    )
    db.add(notif)
    db.commit()
    db.refresh(m)

    return DMOut(
        id=m.id, sender_id=m.sender_id, recipient_id=m.recipient_id,
        content=m.content, media_url=m.media_url, read=False,
        created_at=m.created_at.isoformat(),
    )
