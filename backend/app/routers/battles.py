"""Weekly country battles. Only people connecting from the two countries see them."""
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.database import get_db
from app.deps import get_current_user
from app.models.battle import BattleEntry, CountryBattle
from app.models.user import User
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
