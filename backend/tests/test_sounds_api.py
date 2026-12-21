"""Sounds: upload / record, share, use under a Reel, trending, report and takedown.
Run:  pytest tests/test_sounds_api.py -q   (needs ffmpeg for the sample files)"""
import os
import shutil
import subprocess
import wave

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
from app.models.reels import Reel                              # noqa: E402
from app.models.safety import MediaFile                        # noqa: E402
from app.models.sounds import ReelSound, Sound, SoundSave      # noqa: E402
from app.models.user import User                               # noqa: E402
from app.routers import reel_discovery, reels, sounds as sounds_router  # noqa: E402
from app.services import ratelimit, sound_rules as rules       # noqa: E402

pytestmark = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not installed")


def _wav(path, seconds):
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(8000); w.writeframes(b"\x01\x02" * 8000 * seconds)
    return path.read_bytes()


@pytest.fixture(scope="module")
def files(tmp_path_factory):
    d = tmp_path_factory.mktemp("s")
    mp4 = d / "v.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=size=160x120:rate=10", "-t", "1", "-c:v", "mpeg4", str(mp4)], check=True)
    return {"wav": _wav(d / "a.wav", 3), "long": _wav(d / "long.wav", 100), "mp4": mp4.read_bytes()}


@pytest.fixture()
def env():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    app = FastAPI()
    for r in (reels.router, reel_discovery.router, sounds_router.router):
        app.include_router(r)

    def _db():
        s = Session()
        try:
            yield s
        finally:
            s.close()

    app.dependency_overrides[get_db] = _db
    app.dependency_overrides[get_current_user] = lambda x_user=Header(...), db=Depends(_db): db.get(User, x_user)
    ratelimit._hits.clear()
    s = Session()
    ids = {}
    for n in ("alice", "bob", "cara", "dan", "eve", "root"):
        u = User(email=f"{n}@x.io", username=n, password_hash="x", role="admin" if n == "root" else "user")
        s.add(u); s.flush(); ids[n] = u.id
    s.commit()
    yield {"c": TestClient(app), "S": Session, "u": ids}
    engine.dispose()


H = lambda env, who: {"X-User": env["u"][who]}


def new_sound(env, files, who="alice", title="Beat 1", share=False, rights=False, key="wav", **kw):
    return env["c"].post("/api/v1/sounds", data={"title": title, "share": str(share).lower(), "rights": str(rights).lower(), **kw},
                         files={"file": ("s.wav" if key == "wav" else "s.mp4", files[key], "audio/wav")}, headers=H(env, who))


def reel(env, files, who="alice", caption="hi", **form):
    return env["c"].post("/api/v1/reels", data={"caption": caption, **form}, files={"file": ("c.mp4", files["mp4"], "video/mp4")}, headers=H(env, who))


def tab(env, who, name, **p):
    r = env["c"].get("/api/v1/sounds", params={"tab": name, **p}, headers=H(env, who))
    assert r.status_code == 200, r.text
    return r.json()["sounds"]


# ----------------------------------------------------------------- rules
def test_rules():
    assert rules.clean_title("  My   beat\n") == "My beat"
    for bad in ("", "   ", "x" * 61):
        with pytest.raises(ValueError):
            rules.clean_title(bad)
    assert rules.parse_ref("sound:abcdef12-3456") == ("sound", "abcdef12-3456") and rules.parse_ref("track:abcdef12") == ("track", "abcdef12")
    assert rules.parse_ref("") is None and rules.parse_ref("evil:1234567890") is None and rules.parse_ref("sound:../../x") is None
    assert rules.visibility_for(False, False) == "private" and rules.visibility_for(True, True) == "public"
    with pytest.raises(ValueError):
        rules.visibility_for(True, False)
    ok = dict(owner_id="o", viewer_id="v", visibility="public", status="ok")
    assert rules.can_use(**ok) and not rules.can_use(**{**ok, "visibility": "private"}) and rules.can_use(**{**ok, "viewer_id": "o", "visibility": "private"})
    assert not rules.can_use(**{**ok, "status": "flagged"}) and not rules.can_use(**{**ok, "viewer_id": "o", "status": "removed"})
    assert rules.can_use(**{**ok, "status": "flagged"}, is_admin=True)


# ----------------------------------------------------------------- creating
def test_new_sounds_need_no_approval_and_start_private(env, files):
    r = new_sound(env, files)
    assert r.status_code == 200, r.text
    j = r.json()
    assert j["visibility"] == "private" and j["mine"] and j["artist"] == "alice" and 2500 <= j["duration_ms"] <= 3500
    assert [s["title"] for s in tab(env, "alice", "mine")] == ["Beat 1"]
    for tb in ("mine", "saved", "recents", "trending", "featured"):
        assert tab(env, "bob", tb) == [], tb                                       # nobody else sees a private sound


