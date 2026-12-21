#!/usr/bin/env python3
"""Move media that is stored in the database over to Cloudinary.

Run it on the server (Render > Shell) AFTER you set the three CLOUDINARY_*
environment variables and took a Neon backup branch:

    python scripts/migrate_media_to_cloudinary.py --dry-run     # shows what it would do
    python scripts/migrate_media_to_cloudinary.py --limit 5     # try a few first
    python scripts/migrate_media_to_cloudinary.py               # everything

* Links never change: /media/<id>.<ext> keeps working (it now redirects).
* One file at a time, each committed on its own, so you can stop and re-run it
  safely. Files already moved are skipped.
* A file's bytes are emptied from the database only AFTER Cloudinary confirmed it.
* Afterwards run  VACUUM FULL media_files;  in the Neon SQL editor to get the space back.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import func  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402

from app.models.cloud_media import CloudMedia  # noqa: E402
from app.models.safety import MediaFile  # noqa: E402
from app.services import cloud_media  # noqa: E402


def _kind(mime: str) -> str:
    return "image" if mime.startswith("image/") else "audio" if mime.startswith("audio/") else "video"


def migrate(db: Session, *, limit: int | None = None, dry_run: bool = False, log=print) -> dict:
    if not cloud_media.enabled():
        raise SystemExit("Cloudinary is not configured: set CLOUDINARY_CLOUD_NAME, CLOUDINARY_API_KEY and CLOUDINARY_API_SECRET.")
    already = db.query(CloudMedia.id)
    q = (db.query(MediaFile.id, MediaFile.ext, MediaFile.mime, MediaFile.size)
         .filter(func.length(MediaFile.data) > 0, ~MediaFile.id.in_(already))
         .order_by(MediaFile.created_at))
    if limit:
        q = q.limit(limit)
    todo = q.all()
    total_bytes = sum(r.size for r in todo)
    log(f"{len(todo)} file(s) to move, {total_bytes / 1048576:.1f} MB" + ("  (dry run: nothing will change)" if dry_run else ""))
    moved = failed = 0
    for i, (mid, ext, mime, size) in enumerate(todo, 1):
        if dry_run:
            log(f"  would move {mid}.{ext}  {size / 1024:.0f} kB")
            continue
        data = db.query(MediaFile.data).filter(MediaFile.id == mid).scalar()
        try:
            public_id, rtype, url = cloud_media.upload(bytes(data), mid, _kind(mime), f"{mid}.{ext}")
        except cloud_media.CloudError as e:
            failed += 1
            log(f"  [{i}/{len(todo)}] FAILED {mid}.{ext}: {e}")
            continue
        cloud_media.register(db, mid, public_id, rtype, url)
        db.query(MediaFile).filter(MediaFile.id == mid).update({"data": b""}, synchronize_session=False)
        db.commit()
        moved += 1
        log(f"  [{i}/{len(todo)}] moved {mid}.{ext}")
    log(f"done: moved {moved}, failed {failed}" + ("" if failed == 0 else "  (run it again to retry the failed ones)"))
    return {"found": len(todo), "moved": moved, "failed": failed}


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--limit", type=int)
    a = ap.parse_args()
    from app.database import SessionLocal
    with SessionLocal() as s:
        migrate(s, limit=a.limit, dry_run=a.dry_run)
