"""Cloudinary hosting: upload, redirect, fallback, cleanup queue, migration.
Cloudinary's network calls are replaced by a fake, so no account is needed.
Run:  pytest tests/test_cloud_media.py -q"""
import base64
import hashlib
import importlib.util
import os
from pathlib import Path

import pytest

os.environ.setdefault("DATABASE_URL", "sqlite:///./_pytest_unused.db")
os.environ.setdefault("SECRET_KEY", "dev-secret-test")

import requests                                                # noqa: E402
from fastapi import FastAPI, Header                            # noqa: E402
from fastapi.testclient import TestClient                      # noqa: E402
from sqlalchemy import create_engine                           # noqa: E402
from sqlalchemy.orm import sessionmaker                        # noqa: E402
from sqlalchemy.pool import StaticPool                         # noqa: E402

from app import models                                         # noqa: F401,E402
from app.database import Base, get_db                          # noqa: E402
from app.deps import get_current_user                          # noqa: E402
from app.models.cloud_media import CloudDeleteQueue, CloudMedia  # noqa: E402
from app.models.reel_meta import ReelMeta                      # noqa: E402
from app.models.reels import Reel                              # noqa: E402
from app.models.safety import MediaFile                        # noqa: E402
from app.models.user import User                               # noqa: E402
from app.routers import media as media_router, reels           # noqa: E402
from app.services import cloud_media                           # noqa: E402
from app.services.media import save_media                      # noqa: E402

PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")
ENV = {"CLOUDINARY_CLOUD_NAME": "democloud", "CLOUDINARY_API_KEY": "key123", "CLOUDINARY_API_SECRET": "s3cret"}


class FakeCloud:
    """Stands in for requests.post to api.cloudinary.com."""
    def __init__(self):
        self.calls, self.fail_upload, self.fail_destroy, self.status = [], None, False, 200

    def post(self, url, data=None, files=None, timeout=None):
        self.calls.append((url, dict(data or {}), files))
        resp = requests.Response()
        if self.fail_upload == "network" and url.endswith("/upload"):
            raise requests.ConnectionError("down")
        if url.endswith("/upload"):
            resp.status_code = self.status
            kind = url.split("/")[-2]
            resp._content = (b'{"secure_url": "https://res.cloudinary.com/democloud/%s/upload/v1/%s.x"}' % (kind.encode(), data["public_id"].encode())
                             if self.status == 200 else b'{"error": {"message": "Invalid API key"}}')
        else:
            resp.status_code = 200
            resp._content = b'{"result": "%s"}' % (b"error" if self.fail_destroy else b"ok")
        return resp


@pytest.fixture()
def cloud(monkeypatch):
    for k, v in ENV.items():
        monkeypatch.setenv(k, v)
    fake = FakeCloud()
    monkeypatch.setattr(requests, "post", fake.post)
    return fake


@pytest.fixture()
def env():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    app = FastAPI()
    app.include_router(media_router.router)
    app.include_router(reels.router)

    def _db():
        s = Session()
        try:
            yield s
        finally:
            s.close()

    from fastapi import Depends
    app.dependency_overrides[get_db] = _db
    app.dependency_overrides[get_current_user] = lambda x_user=Header(...), db=Depends(_db): db.get(User, x_user)
    media_router.SessionLocal = Session
    s = Session()
    u = User(email="a@x.io", username="alice", password_hash="x")
    s.add(u); s.commit()
    yield {"c": TestClient(app), "S": Session, "uid": u.id}
    engine.dispose()


def _legacy(S, uid, data=PNG, mid="a" * 32):
    with S() as s:
        s.add(MediaFile(id=mid, owner_id=uid, mime="image/png", ext="png", size=len(data), data=data)); s.commit()
    return mid


def test_signature_matches_cloudinarys_documented_example():
    p = {"eager": "w_400,h_300,c_pad|w_260,h_200,c_crop", "public_id": "sample_image", "timestamp": "1315060510"}
    assert cloud_media.sign(p, "abcd") == "bfd09f95f331f558cbd1320e67aa8d488770583e"


def test_config_from_separate_vars_url_or_nothing(monkeypatch):
    for k in list(ENV) + ["CLOUDINARY_URL"]:
        monkeypatch.delenv(k, raising=False)
    assert cloud_media.config() is None and not cloud_media.enabled()
    monkeypatch.setenv("CLOUDINARY_CLOUD_NAME", "only-a-name")
    assert cloud_media.config() is None                                   # incomplete keys do not switch it on
    monkeypatch.setenv("CLOUDINARY_URL", "cloudinary://K1:S1@mycloud")
    c = cloud_media.config()
    assert (c.cloud, c.key, c.secret) == ("mycloud", "K1", "S1")


def test_without_keys_nothing_changes(env, monkeypatch):
    for k in list(ENV) + ["CLOUDINARY_URL"]:
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(requests, "post", lambda *a, **k: pytest.fail("must not call Cloudinary"))
    with env["S"]() as s:
        url = save_media(s, env["uid"], PNG, "a.png"); s.commit()
        mid = url[7:].split(".")[0]
        assert s.get(MediaFile, mid).data == PNG and s.get(CloudMedia, mid) is None


