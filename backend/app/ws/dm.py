from app.models.social import ChatGroup
import asyncio
import json
import logging
import re
import time
from datetime import datetime, timezone

from sqlalchemy import select
from app.models.market import MarketDM
from app.models.social import ChatGroupMember, DirectMessage, Notification, MessageReaction
from sqlalchemy import func

import jwt
from fastapi import APIRouter, Query, WebSocket, WebSocketDisconnect, status

from app.database import SessionLocal
from app.models.token import TokenAccount, LedgerTransaction, LedgerEntry
from app.models.user import User, Profile
from app.security import decode_token
from app.models.social import Friendship
from app.services import call_log, fcm, ip_log
from app.services.token_guard import token_ok
from app.services.ratelimit import hit
from app.services.media import is_own_media_url
from app.services.safety import blocked_ids, is_friend, can_see, check_interaction, is_blocked, peek_safety
from app.services.userextra import extras
from sqlalchemy import or_

logger = logging.getLogger(__name__)
router = APIRouter()

MAX_FRAME_CHARS = 64 * 1024
MAX_CONTENT_LEN = 1000
MAX_URL_LEN = 2048

CALL_EVENTS = {"call:offer", "call:answer", "call:ringing", "call:ice-candidate", "call:end", "call:reject"}
CALL_FIELDS = (
    "type", "call_type", "call_id", "sdp", "candidate", "is_missed",
    "offer", "answer", "is_video",
)

PENDING_CALL_TTL = 45          # seconds a call stays "ringing" for a phone that is asleep
CALL_PAIR_TTL = 4 * 3600       # safety net: a call can never be tracked longer than this
RING_TIMEOUT = 45              # server gives up on an unanswered call (apps also time out at 30s)
RINGING_ACK_WAIT = 5           # callee app must say "call:ringing" within this, else we push-wake it
CALL_RECONNECT_GRACE = 25      # a call in progress survives a signalling drop this long
CALL_OFFERS_PER_MIN = 8        # anti-spam: calls one person can start per minute
CALL_OFFERS_PER_PAIR = 3       # ...and to the same person
MAX_BUFFERED_SIGNALS = 80      # offer + ICE kept for a phone that is still waking up


