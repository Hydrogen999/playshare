from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.database import get_db
from app.deps import get_current_user
from app.models.user import User
from app.services import call_log
from app.services.ice import build_ice_servers, turn_configured

router = APIRouter(prefix="/api/v1/calls", tags=["calls"])


@router.get("/ice")
def ice_servers(me: User = Depends(get_current_user)):
    """STUN/TURN servers for a call. TURN credentials are created per user and expire."""
    return {"ice_servers": build_ice_servers(me.id), "turn": turn_configured()}


@router.get("/history")
def history(
    limit: int = Query(50, ge=1, le=100),
    me: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Your recent calls (incoming, outgoing, missed), newest first."""
    return {"calls": call_log.history(db, me.id, limit)}


class RejectIn(BaseModel):
    target_id: str
    call_type: str | None = None


@router.post("/reject")
async def reject(data: RejectIn, me: User = Depends(get_current_user)):
    """Decline a call from the lock screen (the app may not be open, so there is
    no websocket yet). Same effect as sending call:reject over the socket."""
    from app.ws.dm import handle_call

    await handle_call(me.id, {
        "type": "call:reject",
        "target_id": data.target_id,
        "call_type": data.call_type if data.call_type in ("audio", "video") else "audio",
    })
    return {"ok": True}
