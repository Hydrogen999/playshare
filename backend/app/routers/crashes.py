"""The app reports its own errors here; admins read them."""
import hashlib
import re
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.database import get_db
from app.models.safety import AppCrash
from app.services.admin_deps import AdminContext, require_perm
from app.services.ratelimit import guard, hit

router = APIRouter(prefix="/api/v1", tags=["crashes"])

PRIVATE = re.compile(r"[\w.+-]+@[\w-]+\.\w+|eyJ[\w-]+\.[\w.-]+|token=[^&\s]+|\d{6,}")


def scrub(text: str) -> str:
    return PRIVATE.sub("[hidden]", text)


class CrashIn(BaseModel):
    error: str = Field(max_length=2000)
    stack: str = Field("", max_length=8000)
    version: str = Field("", max_length=30)
    platform: str = Field("", max_length=20)


@router.post("/crashes")
def report(data: CrashIn, request: Request, db: Session = Depends(get_db)):
    """Open to signed-out apps too, so it is tightly limited."""
    guard(request, "crash", 30, 3600)
    error, stack = scrub(data.error)[:300], scrub(data.stack)[:3000]
    top = "\n".join(stack.splitlines()[:3])
    key = hashlib.sha1(f"{data.version}|{error}|{top}".encode()).hexdigest()
    row = db.get(AppCrash, key)
    if row:
        row.count += 1
        row.last_seen = datetime.now(timezone.utc)
    elif hit("crash:new", 100, 3600) and db.query(AppCrash).count() < 2000:
        db.add(AppCrash(id=key, error=error, stack=stack, version=data.version, platform=data.platform))
    db.commit()
    return {"ok": True}


@router.get("/admin/crashes")
def list_crashes(ctx: AdminContext = Depends(require_perm("overview.read")), db: Session = Depends(get_db)):
    rows = db.query(AppCrash).order_by(AppCrash.last_seen.desc()).limit(100).all()
    return [{k: getattr(r, k) for k in ("id", "error", "stack", "version", "platform", "count")}
            | {"last_seen": r.last_seen.isoformat()} for r in rows]


@router.delete("/admin/crashes/{crash_id}")
def clear_crash(crash_id: str, ctx: AdminContext = Depends(require_perm("reports.resolve")), db: Session = Depends(get_db)):
    db.query(AppCrash).filter(AppCrash.id == crash_id).delete()
    db.commit()
    return {"ok": True}
