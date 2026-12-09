"""The admin console API. Completely separate from the app's users: its own accounts,
password + authenticator code, short sessions, IP allow-list option and an audit log."""

from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import Response
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.config import settings
from app.database import get_db
from app.models.console import AdminAccount
from app.models.safety import UserReport
from app.models.user import User
from app.security import verify_password
from app.services import console as svc
from app.services import console_auth as ca
from app.services import promo as promo_svc
from app.services import verification as ver
from app.services.ratelimit import client_ip, guard

router = APIRouter(prefix="/console-api", tags=["console"])
_DUMMY_HASH = "$2b$12$C6UzMDM.H6dfI/f/IKcEeO5gGmbyAxe3f5PRhmqjK0kp5lL8pXk0y"   # makes unknown emails take as long as real ones


def _secret() -> str:
    return settings.CONSOLE_SECRET or (settings.SECRET_KEY + "|console")


def _allowed_ip(request: Request) -> None:
    allow = [i.strip() for i in settings.CONSOLE_ALLOWED_IPS.split(",") if i.strip()]
    if allow and client_ip(request) not in allow:
        raise HTTPException(404, "Not found")          # look like nothing is here


def current_admin(request: Request, db: Session = Depends(get_db)) -> AdminAccount:
    _allowed_ip(request)
    h = request.headers.get("authorization", "")
    admin_id = ca.read_token(h[7:], _secret()) if h.lower().startswith("bearer ") else None
    admin = db.get(AdminAccount, admin_id) if admin_id else None
    if not admin or not admin.is_active:
        raise HTTPException(401, "Please sign in again.")
    return admin


class LoginIn(BaseModel):
    email: str
    password: str
    code: str


@router.post("/login")
def login(data: LoginIn, request: Request, db: Session = Depends(get_db)):
    _allowed_ip(request)
    guard(request, "consolelogin", 10, 600)
    now = datetime.now(timezone.utc)
    a = db.query(AdminAccount).filter(AdminAccount.email == data.email.strip().lower()).first()
    bad = HTTPException(401, "Wrong email, password or code.")
    if not a or not a.is_active:
        verify_password(data.password, _DUMMY_HASH)
        raise bad
    if a.locked_until and (a.locked_until if a.locked_until.tzinfo else a.locked_until.replace(tzinfo=timezone.utc)) > now:
        raise HTTPException(423, "Too many attempts. Try again in a few minutes.")
    ok = verify_password(data.password, a.password_hash) and ca.verify_totp(a.totp_secret, data.code)
    if not ok:
        a.failed_attempts += 1
        if a.failed_attempts >= 5:
            a.locked_until, a.failed_attempts = now + timedelta(minutes=15), 0
        db.commit()
        svc.audit(db, a.email, "login_failed", ip=client_ip(request))
        raise bad
    a.failed_attempts, a.locked_until, a.last_login_at = 0, None, now
    db.commit()
    svc.audit(db, a.email, "login", ip=client_ip(request))
    return {"token": ca.make_token(a.id, _secret(), settings.CONSOLE_TOKEN_MINUTES * 60), "email": a.email,
            "expires_minutes": settings.CONSOLE_TOKEN_MINUTES}


@router.get("/overview")
def overview(admin=Depends(current_admin), db: Session = Depends(get_db)):
    return svc.overview(db)


@router.get("/users")
def users(q: str = "", filter: str = "all", page: int = 0, admin=Depends(current_admin), db: Session = Depends(get_db)):
    return svc.users(db, q, filter, page)


class ReasonIn(BaseModel):
    reason: str = ""


def _ban(db: Session, admin, request: Request, user_id: str, ban: bool, reason: str):
    u = db.get(User, user_id)
    if not u:
        raise HTTPException(404, "User not found")
    if u.role == "admin" and ban:
        raise HTTPException(409, "Administrator accounts cannot be banned here.")
    u.is_banned = ban
    db.commit()
    svc.audit(db, admin.email, "ban" if ban else "unban", u.username, {"reason": reason}, client_ip(request))
    return {"ok": True}


@router.post("/users/{user_id}/ban")
def ban(user_id: str, data: ReasonIn, request: Request, admin=Depends(current_admin), db: Session = Depends(get_db)):
    return _ban(db, admin, request, user_id, True, data.reason)


@router.post("/users/{user_id}/unban")
def unban(user_id: str, data: ReasonIn, request: Request, admin=Depends(current_admin), db: Session = Depends(get_db)):
    return _ban(db, admin, request, user_id, False, data.reason)