class DMHub:
    def __init__(self):
        self.active_connections: dict[str, set[WebSocket]] = {}
        # calls waiting for a sleeping phone: callee_id -> {"caller", "msgs", "expires"}
        self.pending_calls: dict[str, dict] = {}
        # calls ringing or in progress: frozenset({a, b}) -> state dict
        self.calls: dict[frozenset, dict] = {}

    def is_online(self, user_id) -> bool:
        return str(user_id) in self.active_connections

    async def connect(self, user_id: str, ws: WebSocket):
        await ws.accept()
        user_id = str(user_id)
        is_new = user_id not in self.active_connections
        self.active_connections.setdefault(user_id, set()).add(ws)

        await asyncio.to_thread(self._update_last_seen, user_id, datetime.now(timezone.utc))

        if is_new:
            await self._broadcast_presence(user_id, "online", None)
        # Tell this user which of their friends are online right now.
        await self._send_presence_snapshot(user_id)
        # A call that arrived while the phone was asleep: deliver it now.
        pend = self.pending_calls.pop(user_id, None)
        if pend and pend["expires"] > time.time():
            for m in pend["msgs"]:
                await self.send_to_user(user_id, m)

    def disconnect(self, user_id: str, ws: WebSocket):
        user_id = str(user_id)
        conns = self.active_connections.get(user_id)
        if conns is None:
            return
        conns.discard(ws)
        if not conns:
            del self.active_connections[user_id]
            asyncio.get_running_loop().create_task(gcall_drop(user_id))
            now = datetime.now(timezone.utc)
            asyncio.create_task(self._broadcast_presence(user_id, "offline", now))
            asyncio.create_task(asyncio.to_thread(self._update_last_seen, user_id, now))
            asyncio.create_task(self._drop_calls_of(user_id))

    # ------------------------------------------------------------------ calls
    def call_of(self, user_id: str):
        """The call this person is in (ringing or talking), or None."""
        for pair, c in self.calls.items():
            if user_id in pair:
                return pair, c
        return None

    def _forget(self, pair):
        """Stop tracking a call and cancel its timers. Returns the call state."""
        c = self.calls.pop(pair, None)
        if c is None:
            return None
        me = asyncio.current_task()
        for key in ("ring_task", "push_task"):
            task = c.get(key)
            if task is not None and task is not me and not task.done():
                task.cancel()
        pend = self.pending_calls.get(c["callee"])
        if pend and pend["caller"] == c["caller"]:
            self.pending_calls.pop(c["callee"], None)
        return c

    async def _log_end(self, c, status: str):
        if c and c.get("log_id"):
            await asyncio.to_thread(call_log.finish, c["log_id"], status)

    async def end_unanswered(self, pair, status: str = "missed"):
        """Nobody picked up (or someone vanished while it rang): close the call
        cleanly for BOTH people and leave a missed-call message in the chat."""
        c = self._forget(pair)
        if c is None:
            return
        caller, callee = c["caller"], c["callee"]
        ctype = "video" if c["is_video"] else "audio"
        try:
            out = await asyncio.to_thread(_save_missed_call, caller, callee, ctype)
            await self.send_to_users([caller, callee], out)
        except Exception:
            logger.exception("DB error saving missed call")
        await self.send_to_user(caller, {"type": "call:end", "sender_id": callee, "is_missed": True, "call_type": ctype})
        await self.send_to_user(callee, {"type": "call:end", "sender_id": caller, "is_missed": True, "call_type": ctype})
        if not self.is_online(callee):
            asyncio.create_task(asyncio.to_thread(_push_call_end, callee))
        await self._log_end(c, status)

    async def end_answered(self, pair, gone_id: str):
        """A call in progress lost one side for good: tell the other side."""
        c = self._forget(pair)
        if c is None:
            return
        other = c["callee"] if gone_id == c["caller"] else c["caller"]
        await self.send_to_user(other, {"type": "call:end", "sender_id": gone_id})
        await self._log_end(c, "completed")

    async def _drop_calls_of(self, user_id: str):
        """This person's connection vanished.

        * Ringing, and they are the one being called: the phone is probably just
          going to sleep. Keep the call, hold the offer, and wake it with a push.
        * Ringing, anything else: end it properly (missed call for both).
        * In progress: the audio/video does not use this socket, so a short
          signal drop must not kill the call. Wait a moment before ending it.
        """
        talking = []
        for pair, c in [(p, c) for p, c in self.calls.items() if user_id in p]:
            if c["answered_at"] is not None:
                talking.append(pair)
                continue
            if user_id == c["callee"] and fcm.enabled() and time.time() - c["started"] < RING_TIMEOUT:
                self.pending_calls[user_id] = {
                    "caller": c["caller"], "msgs": c["to_callee"], "expires": c["started"] + RING_TIMEOUT}
                if not c["pushed"]:
                    c["pushed"] = True
                    asyncio.create_task(asyncio.to_thread(_push_call, c["caller"], user_id, c["is_video"]))
                continue
            await self.end_unanswered(pair)
        if talking:
            await asyncio.sleep(CALL_RECONNECT_GRACE)
            if user_id in self.active_connections:
                return                      # they came back, the call goes on
            for pair in talking:
                if pair in self.calls:
                    await self.end_answered(pair, user_id)

    def _update_last_seen(self, user_id, dt):
        with SessionLocal() as db:
            prof = db.get(Profile, user_id)      # last_seen lives on Profile, not User
            if prof:
                prof.last_seen = dt
                db.commit()

    def _friend_ids(self, user_id: str) -> list[str]:
        with SessionLocal() as db:
            rows = db.query(Friendship).filter(
                Friendship.status == "accepted",
                or_(Friendship.requester_id == user_id, Friendship.addressee_id == user_id)).all()
            return [r.addressee_id if r.requester_id == user_id else r.requester_id for r in rows]

    def _presence_rules(self, user_id: str) -> tuple[bool, bool]:
        with SessionLocal() as db:
            s = peek_safety(db, user_id)
            return s["online_status"] == "friends", s["last_seen"] == "friends"

    async def _broadcast_presence(self, user_id, status, last_seen):
        """Only the user's friends see online/offline, and only if the user allows it."""
        show_online, show_seen = await asyncio.to_thread(self._presence_rules, str(user_id))
        if not show_online:
            return
        friends = await asyncio.to_thread(self._friend_ids, str(user_id))
        payload = {
            "type": "presence:update",
            "user_id": str(user_id),
            "status": status,
            "last_seen": last_seen.isoformat() if (last_seen and show_seen) else None,
        }
        targets = [f for f in friends if f in self.active_connections]
        if targets:
            await asyncio.gather(*(self.send_to_user(uid, payload) for uid in targets))

    def _visible_online(self, user_id: str) -> list[str]:
        out = []
        for f in self._friend_ids(user_id):
            if f in self.active_connections and self._presence_rules(f)[0]:
                out.append(f)
        return out

    async def _send_presence_snapshot(self, user_id: str):
        try:
            ids = await asyncio.to_thread(self._visible_online, user_id)
        except Exception:
            return
        for f in ids:
            await self.send_to_user(user_id, {"type": "presence:update", "user_id": f, "status": "online", "last_seen": None})

    async def send_to_user(self, user_id, message: dict):
        user_id = str(user_id)
        conns = self.active_connections.get(user_id)
        if not conns:
            return
        payload = json.dumps(message)
        dead = []
        for ws in list(conns):
            try:
                await ws.send_text(payload)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self.disconnect(user_id, ws)

    async def send_to_users(self, user_ids, message: dict):
        await asyncio.gather(*(self.send_to_user(uid, message) for uid in set(map(str, user_ids))))

dm_hub = DMHub()

