from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.database import get_db
from app.deps import get_current_user
from app.models.user import User
from app.services import checkout as co
from app.services import promo as svc
from app.services import promo_rules as rules
from app.services.media import MAX_ANY
from app.services.ratelimit import guard

router = APIRouter(prefix="/api/v1/promo", tags=["promotion"])


def _run(fn, *a, **kw):
    try:
        return fn(*a, **kw)
    except svc.PromoError as e:
        raise HTTPException(e.status_code, e.message)
    except co.CheckoutError as e:
        raise HTTPException(e.status_code, e.message)


@router.get("/packages")
def packages(me: User = Depends(get_current_user)):
    return {"packages": rules.packages_public(), "skip_after": rules.SKIP_AFTER_SECONDS,
            "max_video_seconds": rules.MAX_VIDEO_SECONDS, "cta_types": [
                {"id": k, "label": v} for k, v in rules.CTA_LABELS.items()]}


@router.get("/campaigns")
def mine(me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return svc.list_mine(db, me)


@router.post("/campaigns")
async def create(request: Request, business_name: str = Form(...), title: str = Form(...), cta_type: str = Form(...),
                 cta_value: str = Form(...), package: str = Form(...), countries: str = Form(""),
                 file: UploadFile = File(...), me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    guard(request, "promocreate", 15, 3600, me.id)
    data = await file.read(MAX_ANY + 1)
    form = {"business_name": business_name, "title": title, "cta_type": cta_type, "cta_value": cta_value,
            "package": package, "countries": [c for c in countries.split("|") if c.strip()]}
    return _run(svc.create_campaign, db, me, form, data, file.filename or "")


@router.get("/campaigns/{cid}")
def one(cid: str, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return _run(svc.get_mine, db, me, cid)


@router.delete("/campaigns/{cid}")
def delete(cid: str, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _run(svc.delete_unpaid, db, me, cid)
    return {"ok": True}


@router.post("/campaigns/{cid}/pause")
def pause(cid: str, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return _run(svc.set_paused, db, me, cid, True)


@router.post("/campaigns/{cid}/resume")
def resume(cid: str, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return _run(svc.set_paused, db, me, cid, False)


class PayIn(BaseModel):
    method: str


@router.post("/campaigns/{cid}/pay")
def pay(cid: str, data: PayIn, request: Request, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    guard(request, "promopay", 30, 3600, me.id)
    return _run(co.create, db, me, "ads", cid, data.method)


# ----------------------------------------------- what free users see
@router.get("/ads/next")
def next_ad(placement: str = "reels", last_id: str | None = None, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return {"ad": svc.next_ad(db, me, placement if placement in ("reels", "stories") else "reels", last_id)}


class EventIn(BaseModel):
    kind: str
    placement: str = ""


@router.post("/ads/{cid}/event")
def event(cid: str, data: EventIn, request: Request, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    guard(request, "adevent", 600, 3600, me.id)
    return _run(svc.record_event, db, me, cid, data.kind, data.placement)
