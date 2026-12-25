from types import SimpleNamespace as N

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

import app.main  # noqa: F401
from app.database import Base
from app.models.user import User
from app.routers import admin_money as adm, battles
from app.services import ledger, ops


def test_only_two_countries_and_prize_paid_once(monkeypatch):
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    monkeypatch.setattr(ops, "SessionLocal", lambda: Session(engine))
    where = {"ng": "NG", "gh": "GH"}
    monkeypatch.setattr(battles, "countries", lambda db, ids: where)
    monkeypatch.setattr("app.services.access.countries", lambda db, ids: where)
    monkeypatch.setattr(adm, "_tell", lambda *a: None)
    paid = []
    monkeypatch.setattr(ledger, "grant_tokens", lambda db, u, c, **k: paid.append((u, c)))
    ctx = N(require_fresh=lambda: None)
    with Session(engine) as db:
        for i in where:
            db.add(User(id=i, username=i, email=f"{i}@x.test", password_hash="x"))
        db.commit()
        adm.create_battle({"a": "ng", "b": "us", "coins": "10000"}, ctx, db)
        me = lambda i: db.get(User, i)
        b = battles.mine(me("ng"), db)[0]["id"]
        assert battles.mine(me("gh"), db) == []
        with pytest.raises(HTTPException):
            battles.register(b, me("gh"), db)
        battles.register(b, me("ng"), db)
        adm.battle_player(b, "pick", "ng", ctx, db)
        adm.battle_player(b, "winner", "ng", ctx, db)
        with pytest.raises(HTTPException):
            adm.battle_player(b, "winner", "ng", ctx, db)
        assert paid == [("ng", 10000)]


def test_results_come_from_games_played_after_picking():
    from datetime import datetime, timedelta, timezone
    from app.models.battle import BattlePick
    from app.models.word import WordMatch
    from app.services.battle_results import results
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    now = datetime.now(timezone.utc)
    with Session(engine) as db:
        for u in ("a", "b"):
            db.add(BattlePick(battle_id="x", user_id=u, at=now - timedelta(hours=1)))
        for hours, winner in ((2, "b"), (0, "a")):       # the older game must not count
            t = now - timedelta(hours=hours)
            db.add(WordMatch(mode="invite", status="finished", player1_id="a", player2_id="b",
                             winner_id=winner, created_at=t, finished_at=now))
        db.commit()
        out = results(db, N(id="x", game="word battle"), {"a": "ada", "b": "bo"})
        assert out == ["@ada v @bo: @ada won"]


def test_watching_a_chess_battle(monkeypatch):
    from app.models.battle import BattleEntry, CountryBattle
    from app.models.match import Match
    monkeypatch.setattr(battles, "countries", lambda db, ids: {"a": "NG", "b": "GH", "c": "US"})
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        for u in "abc":
            db.add(User(id=u, username=u, email=f"{u}@x.test", password_hash="x"))
        db.add(CountryBattle(id="x", title="t", game="chess", country_a="NG", country_b="GH", coins=1))
        for u in "ab":
            db.add(BattleEntry(battle_id="x", user_id=u, country="NG", picked=True))
        db.add(Match(room_id="r", game_slug="chess", status="playing", player_a="a", player_b="b", state_json='{"fen": "8/8/8/8/8/8/8/8 w", "moves": []}'))
        db.commit()
        assert battles.watch("x", db.get(User, "a"), db)["games"][0]["fen"].startswith("8/")
        with pytest.raises(HTTPException):
            battles.watch("x", db.get(User, "c"), db)
