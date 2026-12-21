"""Cloudinary hosting for uploaded media.

Switched on ONLY when Cloudinary keys are set in the environment:
    CLOUDINARY_CLOUD_NAME, CLOUDINARY_API_KEY, CLOUDINARY_API_SECRET
(or the single CLOUDINARY_URL=cloudinary://KEY:SECRET@CLOUD that Cloudinary's dashboard shows).
With no keys the app behaves exactly as before (files stored in the database).

Why: files served from /media used to travel through the web server, which used
up the host's monthly bandwidth. Now /media/<id> answers with a small redirect
and Cloudinary's network delivers the bytes.
"""

from __future__ import annotations

import hashlib
import logging
import os
import time
from dataclasses import dataclass
from urllib.parse import urlparse

import requests
from sqlalchemy.orm import Session

from app.models.cloud_media import CloudDeleteQueue, CloudMedia

log = logging.getLogger("cloud_media")
TIMEOUT_S = 120
MAX_DELETE_ATTEMPTS = 8


@dataclass(frozen=True)
class CloudConfig:
    cloud: str
    key: str
    secret: str
    folder: str = "playsphere"


def config() -> CloudConfig | None:
    """Read from the environment at call time (so tests and redeploys pick changes up)."""
    folder = os.environ.get("CLOUDINARY_FOLDER", "playsphere").strip("/ ") or "playsphere"
    cloud = os.environ.get("CLOUDINARY_CLOUD_NAME", "").strip()
    key = os.environ.get("CLOUDINARY_API_KEY", "").strip()
    secret = os.environ.get("CLOUDINARY_API_SECRET", "").strip()
    url = os.environ.get("CLOUDINARY_URL", "").strip()
    if url and not (cloud and key and secret):
        u = urlparse(url)
        if u.scheme == "cloudinary" and u.username and u.password and u.hostname:
            cloud, key, secret = u.hostname, u.username, u.password
    if cloud and key and secret:
        return CloudConfig(cloud, key, secret, folder)
    return None


def enabled() -> bool:
    return config() is not None


def resource_type_for(kind: str) -> str:
    """Cloudinary stores audio under 'video'."""
    return "image" if kind == "image" else "video" if kind in ("video", "audio") else "raw"


def sign(params: dict[str, str], secret: str) -> str:
    """Cloudinary's signature: SHA-1 of 'k=v&k=v' (keys sorted, empty values skipped) + the secret."""
    to_sign = "&".join(f"{k}={params[k]}" for k in sorted(params) if params[k] not in ("", None))
    return hashlib.sha1((to_sign + secret).encode()).hexdigest()


class CloudError(Exception):
    pass


def upload(data: bytes, mid: str, kind: str, filename: str = "file") -> tuple[str, str, str]:
    """Send one file to Cloudinary. Returns (public_id, resource_type, https url)."""
    cfg = config()
    if cfg is None:
        raise CloudError("Cloudinary is not configured.")
    rtype = resource_type_for(kind)
    public_id = f"{cfg.folder}/{mid}"
    params = {"public_id": public_id, "timestamp": str(int(time.time()))}
    body = {**params, "api_key": cfg.key, "signature": sign(params, cfg.secret)}
    try:
        r = requests.post(f"https://api.cloudinary.com/v1_1/{cfg.cloud}/{rtype}/upload",
                          data=body, files={"file": (filename or "file", data)}, timeout=TIMEOUT_S)
    except requests.RequestException as e:
        raise CloudError(f"Could not reach Cloudinary: {e.__class__.__name__}") from None
    if r.status_code != 200:
        try:
            msg = r.json().get("error", {}).get("message", "")
        except ValueError:
            msg = ""
        raise CloudError(f"Cloudinary refused the upload ({r.status_code}) {msg}"[:200])
    try:
        url = r.json()["secure_url"]
    except (ValueError, KeyError):
        raise CloudError("Cloudinary sent an unexpected reply.") from None
    return public_id, rtype, url


def destroy(public_id: str, rtype: str) -> bool:
    """Delete one file. True when it is gone (including 'not found')."""
    cfg = config()
    if cfg is None:
        return False
    params = {"public_id": public_id, "timestamp": str(int(time.time()))}
    body = {**params, "api_key": cfg.key, "signature": sign(params, cfg.secret)}
    try:
        r = requests.post(f"https://api.cloudinary.com/v1_1/{cfg.cloud}/{rtype}/destroy", data=body, timeout=30)
        return r.status_code == 200 and r.json().get("result") in ("ok", "not found")
    except (requests.RequestException, ValueError):
        return False


# ------------------------------------------------------------------ bookkeeping
def get_url(db: Session, mid: str) -> str | None:
    row = db.get(CloudMedia, mid)
    return row.url if row else None


def register(db: Session, mid: str, public_id: str, rtype: str, url: str) -> None:
    db.add(CloudMedia(id=mid, public_id=public_id, resource_type=rtype, url=url))


def forget_ids(db: Session, mids: list[str]) -> None:
    """Call right BEFORE deleting media_files rows: queues the matching Cloudinary
    files for deletion and removes their lookup rows. Does not commit."""
    if not mids:
        return
    for row in db.query(CloudMedia).filter(CloudMedia.id.in_(mids)).all():
        if db.get(CloudDeleteQueue, row.public_id) is None:
            db.add(CloudDeleteQueue(public_id=row.public_id, resource_type=row.resource_type))
        db.delete(row)


def forget_owner(db: Session, owner_id: str) -> None:
    from app.models.safety import MediaFile
    forget_ids(db, [m for (m,) in db.query(MediaFile.id).filter(MediaFile.owner_id == owner_id).all()])


def run_delete_queue(db: Session, limit: int = 50) -> dict:
    """Delete queued Cloudinary files. Safe to run any time, as often as you like."""
    done = failed = 0
    for q in db.query(CloudDeleteQueue).order_by(CloudDeleteQueue.created_at).limit(limit).all():
        if destroy(q.public_id, q.resource_type):
            db.delete(q)
            done += 1
        else:
            q.attempts += 1
            failed += 1
            if q.attempts >= MAX_DELETE_ATTEMPTS:
                log.warning("giving up deleting %s from Cloudinary after %s tries", q.public_id, q.attempts)
                db.delete(q)
    db.commit()
    return {"deleted": done, "failed": failed}