def test_sharing_needs_the_rights_tick(env, files):
    assert new_sound(env, files, share=True).status_code == 422
    assert new_sound(env, files, share=True, rights=True, title="Shared").json()["visibility"] == "public"
    assert new_sound(env, files, title="  ").status_code == 422


def test_bad_files_and_limits(env, files):
    assert env["c"].post("/api/v1/sounds", data={"title": "x"}, files={"file": ("a.wav", b"not audio at all", "audio/wav")}, headers=H(env, "alice")).status_code == 400
    r = new_sound(env, files, key="long")
    assert r.status_code == 400 and "90 seconds" in r.json()["detail"]
    assert new_sound(env, files, key="mp4").status_code == 400                      # a video file is not a sound
    with env["S"]() as s:
        assert s.query(Sound).count() == 0 and s.query(MediaFile).count() == 0
    for i in range(20):
        assert new_sound(env, files, title=f"s{i}").status_code == 200
    assert new_sound(env, files, title="one too many").status_code == 429


# ----------------------------------------------------------------- using in a reel
def test_reel_with_my_sound_and_recents(env, files):
    ref = new_sound(env, files).json()["ref"]
    j = reel(env, files, sound_ref=ref).json()
    assert j["sound"] == {"ref": ref, "title": "Beat 1", "artist": "alice"}
    assert [s["ref"] for s in tab(env, "alice", "recents")] == [ref]
    assert reel(env, files, caption="plain").json()["sound"] is None


def test_someone_elses_private_sound_cannot_be_used(env, files):
    ref = new_sound(env, files).json()["ref"]
    r = reel(env, files, who="bob", sound_ref=ref)
    assert r.status_code == 422 and "not available" in r.json()["detail"]
    for bad in ("sound:00000000-0000-0000-0000-000000000000", "track:nope1234", "junk", "sound:../x"):
        assert reel(env, files, who="bob", sound_ref=bad).status_code == 422
    with env["S"]() as s:
        assert s.query(Reel).count() == 0 and s.query(ReelSound).count() == 0       # nothing half-saved


def test_shared_sound_trending_save_and_creators_not_plays(env, files):
    hit = new_sound(env, files, share=True, rights=True, title="Hit").json()["ref"]
    solo = new_sound(env, files, who="bob", share=True, rights=True, title="Solo").json()["ref"]
    private = new_sound(env, files, who="alice", title="Secret").json()["ref"]
    assert reel(env, files, who="bob", caption="b1", sound_ref=hit).status_code == 200          # others can use a shared sound
    assert reel(env, files, who="cara", caption="c1", sound_ref=hit).status_code == 200
    for i in range(3):                                                                           # one account repeating a sound
        assert reel(env, files, who="bob", caption=f"s{i}", sound_ref=solo).status_code == 200
    reel(env, files, who="alice", caption="mine", sound_ref=private)
    t = tab(env, "dan", "trending")
    assert [s["ref"] for s in t] == [hit, solo] and t[0]["uses"] == 2                            # 2 creators beat 1 creator
    assert private not in [s["ref"] for s in t]                                                  # private never trends
    c = env["c"]
    assert c.post(f"/api/v1/sounds/{hit}/save", headers=H(env, "dan")).status_code == 200
    assert [s["ref"] for s in tab(env, "dan", "saved")] == [hit] and tab(env, "dan", "saved")[0]["saved"]
    assert c.post(f"/api/v1/sounds/{private}/save", headers=H(env, "dan")).status_code == 422    # cannot save what you cannot use
    assert c.delete(f"/api/v1/sounds/{hit}/save", headers=H(env, "dan")).status_code == 200
    assert tab(env, "dan", "saved") == []
    assert tab(env, "dan", "trending", q="hit")[0]["ref"] == hit and tab(env, "dan", "trending", q="zzz") == []
    assert c.get("/api/v1/sounds", params={"tab": "bogus"}, headers=H(env, "dan")).status_code == 422


def test_reels_using_a_sound(env, files):
    ref = new_sound(env, files, share=True, rights=True).json()["ref"]
    rid = reel(env, files, who="bob", sound_ref=ref).json()["id"]
    got = env["c"].get(f"/api/v1/discover/sound/{ref}", headers=H(env, "cara")).json()["reels"]
    assert [r["id"] for r in got] == [rid] and got[0]["sound"]["title"] == "Beat 1"
    assert env["c"].get("/api/v1/discover/sound/junk", headers=H(env, "cara")).status_code == 422


