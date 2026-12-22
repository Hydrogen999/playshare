"""Disappearing snaps and trip safety. Run from backend/:   pytest tests/test_snaps_trips.py -q
In-memory SQLite, no network."""
import os
from datetime import datetime, timedelta, timezone

import pytest

os.environ.setdefault("DATABASE_URL", "sqlite:///./_pytest_unused.db")
os.environ.setdefault("SECRET_KEY", "dev-secret-test")

from fastapi import Depends, FastAPI, Header                   # noqa: E402
from fastapi.testclient import TestClient                      # noqa: E402
from sqlalchemy import create_engine                           # noqa: E402
from sqlalchemy.orm import sessionmaker                        # noqa: E402
from sqlalchemy.pool import StaticPool                         # noqa: E402

from app import models                                         # noqa: F401,E402
from app.database import Base, get_db                          # noqa: E402
from app.deps import get_current_user                          # noqa: E402
from app.models.safety import UserBlock                        # noqa: E402
from app.models.snap import Snap                               # noqa: E402
from app.models.social import DirectMessage, Friendship        # noqa: E402
from app.models.trip import Trip                               # noqa: E402
from app.models.user import User                               # noqa: E402
from app.routers import live_location, snaps, trips            # noqa: E402
from app.services import ratelimit                             # noqa: E402
from app.services import snap_rules, trip_rules                # noqa: E402
from app.services import trips as trip_svc                     # noqa: E402

JPG = b"\xff\xd8\xff\xe0" + b"\x00" * 200
MP4 = b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 300
HOME = {"dest_name": "Home", "dest_lat": 6.4281, "dest_lng": 3.4219}
FAR = {"lat": 6.5244, "lng": 3.3792}          # about 11 km from Home


# ---------------------------------------------------------------- rules
def test_rules():
    assert snap_rules.seconds_ok(1) == 3 and snap_rules.seconds_ok(99) == 10 and snap_rules.seconds_ok("x") == 5
    assert trip_rules.eta_ok(1) == 5 and trip_rules.eta_ok(9999) == 240
    assert trip_rules.arrived(100, None) and not trip_rules.arrived(400, 20) and trip_rules.arrived(200, 100)
    assert not trip_rules.arrived(400, 5000)


@pytest.fixture()
def env():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    app = FastAPI()
    for r in (snaps.router, trips.router, live_location.router):
        app.include_router(r)

    def _db():
        s = Session()
        try:
            yield s
        finally:
            s.close()

    def current(x_user: str = Header(...), db=Depends(_db)):
        return db.get(User, x_user)

    app.dependency_overrides[get_db] = _db
    app.dependency_overrides[get_current_user] = current
    ratelimit._hits.clear()
    s = Session()
    users = {}
    for name in ("alice", "bob", "cara", "dan"):
        u = User(email=f"{name}@x.io", username=name, password_hash="x")
        s.add(u); s.flush(); users[name] = u.id
    for other in ("bob", "cara"):
        s.add(Friendship(requester_id=users["alice"], addressee_id=users[other], status="accepted"))
    s.commit()
    yield {"c": TestClient(app), "S": Session, "u": users}
    engine.dispose()


def H(env, who):
    return {"X-User": env["u"][who]}


# ---------------------------------------------------------------- snaps
def send_snap(env, who="alice", to="bob", data=JPG, name="a.jpg", seconds=5):
    return env["c"].post("/api/v1/snaps", data={"friend_id": env["u"][to], "seconds": str(seconds)},
                         files={"file": (name, data, "application/octet-stream")}, headers=H(env, who))


def test_snap_send_creates_chat_card_without_the_picture(env):
    r = send_snap(env)
    assert r.status_code == 200, r.text
    v = r.json()
    assert v["state"] == "unopened" and v["kind"] == "image" and "data" not in v
    with env["S"]() as s:
        m = s.query(DirectMessage).one()
        assert m.media_url == f"snap:{v['id']}" and m.recipient_id == env["u"]["bob"]


def test_snap_only_to_friends_and_only_photos_and_videos(env):
    assert send_snap(env, to="dan").status_code == 403
    assert send_snap(env, to="alice").status_code in (400, 403)
    assert send_snap(env, data=b"hello world, not a picture").status_code == 400
    assert send_snap(env, data=JPG + b"0" * (9 * 1024 * 1024)).status_code == 413
    assert send_snap(env, data=MP4, name="v.mp4").json()["kind"] == "video"