def test_upload_is_signed_and_bytes_leave_the_database(env, cloud):
    with env["S"]() as s:
        url = save_media(s, env["uid"], PNG, "a.png"); s.commit()
        mid = url[7:].split(".")[0]
        row, cm = s.get(MediaFile, mid), s.get(CloudMedia, mid)
        assert url == f"/media/{mid}.png" and row.data == b"" and row.size == len(PNG) and row.mime == "image/png"
        assert cm.public_id == f"playsphere/{mid}" and cm.resource_type == "image" and cm.url.startswith("https://res.cloudinary.com/democloud/image/")
    (u, body, files), = cloud.calls
    assert u == "https://api.cloudinary.com/v1_1/democloud/image/upload" and body["api_key"] == "key123"
    expect = hashlib.sha1(f"public_id=playsphere/{mid}&timestamp={body['timestamp']}s3cret".encode()).hexdigest()
    assert body["signature"] == expect and "s3cret" not in str(body) and files["file"][1] == PNG


@pytest.mark.parametrize("how", ["network", "refused"])
def test_cloudinary_down_falls_back_to_the_database(env, cloud, how):
    if how == "network":
        cloud.fail_upload = "network"
    else:
        cloud.status = 401
    with env["S"]() as s:
        url = save_media(s, env["uid"], PNG, "a.png"); s.commit()
        mid = url[7:].split(".")[0]
        assert s.get(MediaFile, mid).data == PNG and s.get(CloudMedia, mid) is None      # the upload is not lost


def test_media_link_redirects_to_cloudinary_and_old_files_still_work(env, cloud):
    with env["S"]() as s:
        url = save_media(s, env["uid"], PNG, "a.png"); s.commit()
    r = env["c"].get(url, follow_redirects=False)
    assert r.status_code == 302 and r.headers["location"].startswith("https://res.cloudinary.com/democloud/image/")
    old = _legacy(env["S"], env["uid"])
    r = env["c"].get(f"/media/{old}.png")
    assert r.status_code == 200 and r.content == PNG
    assert env["c"].get("/media/" + "b" * 32 + ".png").status_code == 404


def test_deleting_a_reel_removes_its_cloudinary_files(env, cloud):
    c = env["c"]
    with env["S"]() as s:
        video = save_media(s, env["uid"], b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 64, "v.mp4"); cover = save_media(s, env["uid"], PNG, "c.png")
        r = Reel(user_id=env["uid"], caption="x", media_url=video, allow_download=True); s.add(r); s.flush()
        s.add(ReelMeta(reel_id=r.id, cover_url=cover)); s.commit(); rid = r.id
    assert c.delete(f"/api/v1/reels/{rid}", headers={"X-User": env["uid"]}).status_code == 200
    with env["S"]() as s:
        assert s.query(CloudMedia).count() == 0 and s.query(MediaFile).count() == 0
        assert {q.resource_type for q in s.query(CloudDeleteQueue).all()} == {"video", "image"}
        cloud.calls.clear()
        assert cloud_media.run_delete_queue(s) == {"deleted": 2, "failed": 0}
        assert s.query(CloudDeleteQueue).count() == 0
    assert sorted(u.split("/")[-2] for u, *_ in cloud.calls) == ["image", "video"] and all(u.endswith("/destroy") for u, *_ in cloud.calls)
    assert all("signature" in b and "s3cret" not in str(b) for _, b, _f in cloud.calls)


def test_failed_deletes_are_retried_then_dropped(env, cloud):
    with env["S"]() as s:
        s.add(CloudDeleteQueue(public_id="playsphere/zzz", resource_type="image")); s.commit()
        cloud.fail_destroy = True
        assert cloud_media.run_delete_queue(s) == {"deleted": 0, "failed": 1}
        assert s.get(CloudDeleteQueue, "playsphere/zzz").attempts == 1                  # kept for the next run
        cloud.fail_destroy = False
        assert cloud_media.run_delete_queue(s)["deleted"] == 1 and s.query(CloudDeleteQueue).count() == 0
        s.add(CloudDeleteQueue(public_id="playsphere/old", resource_type="image", attempts=cloud_media.MAX_DELETE_ATTEMPTS - 1)); s.commit()
        cloud.fail_destroy = True
        cloud_media.run_delete_queue(s)
        assert s.query(CloudDeleteQueue).count() == 0                                   # gave up after the limit


def _migrate_module():
    spec = importlib.util.spec_from_file_location("mig", Path(__file__).resolve().parents[1] / "scripts" / "migrate_media_to_cloudinary.py")
    m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
    return m


def test_migration_moves_old_files_safely_and_can_be_rerun(env, cloud):
    mig = _migrate_module()
    ids = [_legacy(env["S"], env["uid"], PNG, c * 32) for c in "123"]
    with env["S"]() as s:
        assert mig.migrate(s, dry_run=True, log=lambda *_: None)["found"] == 3
        assert s.query(CloudMedia).count() == 0 and s.get(MediaFile, ids[0]).data == PNG        # a dry run changes nothing
        assert not cloud.calls
        calls = {"n": 0}
        real = cloud.post
        def flaky(url, **kw):
            if url.endswith("/upload"):
                calls["n"] += 1
                if calls["n"] == 2:
                    raise requests.ConnectionError("blip")
            return real(url, **kw)
        requests.post = flaky
        res = mig.migrate(s, log=lambda *_: None)
        assert res == {"found": 3, "moved": 2, "failed": 1}
        failed = [i for i in ids if s.get(CloudMedia, i) is None]
        assert len(failed) == 1 and s.get(MediaFile, failed[0]).data == PNG                      # not emptied unless confirmed
        assert all(s.get(MediaFile, i).data == b"" for i in ids if i not in failed)
        res = mig.migrate(s, log=lambda *_: None)                                                # re-run picks up only the failed one
        assert res == {"found": 1, "moved": 1, "failed": 0}
        assert mig.migrate(s, log=lambda *_: None)["found"] == 0
    assert env["c"].get(f"/media/{ids[0]}.png", follow_redirects=False).status_code == 302      # same link as before
