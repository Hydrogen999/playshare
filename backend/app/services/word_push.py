"""Pushes the new game state to both players over their live connection.

Services run in worker threads; the websocket hub lives on the server's event
loop. `notify` builds each player's private view in the calling thread (so the
secret word is only ever put in the creator's copy) and hands the sending to
the loop.
"""

from __future__ import annotations

import asyncio
import logging

log = logging.getLogger(__name__)
_loop: asyncio.AbstractEventLoop | None = None


def set_loop(loop: asyncio.AbstractEventLoop) -> None:
    global _loop
    _loop = loop


def _send(user_id: str, payload: dict) -> None:
    if _loop is None:
        return
    from app.ws.dm import dm_hub
    asyncio.run_coroutine_threadsafe(dm_hub.send_to_user(user_id, payload), _loop)


def notify(match_id: str) -> None:
    """Tell both players the match changed (they receive their own private view)."""
    try:
        from app.database import SessionLocal
        from app.models.word import WordMatch
        from app.services import word as svc
        with SessionLocal() as db:
            m = db.get(WordMatch, match_id)
            if not m:
                return
            for uid in (m.player1_id, m.player2_id):
                if uid:
                    _send(uid, {"type": "word:state", "match": svc.view(db, m, uid)})
    except Exception:
        log.exception("word push failed")


def send_event(user_id: str, payload: dict) -> None:
    _send(user_id, payload)
