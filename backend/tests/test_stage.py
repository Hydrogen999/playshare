from types import SimpleNamespace as N

import pytest

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

import app.main  # noqa: F401
from app.database import Base
from app.models.user import User
from app.services import stage


def test_stage_limit_permissions_and_battle(monkeypatch):
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    calls = []
    monkeypatch.setattr(stage, "allow_video", lambda room, u, ok: calls.append((u, ok)))
    monkeypatch.setattr(stage, "frozen", lambda u, db: False)
    s, host = N(id="s1", host_id="h", room="r"), N(id="h")
    with Session(engine) as db:
        for i in range(10):
            stage.act(db, N(id=f"g{i}"), s, "request")
        for i in range(9):
            stage.act(db, host, s, "accept", f"g{i}")
        for bad in [(host, "accept", "g9"), (N(id="g9"), "remove", "g0"), (N(id="g1"), "battle", None)]:
            try:
                stage.act(db, bad[0], s, bad[1], bad[2])
                raise AssertionError(bad)
            except ValueError:
                pass
        stage.act(db, host, s, "battle", teams=True)
        out = stage.state(db, host, s)
        assert len(out["people"]) == 10 and out["seconds_left"] > 290
        stage.act(db, host, s, "remove", "g0")
        assert calls[-1] == ("g0", False) and not stage.on_stage(s, "g0")


def test_only_the_host_can_allow_clips():
    s, host = N(id="s2", host_id="h", room="r"), N(id="h")
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        assert stage.state(db, host, s)["clips"] is False
        with pytest.raises(ValueError):
            stage.act(db, N(id="v"), s, "clips_on")
        stage.act(db, host, s, "clips_on")
        assert stage.state(db, N(id="v"), s)["clips"] is True
