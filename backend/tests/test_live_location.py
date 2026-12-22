"""Live location between friends. Run from the backend folder:   pytest tests/test_live_location.py -q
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
from app.models.live_location import LiveShare                 # noqa: E402
from app.models.safety import UserBlock                        # noqa: E402
from app.models.social import DirectMessage, Friendship        # noqa: E402
from app.models.user import User                               # noqa: E402
from app.routers import live_location                          # noqa: E402
from app.services import live_location_rules as rules          # noqa: E402
from app.services import ratelimit                             # noqa: E402


# ---------------------------------------------------------------- pure rules
def test_rules_points_and_numbers():
    assert rules.valid_point(6.5, 3.4) and not rules.valid_point(91, 0) and not rules.valid_point(0, 181)
    assert not rules.valid_point("x", 1) and not rules.valid_point(float("nan"), 1)
    assert rules.clean_number(400, 0, 360) is None and rules.clean_number(90, 0, 360) == 90
    assert rules.minutes_ok(15) == 15 and rules.minutes_ok(480) == 480 and rules.minutes_ok(99999) == rules.DEFAULT_MINUTES


def test_rules_distance_eta():
    d = rules.haversine_m(6.5244, 3.3792, 6.4281, 3.4219)           # Lagos Island to Victoria Island area
    assert 10_000 < d < 12_500
    assert rules.eta_minutes(6000, 10) == 10
    assert rules.eta_minutes(6000, 0.2) is None and rules.eta_minutes(6000, None) is None


# ---------------------------------------------------------------- API
@pytest.fixture()
def env():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    app = FastAPI()
    app.include_router(live_location.router)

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
    for name in ("alice", "bob", "cara"):
        u = User(email=f"{name}@x.io", username=name, password_hash="x")
        s.add(u); s.flush(); users[name] = u.id
    s.add(Friendship(requester_id=users["alice"], addressee_id=users["bob"], status="accepted"))
    s.commit()
    yield {"c": TestClient(app), "S": Session, "u": users}
    engine.dispose()


def H(env, who):
    return {"X-User": env["u"][who]}


def start(env, who="alice", to="bob", **kw):
    body = {"friend_id": env["u"][to], "minutes": 60, "lat": 6.5244, "lng": 3.3792, **kw}
    return env["c"].post("/api/v1/live/shares", json=body, headers=H(env, who))


def test_start_creates_share_and_chat_message(env):
    r = start(env)
    assert r.status_code == 200, r.text
    v = r.json()
    assert v["active"] and v["lat"] == 6.5244 and v["owner_username"] == "alice"
    with env["S"]() as s:
        m = s.query(DirectMessage).one()
        assert m.media_url == f"live:{v['id']}" and m.recipient_id == env["u"]["bob"]


def test_only_friends_and_valid_places(env):
    assert start(env, to="cara").status_code == 403                  # not a friend
    assert start(env, to="alice").status_code in (400, 403)          # yourself
    assert start(env, lat=99).status_code == 422                     # not a place on Earth
    assert env["c"].post("/api/v1/live/shares", json={"friend_id": env["u"]["bob"], "lat": "x", "lng": 1},
                         headers=H(env, "alice")).status_code == 422


def test_friend_sees_it_but_a_stranger_does_not(env):
    sid = start(env).json()["id"]
    assert env["c"].get(f"/api/v1/live/shares/{sid}", headers=H(env, "bob")).json()["lat"] == 6.5244
    assert env["c"].get(f"/api/v1/live/shares/{sid}", headers=H(env, "cara")).status_code == 404


def test_ping_only_by_owner_and_moves_the_dot(env):
    sid = start(env).json()["id"]
    p = {"lat": 6.53, "lng": 3.39, "heading": 45, "speed": 8.5, "accuracy": 6}
    assert env["c"].post(f"/api/v1/live/shares/{sid}/ping", json=p, headers=H(env, "bob")).status_code == 403
    assert env["c"].post(f"/api/v1/live/shares/{sid}/ping", json=p, headers=H(env, "alice")).status_code == 200
    v = env["c"].get(f"/api/v1/live/shares/{sid}", headers=H(env, "bob")).json()
    assert (v["lat"], v["lng"], v["heading"], v["speed"]) == (6.53, 3.39, 45, 8.5) and not v["stale"]
    bad = env["c"].post(f"/api/v1/live/shares/{sid}/ping", json={"lat": 123, "lng": 3}, headers=H(env, "alice"))
    assert bad.status_code == 422


def test_destination_distance_and_eta(env):
    sid = start(env, speed=10, dest_name="Home", dest_lat=6.4281, dest_lng=3.4219).json()["id"]
    d = env["c"].get(f"/api/v1/live/shares/{sid}", headers=H(env, "bob")).json()["destination"]
    assert d["name"] == "Home" and 10_000 < d["distance_m"] < 12_500 and d["eta_min"] and d["eta_min"] > 10
    cleared = env["c"].patch(f"/api/v1/live/shares/{sid}/destination", json={}, headers=H(env, "alice")).json()
    assert cleared["destination"] is None


def test_stop_forgets_the_coordinates(env):
    sid = start(env).json()["id"]
    assert env["c"].post(f"/api/v1/live/shares/{sid}/stop", headers=H(env, "bob")).status_code == 403
    assert env["c"].post(f"/api/v1/live/shares/{sid}/stop", headers=H(env, "alice")).json()["active"] is False
    v = env["c"].get(f"/api/v1/live/shares/{sid}", headers=H(env, "bob")).json()
    assert not v["active"] and v["lat"] is None and v["lng"] is None
    with env["S"]() as s:
        row = s.get(LiveShare, sid)
        assert row.lat is None and row.lng is None and row.dest_lat is None
    assert env["c"].post(f"/api/v1/live/shares/{sid}/ping", json={"lat": 1, "lng": 1}, headers=H(env, "alice")).status_code == 410


def test_it_runs_out_by_itself(env):
    sid = start(env, minutes=15).json()["id"]
    with env["S"]() as s:
        row = s.get(LiveShare, sid)
        row.expires_at = datetime.now(timezone.utc) - timedelta(minutes=1)
        s.commit()
    v = env["c"].get(f"/api/v1/live/shares/{sid}", headers=H(env, "bob")).json()
    assert v["active"] is False and v["lat"] is None
    assert env["c"].post(f"/api/v1/live/shares/{sid}/ping", json={"lat": 1, "lng": 1}, headers=H(env, "alice")).status_code == 410
    with env["S"]() as s:
        assert s.get(LiveShare, sid).lat is None


def test_starting_again_replaces_the_old_share(env):
    a = start(env).json()["id"]
    b = start(env).json()["id"]
    assert a != b
    assert env["c"].get(f"/api/v1/live/shares/{a}", headers=H(env, "bob")).json()["active"] is False
    mine = env["c"].get("/api/v1/live/shares/mine", headers=H(env, "alice")).json()
    assert [x["id"] for x in mine] == [b]


def test_two_people_sharing_with_each_other(env):
    start(env, "alice", "bob")
    start(env, "bob", "alice", lat=6.6, lng=3.5)
    w = env["c"].get(f"/api/v1/live/with/{env['u']['bob']}", headers=H(env, "alice")).json()
    assert w["mine"]["lat"] == 6.5244 and w["theirs"]["lat"] == 6.6


def test_block_ends_everything(env):
    sid = start(env).json()["id"]
    with env["S"]() as s:
        s.add(UserBlock(blocker_id=env["u"]["bob"], blocked_id=env["u"]["alice"])); s.commit()
    assert env["c"].get(f"/api/v1/live/shares/{sid}", headers=H(env, "bob")).status_code == 404
    assert env["c"].post(f"/api/v1/live/shares/{sid}/ping", json={"lat": 1, "lng": 1}, headers=H(env, "alice")).status_code == 410
    assert start(env).status_code == 403