def test_open_once_then_gone(env):
    sid = send_snap(env).json()["id"]
    c = env["c"]
    assert c.post(f"/api/v1/snaps/{sid}/open", headers=H(env, "alice")).status_code == 403   # the sender cannot open
    assert c.get(f"/api/v1/snaps/{sid}/media", headers=H(env, "bob")).status_code == 410     # not opened yet
    o = c.post(f"/api/v1/snaps/{sid}/open", headers=H(env, "bob"))
    assert o.status_code == 200 and o.json()["seconds"] == 5
    m = c.get(f"/api/v1/snaps/{sid}/media", headers=H(env, "bob"))
    assert m.status_code == 200 and m.content == JPG and "no-store" in m.headers["cache-control"]
    assert c.get(f"/api/v1/snaps/{sid}/media", headers=H(env, "bob")).status_code == 200      # retry inside the window
    assert c.get(f"/api/v1/snaps/{sid}/media", headers=H(env, "cara")).status_code == 403
    assert c.post(f"/api/v1/snaps/{sid}/done", headers=H(env, "bob")).json()["state"] == "opened"
    assert c.get(f"/api/v1/snaps/{sid}/media", headers=H(env, "bob")).status_code == 410      # deleted for good
    assert c.post(f"/api/v1/snaps/{sid}/open", headers=H(env, "bob")).status_code == 410
    with env["S"]() as s:
        assert s.get(Snap, sid).data is None
    assert c.get(f"/api/v1/snaps/{sid}", headers=H(env, "alice")).json()["state"] == "opened"
    assert c.get(f"/api/v1/snaps/{sid}", headers=H(env, "dan")).status_code == 404


def test_window_runs_out_even_without_done(env):
    sid = send_snap(env).json()["id"]
    env["c"].post(f"/api/v1/snaps/{sid}/open", headers=H(env, "bob"))
    with env["S"]() as s:
        row = s.get(Snap, sid)
        row.view_until = datetime.now(timezone.utc) - timedelta(seconds=1)
        s.commit()
    assert env["c"].get(f"/api/v1/snaps/{sid}/media", headers=H(env, "bob")).status_code == 410
    with env["S"]() as s:
        assert s.get(Snap, sid).data is None


def test_unopened_snap_expires_after_three_days(env):
    sid = send_snap(env).json()["id"]
    with env["S"]() as s:
        row = s.get(Snap, sid)
        row.created_at = datetime.now(timezone.utc) - timedelta(days=4)
        s.commit()
    assert env["c"].get(f"/api/v1/snaps/{sid}", headers=H(env, "bob")).json()["state"] == "expired"
    assert env["c"].post(f"/api/v1/snaps/{sid}/open", headers=H(env, "bob")).status_code == 410


def test_block_kills_the_snap(env):
    sid = send_snap(env).json()["id"]
    with env["S"]() as s:
        s.add(UserBlock(blocker_id=env["u"]["bob"], blocked_id=env["u"]["alice"])); s.commit()
    assert env["c"].post(f"/api/v1/snaps/{sid}/open", headers=H(env, "bob")).status_code == 410
    assert send_snap(env).status_code == 403


# ---------------------------------------------------------------- trips
def start_trip(env, friends=("bob", "cara"), who="alice", eta=30, **kw):
    body = {"friend_ids": [env["u"][f] for f in friends], "eta_minutes": eta, **HOME, **FAR, **kw}
    return env["c"].post("/api/v1/trips", json=body, headers=H(env, who))


def test_trip_start_notifies_each_friend_and_hides_from_live_resume(env):
    r = start_trip(env)
    assert r.status_code == 200, r.text
    t = r.json()
    assert t["state"] == "active" and {w["username"] for w in t["watchers"]} == {"bob", "cara"}
    with env["S"]() as s:
        msgs = s.query(DirectMessage).all()
        assert len(msgs) == 2 and all(m.media_url == f"trip:{t['id']}" for m in msgs)
    live = env["c"].get(f"/api/v1/live/with/{env['u']['alice']}", headers=H(env, "bob")).json()["theirs"]
    assert live["active"] and live["destination"]["name"] == "Home" and live["lat"] == FAR["lat"]
    assert env["c"].get("/api/v1/live/shares/mine", headers=H(env, "alice")).json() == []   # the trip sends the pings
    assert env["c"].get("/api/v1/trips/active", headers=H(env, "alice")).json()["trip"]["id"] == t["id"]


def test_trip_rules_for_friends_and_places(env):
    assert start_trip(env, friends=("dan",)).status_code == 403
    assert start_trip(env, friends=()).status_code == 422
    assert start_trip(env, dest_lat=95).status_code == 422
    assert start_trip(env, eta=1).json()["state"] == "active"                  # clamped to 5 minutes


