"""Access tokens for LiveKit (the live video service). A token is a signed pass for one room."""

import time

import jwt

from app.config import settings


def configured() -> bool:
    return bool(settings.LIVEKIT_URL and settings.LIVEKIT_API_KEY and settings.LIVEKIT_API_SECRET)


def make_token(identity: str, name: str, room: str, can_publish: bool, ttl_seconds: int = 6 * 3600) -> str:
    now = int(time.time())
    claims = {
        "iss": settings.LIVEKIT_API_KEY, "sub": identity, "name": name, "nbf": now - 10, "exp": now + ttl_seconds,
        "video": {"room": room, "roomJoin": True, "canPublish": can_publish, "canSubscribe": True, "canPublishData": can_publish},
    }
    return jwt.encode(claims, settings.LIVEKIT_API_SECRET, algorithm="HS256")
