"""The website's upload forms (feed.js) send these exact fields. This posts them the same way.
Run from the backend folder:   pytest tests/test_web_uploads.py -q
Needs ffmpeg (skipped when it is missing). In-memory SQLite."""
import os
import shutil
import subprocess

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
from app.models.user import User                               # noqa: E402
from app.models.verification import VerificationApplication    # noqa: E402
from app.routers import friends, life, reels                   # noqa: E402
from app.services import ratelimit                             # noqa: E402

pytestmark = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not installed")


@pytest.fixture(scope="module")
def media(tmp_path_factory):
    d = tmp_path_factory.mktemp("m")
    mp4, jpg = d / "a.mp4", d / "a.jpg"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=size=320x240:rate=15", "-f", "lavfi",
                    "-i", "sine=frequency=440", "-t", "2", "-c:v", "mpeg4", "-c:a", "aac", str(mp4)], check=True)
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=size=160x90:rate=1", "-frames:v", "1", str(jpg)], check=True)
    return {"mp4": mp4.read_bytes(), "jpg": jpg.read_bytes()}


@pytest.fixture()
def env():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    app = FastAPI()
    for r in (reels.router, reels.public, friends.router, life.router):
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
    for name in ("plain", "star"):
        u = User(email=f"{name}@x.io", username=name, password_hash="x")
        s.add(u); s.flush(); users[name] = u.id
    s.add(VerificationApplication(user_id=users["star"], full_name="Star", username="star", category="public_figure",
                                  reason="x", status="approved"))
    s.commit()
    yield {"c": TestClient(app), "u": users}
    engine.dispose()


def H(env, who):
    return {"X-User": env["u"][who]}


@pytest.mark.parametrize("vis", ["public", "followers", "private"])
def test_video_form_fields(env, media, vis):
    # exactly what openReelUpload() appends
    form = {"caption": "Lagos #comedy #naija", "allow_download": "true", "visibility": vis, "hashtags": "comedy,naija"}
    r = env["c"].post("/api/v1/reels", data=form, files={"file": ("clip.mp4", media["mp4"], "video/mp4")}, headers=H(env, "plain"))
    assert r.status_code == 200, r.text
    assert r.json()["hashtags"] == ["comedy", "naija"]


def test_video_without_hashtags_and_no_downloads(env, media):
    form = {"caption": "", "allow_download": "false", "visibility": "public"}
    r = env["c"].post("/api/v1/reels", data=form, files={"file": ("c.mov", media["mp4"], "video/quicktime")}, headers=H(env, "plain"))
    assert r.status_code == 200, r.text
    assert r.json()["allow_download"] is False


def test_status_text_photo_and_video(env, media):
    c = env["c"]
    assert c.post("/api/v1/friends/status", data={"content": "hello"}, headers=H(env, "plain")).status_code == 200
    r = c.post("/api/v1/friends/status", data={"content": ""}, files={"media": ("p.jpg", media["jpg"], "image/jpeg")}, headers=H(env, "plain"))
    assert r.status_code == 200, r.text
    r = c.post("/api/v1/friends/status", data={"content": "clip"}, files={"media": ("v.mp4", media["mp4"], "video/mp4")}, headers=H(env, "plain"))
    assert r.status_code == 200, r.text


def test_celeb_post_only_for_verified(env, media):
    c = env["c"]
    f = {"file": ("p.jpg", media["jpg"], "image/jpeg")}
    assert c.post("/api/v1/life/posts", data={"caption": "hi"}, files=f, headers=H(env, "plain")).status_code == 403
    ok = c.post("/api/v1/life/posts", data={"caption": "hi"}, files={"file": ("p.jpg", media["jpg"], "image/jpeg")}, headers=H(env, "star"))
    assert ok.status_code == 200, ok.text
    v = c.post("/api/v1/life/posts", data={"caption": ""}, files={"file": ("v.mp4", media["mp4"], "video/mp4")}, headers=H(env, "star"))
    assert v.status_code == 200, v.text