def _dm_payload(mm: DirectMessage, db=None) -> dict:
    # 🟢 NEW: If deleted, hide the content
    is_deleted = mm.deleted_at is not None
    payload = {
        "type": "dm:new",
        "id": mm.id,
        "sender_id": mm.sender_id,
        "recipient_id": mm.recipient_id,
        "content": "This message was deleted" if is_deleted else mm.content,
        "media_url": None if is_deleted else mm.media_url,
        "reply_to_id": getattr(mm, "reply_to_id", None),
        "created_at": mm.created_at.isoformat(),
        "is_deleted": is_deleted,
    }
    if db and not is_deleted:
        reacts = db.query(MessageReaction).filter(MessageReaction.message_id == mm.id).all()
        payload["reactions"] = [{"user_id": r.user_id, "emoji": r.emoji} for r in reacts]
    return payload

def _save_dm(sender_id, target_id, content, media_url, reply_to_id) -> dict:
    with SessionLocal() as db:
        mm = DirectMessage(
            sender_id=sender_id,
            recipient_id=target_id,
            content=content,
            media_url=media_url,
            reply_to_id=reply_to_id,
        )
        db.add(mm)
        db.flush()

        db.add(
            Notification(
                user_id=target_id,
                type="dm",
                payload=json.dumps({
                    "from_id": sender_id,
                    "message_id": mm.id,
                    "preview": content[:60] if content else "📷 Media",
                }),
            )
        )
        db.commit()
        db.refresh(mm)
        return _dm_payload(mm)

def _save_group_message(sender_id, group_id, content, media_url):
    with SessionLocal() as db:
        members = db.query(ChatGroupMember.user_id).filter(ChatGroupMember.group_id == group_id).all()
        member_ids = [m[0] for m in members]
        if str(sender_id) not in {str(m) for m in member_ids}:
            return None, []
        from app.models.community import CommunityAdminsOnly, CommunityCoAdmin
        if db.get(CommunityAdminsOnly, group_id) and not db.get(CommunityCoAdmin, (group_id, str(sender_id))):
            group = db.get(ChatGroup, group_id)
            if not group or str(group.creator_id) != str(sender_id):
                return None, []

        mm = DirectMessage(
            sender_id=sender_id,
            group_id=group_id,
            content=content,
            media_url=media_url,
        )
        db.add(mm)
        db.commit()
        db.refresh(mm)
        # Members who blocked the sender (or were blocked by them) do not receive it live.
        hidden = blocked_ids(db, str(sender_id))
        member_ids = [m for m in member_ids if str(m) not in hidden]

        payload = {
            "type": "group:new",
            "id": mm.id,
            "sender_id": sender_id,
            "group_id": group_id,
            "content": mm.content,
            "media_url": mm.media_url,
            "created_at": mm.created_at.isoformat(),
            "is_deleted": False,
        }
        return payload, member_ids

def _mark_seen(reader_id, sender_id):
    with SessionLocal() as db:
        db.query(DirectMessage).filter(
            DirectMessage.sender_id == sender_id,
            DirectMessage.recipient_id == reader_id,
            ~DirectMessage.id.in_(select(MarketDM.message_id)),
            DirectMessage.read_at.is_(None),
        ).update({"read_at": func.now()}, synchronize_session=False)
        db.commit()

def _is_banned(user_id: str, iat=None) -> bool:
    """True when this person must not connect: banned, deleted, or the token was revoked."""
    try:
        with SessionLocal() as db:
            u = db.get(User, user_id)
            if u is None or bool(u.is_banned):
                return True                              # deleted accounts cannot connect either
            return not token_ok(db, user_id, iat)
    except Exception:
        logger.exception("ban check failed")
        return False                                     # never lock everyone out because of a database hiccup


def _save_missed_call(caller_id, callee_id, call_type) -> dict:
    with SessionLocal() as db:
        mm = DirectMessage(
            sender_id=caller_id,
            recipient_id=callee_id,
            content=f"Missed {call_type} call",
        )
        db.add(mm)
        db.commit()
        db.refresh(mm)
        return _dm_payload(mm)

def _save_challenge(sender_id, target_id, content, game_slug, room_code) -> dict:
    with SessionLocal() as db:
        mm = DirectMessage(
            sender_id=sender_id,
            recipient_id=target_id,
            content=content,
            media_url=f"challenge:{game_slug}:{room_code}"
        )
        db.add(mm)
        db.commit()
        db.refresh(mm)
        return _dm_payload(mm)

