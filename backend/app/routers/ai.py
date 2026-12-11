from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import and_, or_
from sqlalchemy.orm import Session

from app.config import settings
from app.database import get_db
from app.deps import get_current_user
from app.models.social import DirectMessage
from app.models.user import User
from app.services import ai_suggest
from app.services.premium import is_premium
from app.services.ratelimit import hit
from app.services.safety import is_blocked

router = APIRouter(prefix="/api/v1/ai", tags=["ai"])


class SuggestIn(BaseModel):
    peer_id: str


@router.post("/chat-suggestions")
def chat_suggestions(data: SuggestIn, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """3 ideas for what to type next, based on the last few messages with this person.
    Premium only (checked here on the server, not just in the app)."""
    if not is_premium(db, me.id):
        raise HTTPException(403, "AI reply hints are a Premium feature.")
    if data.peer_id == me.id:
        raise HTTPException(400, "Pick a chat with another person.")
    if not db.get(User, data.peer_id):
        raise HTTPException(404, "User not found")
    if is_blocked(db, me.id, data.peer_id):
        raise HTTPException(403, "You can't interact with this user.")
    if not (hit(f"ai:{me.id}", 40, 3600) and hit(f"aiburst:{me.id}", 4, 30)):
        raise HTTPException(429, "Slow down a little. Try again in a minute.")

    rows = (
        db.query(DirectMessage)
        .filter(
            or_(
                and_(DirectMessage.sender_id == me.id, DirectMessage.recipient_id == data.peer_id),
                and_(DirectMessage.sender_id == data.peer_id, DirectMessage.recipient_id == me.id),
            ),
            DirectMessage.group_id.is_(None),
            DirectMessage.deleted_at.is_(None),
        )
        .order_by(DirectMessage.created_at.desc())
        .limit(30)
        .all()
    )
    rows.reverse()
    # AI_MODE: "local" = free built-in helper only, "llm" = paid AI only,
    # "auto" (default) = paid AI when a key is set, otherwise the free helper.
    mode = (settings.AI_MODE or "auto").lower()
    use_llm = bool(settings.ANTHROPIC_API_KEY) and mode in ("auto", "llm")
    suggestions: list[str] = []
    engine = "local"
    if use_llm:
        try:
            suggestions = ai_suggest.suggest(
                rows, me.id, api_key=settings.ANTHROPIC_API_KEY, model=settings.AI_MODEL)
            engine = "ai"
        except ai_suggest.AiUnavailable:
            suggestions = []          # the paid service is down: fall back to the free helper
    if not suggestions:
        suggestions = ai_suggest.suggest_local(rows, me.id)
        engine = "local"
    if not suggestions:
        raise HTTPException(502, "Could not come up with ideas this time. Try again.")
    return {"suggestions": suggestions, "engine": engine}