# ----------------------------------------------------------------- safety
def test_reports_hide_a_shared_sound_until_an_admin_decides(env, files):
    ref = new_sound(env, files, share=True, rights=True, title="Song").json()["ref"]
    sid = ref.split(":")[1]
    c = env["c"]
    assert c.post(f"/api/v1/sounds/{sid}/report", json={"reason": "copyright"}, headers=H(env, "alice")).status_code == 400   # not your own
    private = new_sound(env, files, title="P").json()["ref"].split(":")[1]
    assert c.post(f"/api/v1/sounds/{private}/report", json={"reason": "spam"}, headers=H(env, "bob")).status_code == 404       # cannot even see it
    for who in ("bob", "bob", "cara"):                                                                                         # same person twice counts once
        assert c.post(f"/api/v1/sounds/{sid}/report", json={"reason": "copyright"}, headers=H(env, who)).status_code == 200
    assert [s["ref"] for s in tab(env, "dan", "trending")] == [] and reel(env, files, who="dan", sound_ref=ref).status_code == 200
    assert c.post(f"/api/v1/sounds/{sid}/report", json={"reason": "copyright"}, headers=H(env, "dan")).status_code == 200      # 3rd different reporter
    assert reel(env, files, who="eve", sound_ref=ref).status_code == 422                                                       # now hidden
    mine = tab(env, "alice", "mine")
    assert any(s["ref"] == ref and s["status"] == "flagged" for s in mine)                                                      # owner can see why
    assert c.post(f"/api/v1/admin/sounds/{sid}/review", json={"action": "restore"}, headers=H(env, "bob")).status_code == 403
    assert c.post(f"/api/v1/admin/sounds/{sid}/review", json={"action": "restore"}, headers=H(env, "root")).status_code == 200
    assert reel(env, files, who="eve", caption="again", sound_ref=ref).status_code == 200


def test_removing_a_sound_keeps_existing_reels_but_stops_new_use(env, files):
    ref = new_sound(env, files, share=True, rights=True).json()["ref"]
    sid = ref.split(":")[1]
    rid = reel(env, files, who="bob", sound_ref=ref).json()["id"]
    env["c"].post(f"/api/v1/sounds/{ref}/save", headers=H(env, "cara"))
    assert env["c"].delete(f"/api/v1/sounds/{sid}", headers=H(env, "bob")).status_code == 404       # not the owner
    assert env["c"].delete(f"/api/v1/sounds/{sid}", headers=H(env, "alice")).status_code == 200
    with env["S"]() as s:
        assert s.query(SoundSave).count() == 0 and s.query(MediaFile).count() == 1                    # only the reel video is left
    assert reel(env, files, who="cara", sound_ref=ref).status_code == 422
    assert tab(env, "cara", "saved") == [] and tab(env, "alice", "mine") == []
    r = env["c"].get(f"/api/v1/reels/item/{rid}", headers=H(env, "cara")).json()
    assert r["sound"]["title"] == "Original sound"                                                    # the reel stays; the label is generic


def test_featured_tracks_need_no_license_and_work_in_reels(env, files):
    r = env["c"].post("/api/v1/admin/reel-music", data={"title": "Lagos Nights", "artist": "House band"},
                      files={"file": ("t.wav", files["wav"], "audio/wav")}, headers=H(env, "root"))
    assert r.status_code == 200, r.text
    f = tab(env, "bob", "featured")
    assert [s["title"] for s in f] == ["Lagos Nights"] and f[0]["kind"] == "track"
    assert reel(env, files, who="bob", sound_ref=f[0]["ref"]).json()["sound"]["title"] == "Lagos Nights"
    assert [s["title"] for s in tab(env, "bob", "recents")] == ["Lagos Nights"]


def test_deleting_a_reel_and_an_account_clean_up(env, files):
    ref = new_sound(env, files, share=True, rights=True).json()["ref"]
    rid = reel(env, files, who="bob", sound_ref=ref).json()["id"]
    env["c"].delete(f"/api/v1/reels/{rid}", headers=H(env, "bob"))
    with env["S"]() as s:
        assert s.query(ReelSound).count() == 0
        from app.services import sounds
        sounds.purge_user(s, env["u"]["alice"]); s.commit()
        assert s.query(Sound).count() == 0 and s.query(MediaFile).count() == 0