def _save_gift_and_transfer(sender_id, target_id, amount) -> dict:
    with SessionLocal() as db:
        try:
            sender_acc = db.query(TokenAccount).filter(TokenAccount.user_id == sender_id).with_for_update().first()
            target_acc = db.query(TokenAccount).filter(TokenAccount.user_id == target_id).with_for_update().first()
            
            if not sender_acc or not target_acc or sender_acc.balance < amount:
                return {"ok": False, "error": "Insufficient balance"}

            sender_acc.balance -= amount
            target_acc.balance += amount
            
            sender_prof = db.query(Profile).filter(Profile.user_id == sender_id).first()
            target_prof = db.query(Profile).filter(Profile.user_id == target_id).first()
            if sender_prof: sender_prof.tokens_cached -= amount
            if target_prof: target_prof.tokens_cached += amount

            tx = LedgerTransaction(type="gift", notes=f"Gift from {sender_id} to {target_id}")
            db.add(tx)
            db.flush()
            
            db.add(LedgerEntry(transaction_id=tx.id, account_id=sender_id, delta=-amount, balance_after=sender_acc.balance))
            db.add(LedgerEntry(transaction_id=tx.id, account_id=target_id, delta=amount, balance_after=target_acc.balance))

            mm = DirectMessage(
                sender_id=sender_id,
                recipient_id=target_id,
                content=f"Sent a gift of {amount} PlayCoins",
                media_url=f"gift:{amount}"
            )
            db.add(mm)

            db.add(Notification(
                user_id=target_id,
                type="gift",
                payload=json.dumps({
                    "from_id": sender_id,
                    "amount": amount,
                    "message": f"{sender_id} gifted you {amount} PlayCoins!"
                })
            ))
            
            db.commit()
            db.refresh(mm)

            return {
                "ok": True,
                "message": _dm_payload(mm),
                "new_sender_balance": sender_acc.balance,
                "new_target_balance": target_acc.balance
            }
        except Exception as e:
            db.rollback()
            logger.exception("Gift transfer failed")
            return {"ok": False, "error": "Transaction failed"}

def _clean_text(value) -> str:
    return value.strip()[:MAX_CONTENT_LEN] if isinstance(value, str) else ""

def _clean_url(value):
    """Chat media may only point at files WE stored. This also stops anyone from
    faking special messages such as "gift:1000" or "challenge:..." by hand."""
    return value if is_own_media_url(value) else None


_SLUG = re.compile(r"^[a-z0-9_\-]{1,32}$")
_CODE = re.compile(r"^[A-Za-z0-9_\-]{1,16}$")


def _deny(user_id, reason: str):
    return dm_hub.send_to_user(user_id, {"type": "dm:error", "error": reason})


def _check(actor, target, kind):
    with SessionLocal() as db:
        if not db.get(User, target):
            return "User not found."
        return check_interaction(db, actor, target, kind)

def _is_blocked_pair(a, b):
    with SessionLocal() as db:
        return is_blocked(db, a, b)


async def handle_typing(user_id, msg):
    target_id = msg.get("target_id")
    if not isinstance(target_id, str) or not dm_hub.is_online(target_id):
        return
    if await asyncio.to_thread(_is_blocked_pair, user_id, target_id):
        return
    await dm_hub.send_to_user(
        target_id,
        {"type": "dm:typing", "sender_id": user_id, "is_typing": bool(msg.get("is_typing", False))},
    )

async def handle_group_send(user_id, msg):
    group_id = msg.get("group_id")
    content = _clean_text(msg.get("content"))
    media_url = _clean_url(msg.get("media_url"))
    if not isinstance(group_id, str) or (not content and not media_url):
        return
    if msg.get("media_url") and not media_url:
        await _deny(user_id, "That attachment is not allowed.")
        return

    try:
        out_msg, member_ids = await asyncio.to_thread(
            _save_group_message, user_id, group_id, content, media_url
        )
    except Exception:
        logger.exception("DB error in group:send")
        return

    if out_msg is None:
        return

    await dm_hub.send_to_users(member_ids, out_msg)

    from app.services import group_push
    away = [u for u in member_ids if not dm_hub.is_online(str(u))]
    if away:
        asyncio.create_task(asyncio.to_thread(
            group_push.notify, str(user_id), str(group_id), str(content or ""), away))

def _valid_reply(reply_to_id, a, b):
    if not isinstance(reply_to_id, str):
        return None
    with SessionLocal() as db:
        m = db.get(DirectMessage, reply_to_id)
        if m and {m.sender_id, m.recipient_id} == {a, b}:
            return reply_to_id
    return None


def _push_dm(sender_id, target_id, content, media_url):
    """Notify a phone that has no live connection (app closed)."""
    with SessionLocal() as db:
        u = db.get(User, sender_id)
        if not u:
            return
        ex = extras(db, [sender_id])[sender_id]
        avatar = u.profile.avatar_id if u.profile else "fox"
        name = u.username
    preview = content[:80] if content else "Sent you a photo or voice note"
    fcm.send_to_user(target_id, {"type": "dm", "sender_id": sender_id, "sender_name": name,
                                 "avatar_id": avatar, "avatar_url": ex["avatar_url"] or ""},
                     title=name, body=preview, kind="dm")


async def handle_dm_send(user_id, msg):
    target_id = msg.get("target_id")
    content = _clean_text(msg.get("content"))
    media_url = _clean_url(msg.get("media_url"))
    if not isinstance(target_id, str) or (not content and not media_url):
        return
    if msg.get("media_url") and not media_url:
        await _deny(user_id, "That attachment is not allowed.")
        return
    reason = await asyncio.to_thread(_check, user_id, target_id, "message")
    if reason:
        await _deny(user_id, reason)
        return
    reply_to_id = await asyncio.to_thread(_valid_reply, msg.get("reply_to_id"), user_id, target_id)

    try:
        out_msg = await asyncio.to_thread(_save_dm, user_id, target_id, content, media_url, reply_to_id)
    except Exception:
        logger.exception("DB error in dm:send")
        return

    await dm_hub.send_to_users([target_id, user_id], out_msg)
    if not dm_hub.is_online(target_id):
        asyncio.create_task(asyncio.to_thread(_push_dm, user_id, target_id, content, media_url))