def test_ping_moves_the_watchers_dot_and_arrival_ends_the_trip(env):
    tid = start_trip(env).json()["id"]
    c = env["c"]
    mid = {"lat": 6.47, "lng": 3.40, "speed": 9}
    assert c.post(f"/api/v1/trips/{tid}/ping", json=mid, headers=H(env, "bob")).status_code == 403
    p = c.post(f"/api/v1/trips/{tid}/ping", json=mid, headers=H(env, "alice")).json()
    assert p["state"] == "active" and not p["arrived"]
    seen = c.get(f"/api/v1/live/with/{env['u']['alice']}", headers=H(env, "cara")).json()["theirs"]
    assert (seen["lat"], seen["lng"]) == (6.47, 3.40)
    home = c.post(f"/api/v1/trips/{tid}/ping", json={"lat": 6.4282, "lng": 3.4220}, headers=H(env, "alice")).json()
    assert home["state"] == "arrived" and home["arrived"]
    gone = c.get(f"/api/v1/live/with/{env['u']['alice']}", headers=H(env, "bob")).json()["theirs"]
    assert gone is None                                                          # the map is over, no coordinates left
    with env["S"]() as s:
        texts = [m.content for m in s.query(DirectMessage).all()]
        assert sum("Arrived safely" in t for t in texts) == 2
    assert c.post(f"/api/v1/trips/{tid}/ping", json=mid, headers=H(env, "alice")).status_code == 410


def test_sos_and_safe(env):
    tid = start_trip(env).json()["id"]
    c = env["c"]
    assert c.post(f"/api/v1/trips/{tid}/sos", headers=H(env, "bob")).status_code == 403
    t = c.post(f"/api/v1/trips/{tid}/sos", headers=H(env, "alice")).json()
    assert t["sos"] is True
    assert c.get(f"/api/v1/trips/{tid}", headers=H(env, "bob")).json()["sos"] is True
    with env["S"]() as s:
        assert sum("help button" in m.content for m in s.query(DirectMessage).all()) == 2
    t = c.post(f"/api/v1/trips/{tid}/safe", headers=H(env, "alice")).json()
    assert t["sos"] is False
    with env["S"]() as s:
        assert sum("says they are OK" in m.content for m in s.query(DirectMessage).all()) == 2


def test_overdue_alert_fires_once_and_extend_resets(env):
    tid = start_trip(env).json()["id"]
    with env["S"]() as s:
        row = s.get(Trip, tid)
        row.eta_at = datetime.now(timezone.utc) - timedelta(minutes=20)
        s.commit()
        assert len(trip_svc.tick(s)) == 2                                        # one alert per watcher
        assert trip_svc.tick(s) == []                                            # not twice
        assert any("has not arrived" in m.content for m in s.query(DirectMessage).all())
    assert env["c"].get(f"/api/v1/trips/{tid}", headers=H(env, "cara")).json()["overdue"] is True
    t = env["c"].post(f"/api/v1/trips/{tid}/extend", json={"minutes": 60}, headers=H(env, "alice")).json()
    assert t["overdue"] is False


def test_end_trip_and_privacy(env):
    tid = start_trip(env).json()["id"]
    c = env["c"]
    assert c.get(f"/api/v1/trips/{tid}", headers=H(env, "dan")).status_code == 404
    assert c.post(f"/api/v1/trips/{tid}/end", headers=H(env, "bob")).status_code == 403
    assert c.post(f"/api/v1/trips/{tid}/end", headers=H(env, "alice")).json()["state"] == "ended"
    assert c.get(f"/api/v1/live/with/{env['u']['alice']}", headers=H(env, "bob")).json()["theirs"] is None
    assert c.get("/api/v1/trips/active", headers=H(env, "alice")).json()["trip"] is None


def test_new_trip_replaces_the_old_one(env):
    a = start_trip(env).json()["id"]
    b = start_trip(env, friends=("bob",)).json()["id"]
    assert env["c"].get(f"/api/v1/trips/{a}", headers=H(env, "bob")).json()["state"] == "ended"
    assert env["c"].get("/api/v1/trips/active", headers=H(env, "alice")).json()["trip"]["id"] == b


def test_a_forgotten_trip_closes_itself_an_hour_after_the_eta(env):
    tid = start_trip(env).json()["id"]
    with env["S"]() as s:
        row = s.get(Trip, tid)
        row.eta_at = datetime.now(timezone.utc) - timedelta(minutes=90)
        s.commit()
        trip_svc.tick(s)
    assert env["c"].get(f"/api/v1/trips/{tid}", headers=H(env, "bob")).json()["state"] == "ended"
    assert env["c"].post(f"/api/v1/trips/{tid}/ping", json={"lat": 6.5, "lng": 3.4}, headers=H(env, "alice")).status_code == 410
    assert env["c"].get(f"/api/v1/live/with/{env['u']['alice']}", headers=H(env, "bob")).json()["theirs"] is None
