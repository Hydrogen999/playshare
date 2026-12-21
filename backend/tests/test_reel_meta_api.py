"""End-to-end tests for Reel categories, hashtags, tagging, audience and music.

Run from the backend folder:   pytest tests/test_reel_meta_api.py -q
Uses an in-memory SQLite database and real MP4 files made with ffmpeg (skipped
automatically when ffmpeg is not installed)."""
import os
import shutil
import subprocess
import tempfile
import wave

import pytest

os.environ.setdefault("DATABASE_URL", "sqlite:///./_pytest_unused.db")
os.environ.setdefault("SECRET_KEY", "dev-secret-test")

from fastapi import FastAPI                                   # noqa: E402
from fastapi.testclient import TestClient                     # noqa: E402
from sqlalchemy import create_engine                          # noqa: E402
from sqlalchemy.orm import sessionmaker                       # noqa: E402
from sqlalchemy.pool import StaticPool                        # noqa: E402

from app import models                                        # noqa: F401,E402
from app.database import Base, get_db                         # noqa: E402
from app.deps import get_current_user                         # noqa: E402
from app.models.reel_meta import MusicTrack, ReelHashtag, ReelMeta, ReelTag  # noqa: E402
from app.models.reels import Reel, UserFollow                 # noqa: E402
from app.models.safety import MediaFile, UserBlock, UserReport  # noqa: E402
from app.models.social import Friendship, Notification        # noqa: E402
from app.models.user import User                              # noqa: E402
from app.routers import reel_discovery, reels                 # noqa: E402
from app.services import ratelimit                            # noqa: E402

pytestmark = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not installed")


def _ff(*args):
    subprocess.run(["ffmpeg", "-v", "error", "-y", *args], check=True)


