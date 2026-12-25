"""Guests on a live (host + 9) and gift battles. Held in memory, like the viewer list: one server process."""
import time
from datetime import datetime, timezone

import httpx
import jwt

from app.config import settings
from app.models.monetize import GiftSend
from app.models.user import User
from app.services.restrict import frozen

MAX_PEOPLE = 10
STAGES: dict[str, dict] = {}


def _stage(s):
    return STAGES.setdefault(s.id, {"guests": [], "requests": [], "battle": None, "clips": False})


def on_stage(s, user_id):
    return user_id == s.host_id or user_id in _stage(s)["guests"]


def allow_video(room, user_id, allowed):
    """Tell LiveKit who may publish, so a removed guest cannot come back with an old token."""
    now = int(time.time())
    token = jwt.encode({"iss": settings.LIVEKIT_API_KEY, "nbf": now - 10, "exp": now + 60,
                        "video": {"roomAdmin": True, "room": room}}, settings.LIVEKIT_API_SECRET, algorithm="HS256")
    url = settings.LIVEKIT_URL.replace("wss://", "https://").replace("ws://", "http://")
    httpx.post(f"{url}/twirp/livekit.RoomService/UpdateParticipant", timeout=10, headers={"Authorization": f"Bearer {token}"},
               json={"room": room, "identity": user_id,
                     "permission": {"canPublish": allowed, "canPublishData": allowed, "canSubscribe": True}}).raise_for_status()


def act(db, me, s, action, user_id=None, minutes=5, teams=False):
    st, host = _stage(s), me.id == s.host_id
    if action == "request" and not host:
        if not frozen(me, db) and me.id not in st["guests"] + st["requests"] and len(st["requests"]) < 50:
            st["requests"].append(me.id)
    elif action == "accept" and host and user_id in st["requests"]:
        if len(st["guests"]) >= MAX_PEOPLE - 1:
            raise ValueError("The stage is full (10 people).")
        allow_video(s.room, user_id, True)
        st["requests"].remove(user_id)
        st["guests"].append(user_id)
    elif action == "remove" and (host or user_id == me.id):
        if user_id in st["guests"]:
            allow_video(s.room, user_id, False)
            st["guests"].remove(user_id)
        if user_id in st["requests"]:
            st["requests"].remove(user_id)
    elif action in ("clips_on", "clips_off") and host:     # off until the host says yes
        st["clips"] = action == "clips_on"
    elif action == "battle" and host:
        if not st["guests"]:
            raise ValueError("Add a guest before starting a battle.")
        start = time.time()
        st["battle"] = {"start": start, "end": start + 60 * min(max(minutes, 1), 30),
                        "people": [s.host_id] + st["guests"], "teams": teams and len(st["guests"]) >= 3}
    else:
        raise ValueError("You cannot do that.")


def state(db, me, s):
    st, b = _stage(s), _stage(s)["battle"]
    people = [s.host_id] + st["guests"]
    score = dict.fromkeys(people, 0)
    if b:
        at = lambda t: datetime.fromtimestamp(t, timezone.utc)
        for g in db.query(GiftSend).filter(GiftSend.stream_id == s.id, GiftSend.created_at >= at(b["start"]),
                                           GiftSend.created_at <= at(b["end"])):
            if g.receiver_id in b["people"] and g.receiver_id in score:
                score[g.receiver_id] += g.value_cents
    names = dict(db.query(User.id, User.username).filter(User.id.in_(people + st["requests"])).all())
    team = lambda u: b["people"].index(u) % 2 if b and b["teams"] and u in b["people"] else None
    return {"people": [{"id": u, "name": names.get(u, "?"), "score": score[u], "team": team(u)} for u in people],
            "requests": [{"id": u, "name": names.get(u, "?")} for u in st["requests"]] if me.id == s.host_id else [],
            "me": "host" if me.id == s.host_id else "guest" if me.id in st["guests"] else
                  "waiting" if me.id in st["requests"] else "viewer",
            "clips": st["clips"],
            "seconds_left": max(0, int(b["end"] - time.time())) if b else None}