async def handle_dm_seen(user_id, msg):
    target_id = msg.get("target_id")
    if not target_id:
        return
    try:
        await asyncio.to_thread(_mark_seen, user_id, target_id)
    except Exception:
        logger.exception("DB error in dm:seen")
        return
    await dm_hub.send_to_user(target_id, {"type": "dm:seen", "reader_id": user_id})

def _push_call(caller_id, target_id, is_video):
    with SessionLocal() as db:
        u = db.get(User, caller_id)
        name = u.username if u else "Someone"
    fcm.send_to_user(target_id, {"type": "call", "caller_id": caller_id, "caller_name": name,
                                 "is_video": "1" if is_video else "0"}, kind="call", high_priority=True)


def _push_call_end(target_id):
    fcm.send_to_user(target_id, {"type": "call_end"}, kind="call", high_priority=True)


def _unavailable(caller_id, callee_id, reason: str):
    return dm_hub.send_to_user(caller_id, {"type": "call:unavailable", "sender_id": callee_id, "reason": reason})


async def _ring_timeout(pair, state):
    """Backup timer: if the caller's app dies, the call still ends and is logged as missed."""
    try:
        await asyncio.sleep(RING_TIMEOUT)
    except asyncio.CancelledError:
        return
    if dm_hub.calls.get(pair) is state and state["answered_at"] is None:
        await dm_hub.end_unanswered(pair)


async def _push_if_no_ack(pair, state):
    """The callee looked online but never said \"ringing\": the connection is probably
    dead (phone asleep). Wake it with a high-priority push so the call is not lost."""
    try:
        await asyncio.sleep(RINGING_ACK_WAIT)
    except asyncio.CancelledError:
        return
    if dm_hub.calls.get(pair) is state and not state["ack"] and state["answered_at"] is None and not state["pushed"]:
        state["pushed"] = True
        await asyncio.to_thread(_push_call, state["caller"], state["callee"], state["is_video"])


async def _handle_offer(user_id, target_id, pair, msg, relay, now):
    is_video = bool(msg.get("is_video"))

    mine = dm_hub.call_of(user_id)
    if mine is not None and mine[0] != pair:
        await _unavailable(user_id, target_id, "You are already on a call.")
        return
    old = dm_hub.calls.get(pair)
    if old is not None:
        if old["answered_at"] is not None:
            return                          # already talking: ignore a duplicate offer
        dm_hub._forget(pair)                # a retry of a call that was still ringing
        await dm_hub._log_end(old, "failed")

    if not (hit(f"call:{user_id}", CALL_OFFERS_PER_MIN, 60) and hit(f"call:{user_id}:{target_id}", CALL_OFFERS_PER_PAIR, 60)):
        await _unavailable(user_id, target_id, "Too many calls. Please wait a minute and try again.")
        return

    reason = await asyncio.to_thread(_check, user_id, target_id, "call")
    if reason:
        await _unavailable(user_id, target_id, reason)
        return

    ctype = "video" if is_video else "audio"
    if dm_hub.call_of(target_id) is not None:
        # They are on another call: do not ring them. They still get a missed-call note.
        await _unavailable(user_id, target_id, "busy")
        await asyncio.to_thread(call_log.record, user_id, target_id, is_video, "busy")
        try:
            out = await asyncio.to_thread(_save_missed_call, user_id, target_id, ctype)
            await dm_hub.send_to_users([user_id, target_id], out)
        except Exception:
            logger.exception("DB error saving missed call")
        return

    online = dm_hub.is_online(target_id)
    if not online and not fcm.enabled():
        await _unavailable(user_id, target_id, "offline")
        await asyncio.to_thread(call_log.record, user_id, target_id, is_video, "unavailable")
        try:
            out = await asyncio.to_thread(_save_missed_call, user_id, target_id, ctype)
            await dm_hub.send_to_users([user_id], out)
        except Exception:
            logger.exception("DB error saving missed call")
        return

    log_id = await asyncio.to_thread(call_log.start, user_id, target_id, is_video)
    state = {
        "caller": user_id, "callee": target_id, "started": now, "answered_at": None,
        "is_video": is_video, "log_id": log_id, "ack": False, "pushed": False,
        "to_callee": [relay], "ring_task": None, "push_task": None,
    }
    dm_hub.calls[pair] = state
    state["ring_task"] = asyncio.create_task(_ring_timeout(pair, state))

    if online:
        await dm_hub.send_to_user(target_id, relay)
        if fcm.enabled():
            state["push_task"] = asyncio.create_task(_push_if_no_ack(pair, state))
        return
    # The callee's phone is asleep or the app is closed: wake it with a push.
    dm_hub.pending_calls[target_id] = {"caller": user_id, "msgs": state["to_callee"], "expires": now + PENDING_CALL_TTL}
    state["pushed"] = True
    asyncio.create_task(asyncio.to_thread(_push_call, user_id, target_id, is_video))


