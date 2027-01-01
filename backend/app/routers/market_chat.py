"""Buyer and seller chat, kept apart from personal chats."""
import asyncio
import json
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import and_, or_
from sqlalchemy.orm import Session

from app.database import SessionLocal, get_db
from app.deps import get_current_user
from app.models.market import MarketDM, Order, Shop
from app.models.social import DirectMessage, Notification
from app.models.user import User
from app.services import fcm
from app.services.ratelimit import hit
from app.services.safety import blocked_ids, check_interaction
from app.ws.dm import _clean_url, _dm_payload, dm_hub

router = APIRouter(prefix="/api/v1/market", tags=["market"])


def save(sender_id: str, target_id: str, content: str, media_url: str | None) -> dict:
    with SessionLocal() as db:
        m = DirectMessage(sender_id=sender_id, recipient_id=target_id, content=content, media_url=media_url)
        db.add(m)
        db.flush()
        db.add(MarketDM(message_id=m.id))      # same transaction: it is never visible as a personal chat
        db.add(Notification(user_id=target_id, type="market", payload=json.dumps(
            {"from_id": sender_id, "message_id": m.id, "preview": content[:60] or "Photo"})))
        db.commit()
        db.refresh(m)
        return {**_dm_payload(m), "type": "market:new"}


def _push(sender_id: str, target_id: str, text: str):
    with SessionLocal() as db:
        u = db.get(User, sender_id)
        name = u.username if u else "Market"
    fcm.send_to_user(target_id, {"type": "market", "sender_id": sender_id, "sender_name": name},
                     title=f"{name} (Market)", body=text[:80] or "Sent you a photo", kind="dm")


async def deliver(message: dict, sender: str, target: str, text: str):
    await dm_hub.send_to_users([target, sender], message)
    if not dm_hub.is_online(target):
        await asyncio.to_thread(_push, sender, target, text)


def _between(a: str, b: str):
    return and_(or_(and_(DirectMessage.sender_id == a, DirectMessage.recipient_id == b),
                    and_(DirectMessage.sender_id == b, DirectMessage.recipient_id == a)),
                DirectMessage.group_id.is_(None), DirectMessage.id.in_(db_ids()))


def db_ids():
    from sqlalchemy import select
    return select(MarketDM.message_id)


def _can_chat(db: Session, me: str, peer: str) -> bool:
    if db.query(Shop.id).filter(Shop.owner_id.in_([me, peer]), Shop.status == "approved").first():
        return True
    return db.query(Order.id).filter(or_(and_(Order.buyer_id == me, Order.seller_id == peer),
                                         and_(Order.buyer_id == peer, Order.seller_id == me))).first() is not None


@router.get("/chats")
def chats(me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Everyone you have a market message or an order with."""
    people: dict[str, dict] = {}
    rows = (db.query(DirectMessage)
            .filter(or_(DirectMessage.sender_id == me.id, DirectMessage.recipient_id == me.id),
                    DirectMessage.id.in_(db_ids()), DirectMessage.deleted_at.is_(None))
            .order_by(DirectMessage.created_at.desc()).limit(500).all())
    for m in rows:
        other = m.recipient_id if m.sender_id == me.id else m.sender_id
        p = people.setdefault(other, {"last_message": m.content[:80] or "Photo", "at": m.created_at.isoformat(), "unread": 0})
        if m.recipient_id == me.id and m.read_at is None:
            p["unread"] += 1
    orders = (db.query(Order).filter(or_(Order.buyer_id == me.id, Order.seller_id == me.id))
              .order_by(Order.created_at.desc()).limit(200).all())
    for o in orders:
        other = o.seller_id if o.buyer_id == me.id else o.buyer_id
        p = people.setdefault(other, {"last_message": "", "at": o.created_at.isoformat(), "unread": 0})
        p.setdefault("role", "Seller" if o.buyer_id == me.id else "Buyer")
        p.setdefault("product", o.product_name)
    hidden = blocked_ids(db, me.id)
    names = dict(db.query(User.id, User.username).filter(User.id.in_(list(people))).all()) if people else {}
    out = [{"user_id": k, "username": names[k], "role": "", "product": "", **v}
           for k, v in people.items() if k in names and k not in hidden]
    return sorted(out, key=lambda x: x["at"], reverse=True)


@router.get("/chat/{peer_id}")
def history(peer_id: str, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    rows = db.query(DirectMessage).filter(_between(me.id, peer_id)).order_by(DirectMessage.created_at.desc()).limit(200).all()
    changed = False
    for m in rows:
        if m.recipient_id == me.id and m.read_at is None:
            m.read_at = datetime.now(timezone.utc)
            changed = True
    if changed:
        db.commit()
    return [_dm_payload(m) for m in reversed(rows)]


class SendIn(BaseModel):
    content: str = Field("", max_length=1000)
    media_url: str = Field("", max_length=300)


@router.post("/chat/{peer_id}")
async def send(peer_id: str, data: SendIn, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    if peer_id == me.id or not db.get(User, peer_id):
        raise HTTPException(404, "User not found")
    if not _can_chat(db, me.id, peer_id):
        raise HTTPException(403, "Market chat is only for buyers and sellers.")
    why = check_interaction(db, me.id, peer_id, "message")
    if why:
        raise HTTPException(403, why)
    if not hit(f"mchat:{me.id}", 30, 60):
        raise HTTPException(429, "Slow down a little.")
    text = data.content.strip()
    media = _clean_url(data.media_url) if data.media_url else None
    if data.media_url and not media:
        raise HTTPException(400, "That photo is not allowed.")
    if not text and not media:
        raise HTTPException(400, "Type a message first.")
    message = save(me.id, peer_id, text, media)
    await deliver(message, me.id, peer_id, text)
    return message