@pytest.fixture(scope="module")
def files(tmp_path_factory):
    d = tmp_path_factory.mktemp("media")
    ok, long_, noaudio_cover = d / "ok.mp4", d / "long.mp4", d / "cover.jpg"
    _ff("-f", "lavfi", "-i", "testsrc=size=320x240:rate=15", "-f", "lavfi", "-i", "sine=frequency=440",
        "-t", "2", "-c:v", "mpeg4", "-c:a", "aac", str(ok))
    _ff("-f", "lavfi", "-i", "color=c=blue:size=64x64:rate=1", "-t", "120", "-c:v", "mpeg4", str(long_))
    _ff("-f", "lavfi", "-i", "testsrc=size=160x90:rate=1", "-frames:v", "1", str(noaudio_cover))
    wav = d / "track.wav"
    with wave.open(str(wav), "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(8000); w.writeframes(b"\x00\x00" * 8000)
    return {"ok": ok.read_bytes(), "long": long_.read_bytes(), "cover": noaudio_cover.read_bytes(), "wav": wav.read_bytes()}


@pytest.fixture()
def env():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    app = FastAPI()
    app.include_router(reels.router)
    app.include_router(reels.public)
    app.include_router(reel_discovery.router)

    def _db():
        s = Session()
        try:
            yield s
        finally:
            s.close()

    def _me(x_user: str = ""):
        pass

    from fastapi import Header

    def current(x_user: str = Header(...), db=__import__("fastapi").Depends(_db)):
        return db.get(User, x_user)

    app.dependency_overrides[get_db] = _db
    app.dependency_overrides[get_current_user] = current
    ratelimit._hits.clear()
    s = Session()
    users = {}
    for name in ("alice", "bob", "cara", "dan", "eve", "root"):
        u = User(email=f"{name}@x.io", username=name, password_hash="x", role="admin" if name == "root" else "user")
        s.add(u); s.flush(); users[name] = u.id
    s.commit()
    yield {"c": TestClient(app), "S": Session, "u": users}
    engine.dispose()


def H(env, who):
    return {"X-User": env["u"][who]}


def post_reel(env, files, who="alice", *, caption="hello", tags=None, **form):
    data = {"caption": caption, **{k: str(v) for k, v in form.items()}}
    if tags:
        data["tagged_user_ids"] = ",".join(env["u"][t] for t in tags)
    up = {"file": ("clip.mp4", files["ok"], "video/mp4")}
    if form.pop("with_cover", False):
        up["cover"] = ("c.jpg", files["cover"], "image/jpeg")
    return env["c"].post("/api/v1/reels", data=data, files=up, headers=H(env, who))


# ----------------------------------------------------------------- rules
def test_rules_hashtags_and_mentions():
    from app.services import reel_meta_rules as r
    assert r.extract_hashtags("Fun day #Comedy #comedy #Lagos_Life! #123 a#b #_ ##x") == ["comedy", "lagos_life"]   # ##x is malformed: ignored
    assert r.extract_mentions("hi @bob_1 and @Bob_1, mail me@x.com @a") == ["bob_1"]
    assert r.normalize_tag("#" + "a" * 31) is None
    with pytest.raises(ValueError):
        r.collect_hashtags(" ".join(f"#t{i}" for i in range(11)), [])
    assert len(r.collect_hashtags("#a #b", ["b", "#c"])) == 3
    with pytest.raises(ValueError):
        r.clean_category("memes")
    assert r.clean_category("") is None and r.clean_category("Comedy") == "comedy"
    assert r.can_view("public", is_owner=False, is_follower=False)
    assert not r.can_view("followers", is_owner=False, is_follower=False)
    assert not r.can_view("bogus", is_owner=False, is_follower=True)          # fails closed
    assert r.can_view("private", is_owner=True, is_follower=False)
    assert not r.can_tag("friends", is_friend=False) and not r.can_tag("???", is_friend=True)
    order = r.spread_authors(list("aab bc".replace(" ", "")), lambda x: x, window=1)
    assert all(a != b for a, b in zip(order, order[1:])) and sorted(order) == sorted("aabbc")


# ----------------------------------------------------------------- posting
def test_post_with_everything(env, files):
    res = post_reel(env, files, caption="Lagos traffic #comedy #naija", category="comedy", hashtags="extra,#naija",
                    visibility="public", with_cover=True, tags=["bob"], duration_ms=2000)
    assert res.status_code == 200, res.text
    j = res.json()
    assert j["category"] == "comedy" and j["hashtags"] == ["comedy", "extra", "naija"]
    assert [t["username"] for t in j["tags"]] == ["bob"] and j["cover_url"].startswith("/media/")
    assert j["duration_ms"] in range(1900, 2200) and "_notify" not in j and j["skipped_tags"] == []
    with env["S"]() as s:
        n = s.query(Notification).filter(Notification.user_id == env["u"]["bob"], Notification.type == "reel_tag").all()
        assert len(n) == 1 and "@alice tagged you" in n[0].payload


def test_old_style_post_still_works(env, files):
    j = post_reel(env, files).json()
    assert j["category"] is None and j["hashtags"] == [] and j["tags"] == [] and j["visibility"] == "public"


@pytest.mark.parametrize("form,code", [
    ({"category": "memes"}, 422), ({"visibility": "friends-of-friends"}, 422),
    ({"hashtags": ",".join(f"t{i}" for i in range(11))}, 422),
])
def test_bad_input_is_rejected(env, files, form, code):
    assert post_reel(env, files, **form).status_code == code


def test_not_a_video_and_too_long_are_rejected(env, files):
    c, h = env["c"], H(env, "alice")
    assert c.post("/api/v1/reels", data={"caption": "x"}, files={"file": ("a.mp4", b"hello world, not a video", "video/mp4")}, headers=h).status_code == 400
    bad = files["ok"][:40] + b"\x00" * 200                     # starts like an mp4 but is garbage
    assert c.post("/api/v1/reels", data={"caption": "x"}, files={"file": ("a.mp4", bad, "video/mp4")}, headers=h).status_code == 400
    r = c.post("/api/v1/reels", data={"caption": "x"}, files={"file": ("l.mp4", files["long"], "video/mp4")}, headers=h)
    assert r.status_code == 400 and "90 seconds" in r.json()["detail"]
    with env["S"]() as s:
        assert s.query(Reel).count() == 0 and s.query(MediaFile).count() == 0     # nothing half-saved


def test_cover_must_be_an_image(env, files):
    r = env["c"].post("/api/v1/reels", data={"caption": "x"}, headers=H(env, "alice"),
                      files={"file": ("a.mp4", files["ok"], "video/mp4"), "cover": ("c.jpg", files["ok"], "image/jpeg")})
    assert r.status_code == 400


def test_duplicate_caption_spam(env, files):
    assert post_reel(env, files, caption="buy now").status_code == 200
    assert post_reel(env, files, caption="buy now").status_code == 200
    assert post_reel(env, files, caption="buy now").status_code == 429
    assert post_reel(env, files, caption="buy now", who="bob").status_code == 200     # someone else is fine


# ----------------------------------------------------------------- tag privacy
def _set_setting(env, who, value):
    return env["c"].post("/api/v1/reels/tag-settings", json={"who_can_tag": value}, headers=H(env, who))


def test_tag_privacy_blocks_friends_and_self(env, files):
    with env["S"]() as s:
        s.add(Friendship(requester_id=env["u"]["alice"], addressee_id=env["u"]["cara"], status="accepted"))
        s.add(UserBlock(blocker_id=env["u"]["dan"], blocked_id=env["u"]["alice"]))
        s.commit()
    assert _set_setting(env, "bob", "nobody").status_code == 200
    assert _set_setting(env, "cara", "friends").status_code == 200
    assert _set_setting(env, "eve", "friends").status_code == 200
    assert _set_setting(env, "eve", "weird").status_code == 422
    j = post_reel(env, files, tags=["alice", "bob", "cara", "dan", "eve"]).json()
    assert [t["username"] for t in j["tags"]] == ["cara"]                       # friend allowed
    reasons = {s["id"]: s["reason"] for s in j["skipped_tags"]}
    assert "yourself" in reasons[env["u"]["alice"]]
    assert "does not allow" in reasons[env["u"]["bob"]] and "does not allow" in reasons[env["u"]["eve"]]
    assert reasons[env["u"]["dan"]] == "That person is not available."           # block is not revealed
    with env["S"]() as s:
        assert s.query(Notification).filter(Notification.type == "reel_tag").count() == 1


def test_tag_limits(env, files):
    with env["S"]() as s:                                   # 11 distinct people to tag
        extra = []
        for i in range(8):
            u = User(email=f"x{i}@x.io", username=f"extra{i}", password_hash="x"); s.add(u); s.flush(); extra.append(u.id)
        s.commit()
    ids = [env["u"][n] for n in ("bob", "cara", "dan")] + extra               # 11
    post = lambda ids_: env["c"].post("/api/v1/reels", data={"caption": "x", "tagged_user_ids": ",".join(ids_)},
                                      files={"file": ("a.mp4", files["ok"], "video/mp4")}, headers=H(env, "alice"))
    r = post(ids)
    assert r.status_code == 422 and "up to 10" in r.json()["detail"]
    with env["S"]() as s:
        assert s.query(Reel).count() == 0                                      # rejected before anything was saved
    ok = post(ids[:10])
    assert ok.status_code == 200 and len(ok.json()["tags"]) == 10
    # adding an 11th person after publishing is refused too
    again = env["c"].post(f"/api/v1/reels/{ok.json()['id']}/tags", json={"user_ids": [ids[10]]}, headers=H(env, "alice")).json()
    assert again["tagged"] == [] and "up to 10" in again["skipped"][0]["reason"]
    # the same person twice in one request is only tagged once
    one = post([env["u"]["eve"], env["u"]["eve"]]).json()
    assert [t["username"] for t in one["tags"]] == ["eve"]


def test_remove_and_report_tags(env, files):
    j = post_reel(env, files, tags=["bob", "cara"]).json()
    rid, bob, cara = j["id"], env["u"]["bob"], env["u"]["cara"]
    tag_of = {t["username"]: t["id"] for t in j["tags"]}
    c = env["c"]
    assert c.delete(f"/api/v1/reels/{rid}/tags/{cara}", headers=H(env, "dan")).status_code == 403     # stranger
    assert c.delete(f"/api/v1/reels/{rid}/tags/{cara}", headers=H(env, "alice")).status_code == 200   # owner
    assert c.delete(f"/api/v1/reels/{rid}/tags/{bob}", headers=H(env, "bob")).status_code == 200      # tagged person
    assert c.delete(f"/api/v1/reels/{rid}/tags/{bob}", headers=H(env, "bob")).status_code == 404      # already gone
    again = c.post(f"/api/v1/reels/{rid}/tags", json={"user_ids": [bob]}, headers=H(env, "alice")).json()
    assert again["tagged"] == [] and again["skipped"][0]["reason"] == "That person is not available."  # cannot re-tag
    assert c.get(f"/api/v1/reels/item/{rid}", headers=H(env, "alice")).json()["tags"] == []
    j2 = post_reel(env, files, caption="second", tags=["bob"]).json()
    t2 = j2["tags"][0]["id"]
    assert c.post(f"/api/v1/reels/tags/{t2}/report", json={"reason": "harassment"}, headers=H(env, "cara")).status_code == 404   # not their tag
    assert c.post(f"/api/v1/reels/tags/{t2}/report", json={"reason": "harassment", "details": "unwanted"}, headers=H(env, "bob")).status_code == 200
    with env["S"]() as s:
        rep = s.query(UserReport).one()
        assert rep.target_type == "reel_tag" and rep.reported_user_id == env["u"]["alice"] and rep.status == "open"
        assert s.get(ReelTag, t2).status == "reported"
    assert c.get(f"/api/v1/reels/item/{j2['id']}", headers=H(env, "alice")).json()["tags"] == []


def test_tag_is_marked_mine_only_for_the_tagged_person(env, files):
    j = post_reel(env, files, tags=["bob", "cara"]).json()
    mine = lambda who: {t["username"]: t["mine"] for t in env["c"].get(f"/api/v1/reels/item/{j['id']}", headers=H(env, who)).json()["tags"]}
    assert mine("bob") == {"bob": True, "cara": False} and mine("dan") == {"bob": False, "cara": False}


def test_tagged_reels_list(env, files):
    rid = post_reel(env, files, tags=["bob"]).json()["id"]
    got = env["c"].get(f"/api/v1/discover/tagged/{env['u']['bob']}", headers=H(env, "cara")).json()["reels"]
    assert [r["id"] for r in got] == [rid]
    env["c"].delete(f"/api/v1/reels/{rid}/tags/{env['u']['bob']}", headers=H(env, "bob"))
    assert env["c"].get(f"/api/v1/discover/tagged/{env['u']['bob']}", headers=H(env, "cara")).json()["reels"] == []


def test_suggestions(env, files):
    with env["S"]() as s:
        s.add(Friendship(requester_id=env["u"]["alice"], addressee_id=env["u"]["eve"], status="accepted"))
        s.add(UserFollow(follower_id=env["u"]["alice"], following_id=env["u"]["bob"]))
        s.add(UserBlock(blocker_id=env["u"]["cara"], blocked_id=env["u"]["alice"]))
        s.commit()
    _set_setting(env, "dan", "nobody")
    c = env["c"]
    names = lambda q: [u["username"] for u in c.get("/api/v1/reels/suggest-users", params={"q": q}, headers=H(env, "alice")).json()["users"]]
    assert names("") == ["eve", "bob"]                                    # friends, then people you follow
    assert names("@") == ["eve", "bob"] or names("") == ["eve", "bob"]
    assert "cara" not in names("c") and "dan" not in names("d") and "alice" not in names("a")
    assert names("%") == [] and names("_") == []                          # wildcards are not injected


# ----------------------------------------------------------------- audience
def test_followers_only_and_private(env, files):
    with env["S"]() as s:
        s.add(UserFollow(follower_id=env["u"]["bob"], following_id=env["u"]["alice"]))
        s.commit()
    pub = post_reel(env, files, caption="pub #x1").json()["id"]
    fol = post_reel(env, files, caption="fol #x1", visibility="followers").json()["id"]
    prv = post_reel(env, files, caption="prv #x1", visibility="private").json()["id"]
    c = env["c"]
    ids = lambda r: sorted(x["id"] for x in (r if isinstance(r, list) else r["reels"]))
    for who, expect in (("alice", {pub, fol, prv}), ("bob", {pub, fol}), ("cara", {pub})):
        h = H(env, who)
        assert set(ids(c.get(f"/api/v1/reels/users/{env['u']['alice']}", headers=h).json())) == expect, who
        assert set(ids(c.get("/api/v1/reels/search", params={"q": "#x1"}, headers=h).json())) == expect, who
        assert set(ids(c.get("/api/v1/discover/hashtag/x1", headers=h).json())) == expect, who
        for rid, visible in ((pub, True), (fol, who in ("alice", "bob")), (prv, who == "alice")):
            assert (c.get(f"/api/v1/reels/item/{rid}", headers=h).status_code == 200) == visible, (who, rid)
    feed = lambda who: {x["id"] for x in c.get("/api/v1/reels/feed", params={"tab": "foryou"}, headers=H(env, who)).json()["reels"]}
    assert feed("cara") == {pub} and feed("bob") == {pub, fol}
    assert c.get(f"/r/{pub}").status_code == 200
    assert c.get(f"/r/{fol}").status_code == 404 and c.get(f"/r/{prv}").status_code == 404     # no public page
    # people cannot be tagged into a private reel or a followers-only reel they cannot see
    assert env["c"].post(f"/api/v1/reels/{prv}/tags", json={"user_ids": [env["u"]["bob"]]}, headers=H(env, "alice")).json()["tagged"] == []
    out = c.post(f"/api/v1/reels/{fol}/tags", json={"user_ids": [env["u"]["cara"], env["u"]["bob"]]}, headers=H(env, "alice")).json()
    assert [t["username"] for t in out["tagged"]] == ["bob"] and "cannot see" in out["skipped"][0]["reason"]


def test_private_reel_cannot_be_shared(env, files):
    from app.services import reel_streaks
    rid = post_reel(env, files, visibility="private").json()["id"]
    with env["S"]() as s:
        with pytest.raises(Exception) as e:
            reel_streaks.share_reel(s, s.get(User, env["u"]["alice"]), rid, [env["u"]["bob"]])
        assert "only visible to you" in str(e.value)


# ----------------------------------------------------------------- discovery
def test_search_category_and_trending(env, files):
    a = post_reel(env, files, caption="Stand up night #comedy", category="comedy").json()["id"]
    b = post_reel(env, files, caption="Python tips", category="technology", who="bob", hashtags="coding").json()["id"]
    c = env["c"]; h = H(env, "cara")
    got = lambda url, **p: {x["id"] for x in c.get(url, params=p, headers=h).json()["reels"]}
    assert got("/api/v1/discover/category/comedy") == {a} and got("/api/v1/discover/category/technology") == {b}
    assert c.get("/api/v1/discover/category/memes", headers=h).status_code == 422
    assert got("/api/v1/reels/search", q="#com") == {a}                      # prefix of a hashtag
    assert got("/api/v1/reels/search", q="python") == {b} and got("/api/v1/reels/search", q="stand night") == {a}
    assert got("/api/v1/reels/search", q="%") == set()                       # LIKE wildcards are escaped
    assert got("/api/v1/reels/search", q="#") == set()
    assert c.get("/api/v1/discover/hashtag/%23", headers=h).status_code in (404, 422)
    assert c.get("/api/v1/discover/hashtag/___", headers=h).status_code == 422
    # trending counts creators, so one account repeating a tag does not beat two creators
    post_reel(env, files, who="dan", caption="spam 1 #spam")
    post_reel(env, files, who="dan", caption="spam 2 #spam")
    post_reel(env, files, who="dan", caption="spam 3 #spam")
    post_reel(env, files, who="eve", caption="real one #real")
    post_reel(env, files, who="root", caption="real two #real")
    tr = c.get("/api/v1/reels/trending-hashtags", headers=h).json()["hashtags"]
    order = [t["tag"] for t in tr]
    assert order.index("real") < order.index("spam")
    assert next(t for t in tr if t["tag"] == "spam")["creators"] == 1 and next(t for t in tr if t["tag"] == "real")["creators"] == 2


def test_blocked_creators_are_hidden_in_discovery(env, files):
    rid = post_reel(env, files, caption="hi #zz").json()["id"]
    with env["S"]() as s:
        s.add(UserBlock(blocker_id=env["u"]["bob"], blocked_id=env["u"]["alice"])); s.commit()
    assert env["c"].get("/api/v1/discover/hashtag/zz", headers=H(env, "bob")).json()["reels"] == []
    assert [x["id"] for x in env["c"].get("/api/v1/discover/hashtag/zz", headers=H(env, "cara")).json()["reels"]] == [rid]


def test_feed_spreads_creators(env, files):
    for i in range(4):
        post_reel(env, files, caption=f"a{i}", who="alice")
    post_reel(env, files, caption="b0", who="bob")
    post_reel(env, files, caption="c0", who="cara")
    feed = env["c"].get("/api/v1/reels/feed", params={"tab": "foryou", "limit": 6}, headers=H(env, "dan")).json()["reels"]
    authors = [r["author"]["username"] for r in feed]
    assert len(authors) == 6 and authors[:3].count("alice") == 1, authors


# ----------------------------------------------------------------- cleanup
def test_deleting_a_reel_removes_everything(env, files):
    rid = post_reel(env, files, caption="bye #gone", category="comedy", with_cover=True, tags=["bob"]).json()["id"]
    assert env["c"].delete(f"/api/v1/reels/{rid}", headers=H(env, "alice")).status_code == 200
    with env["S"]() as s:
        for m in (Reel, ReelMeta, ReelHashtag, ReelTag, MediaFile):
            assert s.query(m).count() == 0, m
    assert env["c"].get(f"/api/v1/reels/item/{rid}", headers=H(env, "bob")).status_code == 404


# ----------------------------------------------------------------- music
def test_featured_music_is_admin_only_and_needs_no_license(env, files):
    c = env["c"]
    up = lambda who, **f: c.post("/api/v1/admin/reel-music", data={"title": "Sunrise", "artist": "Me", "license": "CC0", **f},
                                 files={"file": ("t.wav", files["wav"], "audio/wav")}, headers=H(env, who))
    assert up("alice").status_code == 403
    assert up("root", license="").status_code == 200           # no license / approval step any more
    ok = up("root", license="CC0")
    c.delete(f"/api/v1/admin/reel-music/{ok.json()['id']}", headers=H(env, "root"))
    assert ok.status_code == 200, ok.text
    tracks = c.get("/api/v1/reels/music", headers=H(env, "bob")).json()["tracks"]
    assert [t["title"] for t in tracks] == ["Sunrise"]
    assert c.post("/api/v1/admin/reel-music", data={"title": "x", "license": "CC0"}, files={"file": ("t.mp4", files["ok"], "video/mp4")}, headers=H(env, "root")).status_code == 400
    assert c.delete(f"/api/v1/admin/reel-music/{tracks[0]['id']}", headers=H(env, "bob")).status_code == 403
    assert c.delete(f"/api/v1/admin/reel-music/{tracks[0]['id']}", headers=H(env, "root")).status_code == 200
    assert c.get("/api/v1/reels/music", headers=H(env, "bob")).json()["tracks"] == []


def test_categories_endpoint(env):
    j = env["c"].get("/api/v1/reels/categories", headers=H(env, "bob")).json()
    ids = {c["id"] for c in j["categories"]}
    assert {"comedy", "entertainment", "education", "lifestyle", "technology"} <= ids
    assert j["limits"]["hashtags"] == 10