async def handle_call(user_id, msg):
    mtype = msg["type"]
    target_id = msg.get("target_id")
    if not isinstance(target_id, str) or target_id == user_id:
        return
    pair = frozenset((user_id, target_id))
    now = time.time()
    # Safety net: forget calls that somehow outlived everything else.
    for p in [p for p, c in dm_hub.calls.items() if now - c["started"] > CALL_PAIR_TTL]:
        c = dm_hub._forget(p)
        await dm_hub._log_end(c, "failed")

    relay = {k: msg[k] for k in CALL_FIELDS if k in msg}
    relay["sender_id"] = user_id

    if mtype == "call:offer":
        await _handle_offer(user_id, target_id, pair, msg, relay, now)
        return

    # Everything else only flows inside a call that was set up properly.
    c = dm_hub.calls.get(pair)
    if c is None:
        return

    if mtype == "call:ringing":
        # The callee's app confirms it is really ringing. Tell the caller too.
        if user_id == c["callee"] and not c["ack"]:
            c["ack"] = True
            task = c.get("push_task")
            if task is not None and not task.done():
                task.cancel()
            await dm_hub.send_to_user(c["caller"], relay)
        return

    if mtype == "call:answer":
        if user_id != c["callee"] or c["answered_at"] is not None:
            return
        c["answered_at"] = now
        for key in ("ring_task", "push_task"):
            task = c.get(key)
            if task is not None and not task.done():
                task.cancel()
        dm_hub.pending_calls.pop(c["callee"], None)
        asyncio.create_task(asyncio.to_thread(call_log.answered, c["log_id"]))
        await dm_hub.send_to_user(target_id, relay)
        return

    if mtype == "call:ice-candidate":
        if user_id == c["caller"] and c["answered_at"] is None:
            if len(c["to_callee"]) < MAX_BUFFERED_SIGNALS:
                c["to_callee"].append(relay)          # kept for a phone that is still waking up
            if not dm_hub.is_online(target_id):
                return
        await dm_hub.send_to_user(target_id, relay)
        return

    # call:end / call:reject
    answered = c["answered_at"] is not None
    call_type = msg.get("call_type") if msg.get("call_type") in ("audio", "video") else ("video" if c["is_video"] else "audio")
    if mtype == "call:reject":
        if user_id != c["callee"] or answered:
            return                                    # only the person being called can decline
        status = "declined"
        save_missed = True
    elif answered:
        status = "completed"
        save_missed = False
    elif user_id == c["caller"]:
        status = "missed"                             # caller hung up before anyone answered
        save_missed = True
    else:
        status = "failed"
        save_missed = False

    if save_missed:
        try:
            out_msg = await asyncio.to_thread(_save_missed_call, c["caller"], c["callee"], call_type)
            await dm_hub.send_to_users([c["caller"], c["callee"]], out_msg)
        except Exception:
            logger.exception("DB error saving missed call")

    dm_hub._forget(pair)
    await dm_hub._log_end(c, status)
    await dm_hub.send_to_user(target_id, relay)
    if not dm_hub.is_online(target_id):
        asyncio.create_task(asyncio.to_thread(_push_call_end, target_id))

async def handle_challenge(user_id, msg):
    target_id = msg.get("target_id")
    content = _clean_text(msg.get("content"))
    game_slug = msg.get("game_slug")
    room_code = msg.get("room_code")

    if not isinstance(target_id, str) or not content:
        return
    if not (isinstance(game_slug, str) and _SLUG.match(game_slug) and isinstance(room_code, str) and _CODE.match(room_code)):
        return
    reason = await asyncio.to_thread(_check, user_id, target_id, "message")
    if reason:
        await _deny(user_id, reason)
        return

    try:
        out_msg = await asyncio.to_thread(
            _save_challenge, user_id, target_id, content, game_slug, room_code
        )
    except Exception:
        logger.exception("DB error in dm:challenge")
        return

    await dm_hub.send_to_users([target_id, user_id], out_msg)

async def handle_gift(user_id, msg):
    target_id = msg.get("target_id")
    try:
        amount = int(msg.get("amount", 0))
    except (TypeError, ValueError):
        return

    if not isinstance(target_id, str) or amount <= 0:
        return
    reason = await asyncio.to_thread(_check, user_id, target_id, "message")
    if reason:
        await _deny(user_id, reason)
        return

    res = await asyncio.to_thread(_save_gift_and_transfer, user_id, target_id, amount)
    
    if res.get("ok"):
        out_msg = res["message"]
        await dm_hub.send_to_users([target_id, user_id], out_msg)
        await dm_hub.send_to_user(user_id, {"type": "balance:update", "new_balance": res["new_sender_balance"]})
        await dm_hub.send_to_user(target_id, {"type": "balance:update", "new_balance": res["new_target_balance"]})
    else:
        await dm_hub.send_to_user(user_id, {"type": "dm:error", "error": res.get("error", "Gift failed")})

