from types import SimpleNamespace as N

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

import app.main  # noqa: F401
from app.database import Base
from app.models.user import User
from app.routers import relays


def test_ten_parts_one_each(monkeypatch):
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    monkeypatch.setattr(relays, "probe_bytes", lambda d: None)
    monkeypatch.setattr(relays, "save_media", lambda *a, **k: "/m/x")
    monkeypatch.setattr(relays.sounds, "resolve", lambda *a: {"media_url": "/m/s"})
    clip = lambda: N(file=N(read=lambda n: b"v"), filename="a.mp4")
    with Session(engine) as db:
        for i in range(11):
            db.add(User(id=f"u{i}", username=f"u{i}", email=f"u{i}@x.test", password_hash="x"))
        db.commit()
        me = lambda i: db.get(User, f"u{i}")
        relays.add_part(clip(), "", "sound:1", me(0), db)
        rid = relays.relays(me(0), db)[0]["id"]
        for i in range(1, 10):
            relays.add_part(clip(), rid, "", me(i), db)
        for who in (10, 3):
            with pytest.raises(HTTPException):
                relays.add_part(clip(), rid, "", me(who), db)
        out = relays.relays(me(0), db)[0]
        assert out["full"] and [p["name"] for p in out["parts"]] == [f"u{i}" for i in range(10)]


def test_three_reports_hide_a_part():
    from app.models.relay import RelayClip
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        for i in range(5):
            db.add(User(id=f"u{i}", username=f"u{i}", email=f"u{i}@x.test", password_hash="x"))
        db.add(RelayClip(id="p", relay_id="p", user_id="u0", position=0, media_url="/m", sound_url="/s"))
        db.commit()
        me = lambda i: db.get(User, f"u{i}")
        for i in (1, 1, 2):
            relays.report_part("p", me(i), db)
        assert relays.relays(me(4), db)
        relays.report_part("p", me(3), db)
        assert relays.relays(me(4), db) == []