# ----------------------------------------------------------------- ads
def _run(fn, *a):
    try:
        return fn(*a)
    except promo_svc.PromoError as e:
        raise HTTPException(e.status_code, e.message)
    except ver.VerificationError as e:
        raise HTTPException(e.status_code, e.message)


@router.get("/ads")
def ads(status: str = "", admin=Depends(current_admin), db: Session = Depends(get_db)):
    return promo_svc.review_list(db, status or None)


@router.post("/ads/{cid}/approve")
def ad_approve(cid: str, request: Request, admin=Depends(current_admin), db: Session = Depends(get_db)):
    r = _run(promo_svc.approve, db, admin.email, cid)
    svc.audit(db, admin.email, "ad_approve", cid, ip=client_ip(request))
    return r


@router.post("/ads/{cid}/reject")
def ad_reject(cid: str, data: ReasonIn, request: Request, admin=Depends(current_admin), db: Session = Depends(get_db)):
    r = _run(promo_svc.reject, db, admin.email, cid, data.reason)
    svc.audit(db, admin.email, "ad_reject", cid, {"reason": data.reason}, client_ip(request))
    return r


@router.post("/ads/{cid}/refunded")
def ad_refunded(cid: str, request: Request, admin=Depends(current_admin), db: Session = Depends(get_db)):
    r = _run(promo_svc.mark_refunded, db, admin.email, cid)
    svc.audit(db, admin.email, "ad_refund_done", cid, ip=client_ip(request))
    return r


# --------------------------------------------------------- verification
@router.get("/verification")
def verification(status: str = "under_review", admin=Depends(current_admin), db: Session = Depends(get_db)):
    return ver.admin_list(db, status or None, 100, 0)


@router.get("/verification/{app_id}")
def verification_detail(app_id: str, admin=Depends(current_admin), db: Session = Depends(get_db)):
    return _run(ver.admin_detail, db, app_id)


@router.get("/verification-doc/{doc_id}")
def verification_doc(doc_id: str, request: Request, admin=Depends(current_admin), db: Session = Depends(get_db)):
    data, mime = _run(ver.admin_document, db, admin.id, doc_id)
    svc.audit(db, admin.email, "view_document", doc_id, ip=client_ip(request))
    return Response(content=data, media_type=mime, headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
                                                            "Content-Disposition": 'inline; filename="document"'})


@router.post("/verification/{app_id}/{action}")
def verification_decide(app_id: str, action: str, data: ReasonIn, request: Request,
                        admin=Depends(current_admin), db: Session = Depends(get_db)):
    r = _run(ver.admin_decide, db, admin.id, app_id, action.replace("-", "_"), data.reason)
    svc.audit(db, admin.email, f"verification_{action}", app_id, {"reason": data.reason}, client_ip(request))
    return r


# -------------------------------------------------------------- reports
@router.get("/reports")
def reports(status: str = "open", admin=Depends(current_admin), db: Session = Depends(get_db)):
    rows = db.query(UserReport).filter(UserReport.status == status).order_by(UserReport.created_at.desc()).limit(100).all()
    ids = {x for r in rows for x in (r.reporter_id, r.reported_user_id) if x}
    names = {u.id: u.username for u in db.query(User).filter(User.id.in_(ids)).all()} if ids else {}
    return [{"id": r.id, "type": r.target_type, "target_id": r.target_id, "reason": r.reason, "details": r.details,
             "reporter": names.get(r.reporter_id), "reported": names.get(r.reported_user_id),
             "reported_user_id": r.reported_user_id, "created_at": r.created_at.isoformat()} for r in rows]


class ResolveIn(BaseModel):
    action: str       # dismiss | actioned | ban


@router.post("/reports/{rid}/resolve")
def resolve(rid: str, data: ResolveIn, request: Request, admin=Depends(current_admin), db: Session = Depends(get_db)):
    r = db.get(UserReport, rid)
    if not r or data.action not in ("dismiss", "actioned", "ban"):
        raise HTTPException(404, "Not found")
    if data.action == "ban" and r.reported_user_id:
        t = db.get(User, r.reported_user_id)
        if t and t.role != "admin":
            t.is_banned = True
    r.status = "dismissed" if data.action == "dismiss" else "actioned"
    r.reviewed_by, r.reviewed_at = admin.id, datetime.now(timezone.utc)
    db.commit()
    svc.audit(db, admin.email, f"report_{data.action}", rid, ip=client_ip(request))
    return {"ok": True}


@router.get("/audit")
def audit(admin=Depends(current_admin), db: Session = Depends(get_db)):
    return svc.audit_list(db)
