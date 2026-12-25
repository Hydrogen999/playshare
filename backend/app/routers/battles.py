"""Weekly country battles. Only people connecting from the two countries see them."""
import json
from types import SimpleNamespace

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.database import get_db
from app.deps import get_current_user
from app.models.battle import BattleEntry, CountryBattle
from app.models.match import Match
from app.models.user import User
from app.models.word import WordMatch
from app.services import monetize
from app.services.access import countries

router = APIRouter(prefix="/api/v1/battles", tags=["battles"])


@router.get("")
def mine(me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    c = countries(db, [me.id]).get(me.id, "")
    rows = db.query(CountryBattle).filter(CountryBattle.winner_id == "",
                                          (CountryBattle.country_a == c) | (CountryBattle.country_b == c)).all()
    out = []
    for b in rows:
        e = db.get(BattleEntry, (b.id, me.id))
        out.append({"id": b.id, "title": b.title, "game": b.game, "countries": [b.country_a, b.country_b],
                    "coins": b.coins, "registered": e is not None, "picked": bool(e and e.picked)})
    return out


@router.post("/{battle_id}/register")
def register(battle_id: str, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    b, c = db.get(CountryBattle, battle_id), countries(db, [me.id]).get(me.id, "")
    if not b or b.winner_id or c not in (b.country_a, b.country_b):
        raise HTTPException(404, "This battle is not open to you.")
    if not db.get(BattleEntry, (b.id, me.id)):
        db.add(BattleEntry(battle_id=b.id, user_id=me.id, country=c))
        db.commit()
    return {"ok": True}


def _open_battle(db, me, battle_id):
    b, c = db.get(CountryBattle, battle_id), countries(db, [me.id]).get(me.id, "")
    if not b or c not in (b.country_a, b.country_b):
        raise HTTPException(404, "This battle is not open to you.")
    picked = {e.user_id for e in db.query(BattleEntry).filter(BattleEntry.battle_id == b.id, BattleEntry.picked.is_(True))}
    return b, picked


@router.get("/{battle_id}/watch")
def watch(battle_id: str, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Live games between picked players. Spectators never receive the secret word."""
    b, picked = _open_battle(db, me, battle_id)
    names = dict(db.query(User.id, User.username).filter(User.id.in_(picked)).all())
    side = lambda u, info: {"id": u, "name": names.get(u, "?"), "info": info}
    games = []
    if "word" in b.game.lower():
        for m in db.query(WordMatch).filter(WordMatch.status == "active", WordMatch.player1_id.in_(picked), WordMatch.player2_id.in_(picked)):
            games.append({"fen": None, "note": f"Round {m.round_no}",
                          "players": [side(m.player1_id, f"{m.p1_score} points"), side(m.player2_id, f"{m.p2_score} points")]})
    else:
        for m in db.query(Match).filter(Match.game_slug == "chess", Match.status == "playing",
                                        Match.player_a.in_(picked), Match.player_b.in_(picked)):
            state = json.loads(m.state_json or "{}")
            games.append({"fen": state.get("fen"), "note": f"{len(state.get('moves', []))} moves",
                          "players": [side(m.player_a, "White"), side(m.player_b, "Black")]})
    return {"title": b.title, "games": games}


@router.post("/{battle_id}/gift")
def gift_player(battle_id: str, data: dict, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    b, picked = _open_battle(db, me, battle_id)
    player = str(data.get("player_id"))
    if b.winner_id or player not in picked:
        raise HTTPException(404, "That player is not in this battle.")
    target = SimpleNamespace(id=b.id, host_id=player, ended_at=None, gifts_cents=0, creator_cents=0)
    try:
        monetize.send(db, me, target, str(data.get("gift_id")), 1)
    except monetize.MoneyError as e:
        raise HTTPException(e.status_code, e.message)
    return {"ok": True}