def _save_reaction(msg_id, user_id, emoji) -> dict:
    with SessionLocal() as db:
        existing = db.query(MessageReaction).filter(
            MessageReaction.message_id == msg_id,
            MessageReaction.user_id == user_id
        ).first()

        msg = db.query(DirectMessage).filter(DirectMessage.id == msg_id).first()
        if not msg:
            return None
        if msg.group_id:
            if db.get(ChatGroupMember, (msg.group_id, user_id)) is None:
                return None
        elif user_id not in (msg.sender_id, msg.recipient_id) or is_blocked(db, msg.sender_id, msg.recipient_id):
            return None

        action = "add"
        if existing:
            if existing.emoji == emoji:
                db.delete(existing)
                action = "remove"
            else:
                existing.emoji = emoji
        else:
            db.add(MessageReaction(message_id=msg_id, user_id=user_id, emoji=emoji))
        
        db.commit()
        return {
            "type": "dm:reaction",
            "message_id": msg_id,
            "user_id": user_id,
            "emoji": emoji,
            "action": action,
            "sender_id": msg.sender_id,
            "recipient_id": msg.recipient_id,
            "group_id": msg.group_id,
        }

async def handle_react(user_id, msg):
    msg_id = msg.get("message_id")
    emoji = msg.get("emoji")
    if not msg_id or not emoji:
        return

    if not isinstance(msg_id, str) or not isinstance(emoji, str) or not (0 < len(emoji) <= 16):
        return
    res = await asyncio.to_thread(_save_reaction, msg_id, user_id, emoji)
    if res:
        if res.get("group_id"):
            with SessionLocal() as db:
                members = [m[0] for m in db.query(ChatGroupMember.user_id).filter(ChatGroupMember.group_id == res["group_id"]).all()]
            await dm_hub.send_to_users(members, res)
        else:
            await dm_hub.send_to_users([res["sender_id"], res["recipient_id"]], res)

def _delete_dm(msg_id, user_id) -> dict:
    with SessionLocal() as db:
        mm = db.query(DirectMessage).filter(DirectMessage.id == msg_id).first()
        if not mm or mm.sender_id != user_id:
            return None
        
        mm.deleted_at = datetime.now(timezone.utc)
        mm.content = "This message was deleted"
        mm.media_url = None
        
        db.commit()
        
        return {
            "type": "dm:deleted",
            "message_id": msg_id,
            "sender_id": mm.sender_id,
            "recipient_id": mm.recipient_id,
            "group_id": mm.group_id,
        }

async def handle_delete(user_id, msg):
    msg_id = msg.get("message_id")
    if not msg_id:
        return

    res = await asyncio.to_thread(_delete_dm, msg_id, user_id)
    if res:
        if res["group_id"]:
            with SessionLocal() as db:
                members = db.query(ChatGroupMember.user_id).filter(ChatGroupMember.group_id == res["group_id"]).all()
                member_ids = [m[0] for m in members]
            await dm_hub.send_to_users(member_ids, res)
        else:
            await dm_hub.send_to_users([res["sender_id"], res["recipient_id"]], res)


HANDLERS = {
    "dm:typing": handle_typing,
    "group:send": handle_group_send,
    "dm:send": handle_dm_send,
    "dm:seen": handle_dm_seen,
    "dm:challenge": handle_challenge,
    "dm:gift": handle_gift,
    "dm:react": handle_react,
    "dm:delete": handle_delete,
    **{event: handle_call for event in CALL_EVENTS},
}


# ---- group calls: phones send media to each other, this only passes the setup messages
GROUP_CALL_MAX = 6
group_calls: dict[str, set[str]] = {}


def _group_call_info(user_id, group_id):
    from app.models.community import Community
    with SessionLocal() as db:
        ids = [str(r.user_id) for r in db.query(ChatGroupMember).filter(ChatGroupMember.group_id == group_id)]
        if str(user_id) not in ids:
            return None
        names = {str(u.id): u.username for u in db.query(User).filter(User.id.in_(ids))}
        hidden = {str(x) for x in blocked_ids(db, str(user_id))}
        group = db.get(ChatGroup, group_id)
        return {"names": names, "group": group.name, "public": db.get(Community, group_id) is not None,
                "ring": [i for i in ids if i != str(user_id) and i not in hidden]}


async def handle_gcall_join(user_id, msg):
    user_id, gid = str(user_id), str(msg.get("group_id") or "")
    info = await asyncio.to_thread(_group_call_info, user_id, gid)
    if not info:
        return
    room = group_calls.setdefault(gid, set())
    if user_id not in room and len(room) >= GROUP_CALL_MAX:
        await dm_hub.send_to_user(user_id, {"type": "gcall:full", "group_id": gid})
        return
    first = not room
    others = [u for u in room if u != user_id]
    room.add(user_id)
    await dm_hub.send_to_user(user_id, {"type": "gcall:joined", "group_id": gid, "peers": [
        {"id": u, "name": info["names"].get(u, "Member")} for u in others]})
    for u in others:
        await dm_hub.send_to_user(u, {"type": "gcall:peer-joined", "group_id": gid, "id": user_id,
                                      "name": info["names"].get(user_id, "Member")})
    if not first or not hit(f"gcallring:{gid}", 1, 60):
        return
    caller = info["names"].get(user_id, "Someone")
    payload, members = await asyncio.to_thread(
        _save_group_message, user_id, gid, "\U0001F4DE Started a group call. Tap the call button to join.", None)
    for u in members:
        await dm_hub.send_to_user(str(u), payload)
    if info["public"]:
        return                      # never ring hundreds of strangers
    from app.services.group_push import muted_ids
    muted = await asyncio.to_thread(muted_ids, gid)
    for u in [x for x in info["ring"] if x not in muted]:
        await dm_hub.send_to_user(u, {"type": "gcall:ring", "group_id": gid, "name": info["group"],
                                      "caller": caller, "video": bool(msg.get("video"))})
        # Push even if they look online: the app may be in the background.
        asyncio.create_task(asyncio.to_thread(
            fcm.send_to_user, u, {"type": "group_call", "group_id": gid, "group_name": info["group"],
                                  "caller_name": caller, "is_video": "1" if msg.get("video") else "0"},
            kind="call", high_priority=True,
            ios_alert={"title": f"{caller} is calling {info['group']}", "body": "Open to join"}))


async def handle_gcall_signal(user_id, msg):
    gid, target = str(msg.get("group_id") or ""), str(msg.get("target_id") or "")
    room = group_calls.get(gid, set())
    if str(user_id) in room and target in room:
        await dm_hub.send_to_user(target, {"type": "gcall:signal", "group_id": gid,
                                           "sender_id": str(user_id), "signal": msg.get("signal")})


async def handle_gcall_leave(user_id, msg):
    user_id, gid = str(user_id), str(msg.get("group_id") or "")
    room = group_calls.get(gid)
    if not room or user_id not in room:
        return
    room.discard(user_id)
    for u in list(room):
        await dm_hub.send_to_user(u, {"type": "gcall:peer-left", "group_id": gid, "id": user_id})
    if not room:
        group_calls.pop(gid, None)
        info = await asyncio.to_thread(_group_call_info, user_id, gid)
        if info and not info["public"]:      # nobody left: stop phones ringing
            for u in info["ring"]:
                asyncio.create_task(asyncio.to_thread(
                    fcm.send_to_user, u, {"type": "group_call_end", "group_id": gid},
                    kind="call", high_priority=True))


async def gcall_drop(user_id):
    await asyncio.sleep(20)         # short network blips keep your place in the call
    if not dm_hub.is_online(user_id):
        for gid in list(group_calls):
            await handle_gcall_leave(user_id, {"group_id": gid})


HANDLERS.update({"gcall:join": handle_gcall_join, "gcall:signal": handle_gcall_signal,
                 "gcall:leave": handle_gcall_leave})


# ---- watch together: passes the host's place in the video to one friend
def _watch_name(user_id, target):
    with SessionLocal() as db:
        if not is_friend(db, user_id, target) or target in {str(x) for x in blocked_ids(db, user_id)}:
            return None
        return db.get(User, user_id).username


async def handle_watch(user_id, msg):
    user_id, target = str(user_id), str(msg.get("target_id") or "")
    name = await asyncio.to_thread(_watch_name, user_id, target)
    if not name:
        return
    out = {k: msg.get(k) for k in ("type", "reel_id", "position_ms", "playing", "emoji")}
    out.update(sender_id=user_id, name=name)
    await dm_hub.send_to_user(target, out)
    if out["type"] == "watch:invite" and hit(f"watchpush:{user_id}:{target}", 1, 120):
        asyncio.create_task(asyncio.to_thread(
            fcm.send_to_user, target, {"type": "watch_invite", "sender_id": user_id},
            title=f"{name} wants to watch reels with you", body="Open the app to join"))


HANDLERS.update({k: handle_watch for k in ("watch:invite", "watch:join", "watch:state", "watch:end", "watch:react")})


@router.websocket("/ws/dm")
async def dm_websocket(ws: WebSocket, token: str = Query(...)):
    try:
        payload = decode_token(token)
        user_id = payload.get("sub")
    except jwt.PyJWTError:
        user_id = None

    if not user_id:
        await ws.close(code=status.WS_1008_POLICY_VIOLATION)
        return

    # A banned account must not keep chatting or calling with an old login token.
    if await asyncio.to_thread(_is_banned, user_id, payload.get("iat")):
        await ws.close(code=status.WS_1008_POLICY_VIOLATION)
        return
    asyncio.create_task(asyncio.to_thread(ip_log.record_socket, user_id, ws, "connect"))

    await dm_hub.connect(user_id, ws)

    try:
        while True:
            raw = await ws.receive_text()
            if len(raw) > MAX_FRAME_CHARS:
                continue

            try:
                msg = json.loads(raw)
            except json.JSONDecodeError:
                continue
            if not isinstance(msg, dict):
                continue

            handler = HANDLERS.get(msg.get("type"))
            if handler is None:
                continue

            try:
                await handler(user_id, msg)
            except WebSocketDisconnect:
                raise
            except Exception:
                logger.exception("Unhandled error in %s", msg.get("type"))

    except WebSocketDisconnect:
        pass
    except Exception:
        logger.exception("WS error for user %s", user_id)
    finally:
        dm_hub.disconnect(user_id, ws)
