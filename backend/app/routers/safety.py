import secrets
from collections import Counter
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from app.database import get_db
from app.models.engagement import UserDay
from app.models.market import Order, Shop
from app.deps import get_current_user
from app.services import admin_auth, gemini, report_triage
from app.services.admin_deps import AdminContext, require_perm, require_perm_user
from app.models.push import DeviceToken, PushSettings
from app.models.safety import (
    EmailCode, MediaFile, ReportTriage, SafetyFlag, UserBlock, UserPhoto, UserReport, UserSafety,
)
from app.models.social import (
    ChatGroupMember, DirectMessage, Friendship, MessageReaction, Notification, Status, StatusView,
)
from app.models.user import User
from app.models.verification import VerificationDocument
from app.security import hash_password, verify_password
from app.services.ratelimit import guard
from app.services.safety import get_safety, peek_safety
from app.services.safety_rules import MIN_AGE, PRIVACY, parse_birthday
from app.services.userextra import photos_bulk
from fastapi import Request

router = APIRouter(prefix="/api/v1/safety", tags=["safety"])

REASONS = {"spam", "harassment", "hate", "nudity", "violence", "scam", "impersonation", "underage", "self_harm", "other"}


# --------------------------------------------------------------- blocking
@router.post("/block/{user_id}")
def block_user(user_id: str, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    if user_id == me.id:
        raise HTTPException(400, "You cannot block yourself.")
    if not db.get(User, user_id):
        raise HTTPException(404, "User not found.")
    if not db.get(UserBlock, (me.id, user_id)):
        db.add(UserBlock(blocker_id=me.id, blocked_id=user_id))
    # Blocking also ends the friendship and drops pending requests.
    db.query(Friendship).filter(
        or_((Friendship.requester_id == me.id) & (Friendship.addressee_id == user_id),
            (Friendship.requester_id == user_id) & (Friendship.addressee_id == me.id))
    ).delete(synchronize_session=False)
    from app.services.follow import remove_between
    remove_between(db, me.id, user_id)       # nobody follows anybody after a block
    from app.services.live_location import end_between
    end_between(db, me.id, user_id)          # and nobody sees anybody's live location
    db.commit()
    return {"ok": True}


@router.delete("/block/{user_id}")
def unblock_user(user_id: str, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    db.query(UserBlock).filter(UserBlock.blocker_id == me.id, UserBlock.blocked_id == user_id).delete()
    db.commit()
    return {"ok": True}


@router.get("/blocks")
def list_blocks(me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    rows = db.query(UserBlock).filter(UserBlock.blocker_id == me.id).order_by(UserBlock.created_at.desc()).all()
    ids = [r.blocked_id for r in rows]
    users = {u.id: u for u in db.query(User).filter(User.id.in_(ids)).all()} if ids else {}
    photos = photos_bulk(db, ids)
    return [{"id": i, "username": users[i].username if i in users else "unknown",
             "avatar_id": users[i].profile.avatar_id if i in users and users[i].profile else "default",
             "avatar_url": photos.get(i)} for i in ids]


# --------------------------------------------------------------- reporting
class ReportIn(BaseModel):
    target_type: str
    target_id: str
    reason: str
    details: str = ""


@router.post("/report")
def report(data: ReportIn, request: Request, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    guard(request, "report", 20, 24 * 3600, me.id)
    if data.target_type not in ("user", "message", "status", "post", "reel", "comment"):
        raise HTTPException(400, "Unknown report type.")
    reason = data.reason.strip().lower().replace(" ", "_")[:40]
    if reason not in REASONS:
        reason = "other"
    details = data.details.strip()[:1000]

    reported: str | None = None
    if data.target_type == "user":
        if not db.get(User, data.target_id):
            raise HTTPException(404, "User not found.")
        reported = data.target_id
    elif data.target_type == "message":
        m = db.get(DirectMessage, data.target_id)
        if not m:
            raise HTTPException(404, "Message not found.")
        in_dm = me.id in (m.sender_id, m.recipient_id)
        in_group = bool(m.group_id) and db.get(ChatGroupMember, (m.group_id, me.id)) is not None
        if not (in_dm or in_group):          # you can only report what you could see
            raise HTTPException(404, "Message not found.")
        reported = m.sender_id
    elif data.target_type == "reel":
        from app.models.reels import Reel
        rl = db.get(Reel, data.target_id)
        if not rl:
            raise HTTPException(404, "Reel not found.")
        reported = rl.user_id
    elif data.target_type == "comment":
        from app.models.reels import ReelComment
        cm = db.get(ReelComment, data.target_id)
        if not cm:
            raise HTTPException(404, "Comment not found.")
        reported = cm.user_id
    elif data.target_type == "post":
        from app.models.life import LifePost
        lp = db.get(LifePost, data.target_id)
        if not lp:
            raise HTTPException(404, "Post not found.")
        reported = lp.user_id
    else:
        s = db.get(Status, data.target_id)
        if not s:
            raise HTTPException(404, "Status not found.")
        reported = s.user_id
    if reported == me.id:
        raise HTTPException(400, "You cannot report yourself.")

    dup = db.query(UserReport).filter(UserReport.reporter_id == me.id, UserReport.target_type == data.target_type,
                                      UserReport.target_id == data.target_id, UserReport.status == "open").first()
    if not dup:
        db.add(UserReport(reporter_id=me.id, target_type=data.target_type, target_id=data.target_id,
                          reported_user_id=reported, reason=reason, details=details))
        db.commit()
        from app.services.report_watch import check
        check(db, reported)
    return {"ok": True}


@router.get("/admin/reports")
def admin_reports(status: str = "open", limit: int = 50, admin: User = Depends(require_perm_user("reports.read")), db: Session = Depends(get_db)):
    rows = db.query(UserReport).filter(UserReport.status == status).order_by(UserReport.created_at.desc()).limit(min(limit, 200)).all()
    names = {u.id: u.username for u in db.query(User).filter(User.id.in_({x for r in rows for x in (r.reporter_id, r.reported_user_id) if x})).all()} if rows else {}
    ai = {t.report_id: t for t in db.query(ReportTriage).filter(ReportTriage.report_id.in_([r.id for r in rows])).all()} if rows else {}

    def rank(r):      # urgent first; not yet rated sits above medium so it is not buried
        if r.reason in report_triage.URGENT:
            return 0
        return {"high": 0, "medium": 2, "low": 3}.get(ai[r.id].severity, 1) if r.id in ai else 1

    rows.sort(key=rank)
    return [{"ai_severity": ai[r.id].severity if r.id in ai else None,
             "ai_note": ai[r.id].note if r.id in ai else "",
             "id": r.id, "target_type": r.target_type, "target_id": r.target_id, "reason": r.reason, "details": r.details,
             "reporter": names.get(r.reporter_id), "reported_user_id": r.reported_user_id,
             "reported": names.get(r.reported_user_id), "created_at": r.created_at.isoformat()} for r in rows]


@router.post("/admin/reports/triage")
def admin_triage(ctx: AdminContext = Depends(require_perm("reports.resolve")), db: Session = Depends(get_db)):
    if not gemini.api_key():
        raise HTTPException(503, "Add GEMINI_API_KEY in Render first.")
    try:
        return report_triage.run(db)
    except gemini.GeminiError:
        raise HTTPException(502, "Gemini could not sort the reports. Try again.")


@router.get("/admin/flags")
def admin_flags(ctx: AdminContext = Depends(require_perm("chats.review")), db: Session = Depends(get_db)):
    """The list shows who and what kind only. Message text needs opening a flag."""
    rows = db.query(SafetyFlag).filter(SafetyFlag.status == "open").order_by(SafetyFlag.severity, SafetyFlag.created_at.desc()).limit(100).all()
    ids = {x for f in rows for x in (f.sender_id, f.recipient_id)}
    names = {u.id: u.username for u in db.query(User).filter(User.id.in_(ids)).all()} if ids else {}
    return [{"id": f.id, "kind": f.kind, "severity": f.severity, "sender_id": f.sender_id,
             "sender": names.get(f.sender_id), "recipient": names.get(f.recipient_id),
             "created_at": f.created_at.isoformat()} for f in rows]


@router.post("/admin/flags/{flag_id}/open")
def admin_open_flag(flag_id: str, ctx: AdminContext = Depends(require_perm("chats.review")), db: Session = Depends(get_db)):
    ctx.require_fresh()
    f = db.get(SafetyFlag, flag_id)
    if not f:
        raise HTTPException(404, "Flag not found.")
    pair = or_((DirectMessage.sender_id == f.sender_id) & (DirectMessage.recipient_id == f.recipient_id),
               (DirectMessage.sender_id == f.recipient_id) & (DirectMessage.recipient_id == f.sender_id))
    base = db.query(DirectMessage).filter(pair, DirectMessage.group_id.is_(None))
    hit_msg = db.get(DirectMessage, f.message_id)
    rows = []
    if hit_msg:       # only the messages around the flagged one, not the whole history
        before = base.filter(DirectMessage.created_at <= hit_msg.created_at).order_by(DirectMessage.created_at.desc()).limit(11).all()
        after = base.filter(DirectMessage.created_at > hit_msg.created_at).order_by(DirectMessage.created_at).limit(10).all()
        rows = before[::-1] + after
    admin_auth.log_event(db, "flagged_chat_viewed", user_id=ctx.user.id, ok=True, detail=f"flag {f.id}")
    return {"excerpt": f.excerpt, "messages": [
        {"from_sender": m.sender_id == f.sender_id, "text": m.content or "[media]", "flagged": m.id == f.message_id} for m in rows]}


@router.get("/admin/numbers")
def safety_numbers(days: int = 30, ctx: AdminContext = Depends(require_perm("overview.read")), db: Session = Depends(get_db)):
    """Totals only, safe to show in a pitch: no names and no message text."""
    days = max(1, min(days, 365))
    now = datetime.now(timezone.utc)
    since = now - timedelta(days=days)
    flags = db.query(SafetyFlag.status, SafetyFlag.kind).filter(SafetyFlag.created_at >= since).all()
    by = Counter(s for s, _ in flags)
    reviewed = by["real"] + by["false"]
    active = (db.query(UserDay.user_id, func.count(UserDay.day))
              .filter(UserDay.day >= since.strftime("%Y-%m-%d")).group_by(UserDay.user_id).all())
    return {
        "days": days, "flags": len(flags), "waiting": by["open"], "real": by["real"], "false_alarms": by["false"],
        "correct_percent": round(100 * by["real"] / reviewed) if reviewed else None,
        "by_kind": dict(Counter(k for _, k in flags)),
        "reports": db.query(UserReport).filter(UserReport.created_at >= since).count(),
        "active_users": len(active), "came_back": sum(1 for _, n in active if n > 1),
        "approved_shops": db.query(Shop).filter(Shop.status == "approved").count(),
        "completed_orders": db.query(Order).filter(Order.status == "received", Order.created_at >= since).count(),
    }


@router.post("/admin/flags/{flag_id}/close")
def admin_close_flag(flag_id: str, real: bool, ctx: AdminContext = Depends(require_perm("chats.review")), db: Session = Depends(get_db)):
    f = db.get(SafetyFlag, flag_id)
    if not f:
        raise HTTPException(404, "Flag not found.")
    f.status = "real" if real else "false"
    db.commit()
    admin_auth.log_event(db, "flag_closed", user_id=ctx.user.id, ok=True, detail=f"flag {f.id}")
    return {"ok": True}


class ResolveIn(BaseModel):
    action: str          # dismiss | actioned | ban


@router.post("/admin/reports/{report_id}/resolve")
def admin_resolve(report_id: str, data: ResolveIn, ctx: AdminContext = Depends(require_perm("reports.resolve")), db: Session = Depends(get_db)):
    admin = ctx.user
    if data.action == "ban":
        if not ctx.has("users.ban"):
            raise HTTPException(403, "You don't have permission to do that.")
        ctx.require_fresh()                      # banning needs a recent 2FA code
    r = db.get(UserReport, report_id)
    if not r:
        raise HTTPException(404, "Report not found.")
    if data.action not in ("dismiss", "actioned", "ban"):
        raise HTTPException(400, "Unknown action.")
    if data.action == "ban" and r.reported_user_id:
        target = db.get(User, r.reported_user_id)
        if target and target.role != "admin":
            target.is_banned = True
            from app.models.admin_log import AdminAction          # keep a record of every ban
            db.add(AdminAction(admin_id=admin.id, action="ban", target_id=target.id, details=f"via report {report_id[:8]}"))
    r.status = "dismissed" if data.action == "dismiss" else "actioned"
    r.reviewed_by, r.reviewed_at = admin.id, datetime.now(timezone.utc)
    db.commit()
    return {"ok": True}


# ----------------------------------------------------------------- privacy
def _privacy_payload(db: Session, uid: str) -> dict:
    p = peek_safety(db, uid)
    out = {k: p[k] for k in PRIVACY}
    out["has_birthday"] = p["birth_month"] is not None
    out["birthday_month"] = p["birth_month"]
    out["birthday_day"] = p["birth_day"]
    return out


@router.get("/privacy")
def get_privacy(me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return _privacy_payload(db, me.id)


@router.post("/privacy")
def set_privacy(changes: dict[str, str], me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    row = get_safety(db, me.id)
    for key, value in changes.items():
        spec = PRIVACY.get(key)
        if not spec:
            continue
        col, allowed_values, _default = spec
        if value not in allowed_values:
            raise HTTPException(400, f"Invalid value for {key}.")
        setattr(row, col, value)
    db.commit()
    return _privacy_payload(db, me.id)


class BirthdayIn(BaseModel):
    month: int
    day: int
    year: int


@router.post("/birthday")
def set_birthday(data: BirthdayIn, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    row = get_safety(db, me.id)
    if row.birth_month is not None:
        raise HTTPException(409, "Your birthday is already set. Contact support to change it.")
    try:
        d = parse_birthday(data.month, data.day, data.year)
    except ValueError as e:
        raise HTTPException(400, str(e))
    row.birth_month, row.birth_day, row.birth_year = d.month, d.day, d.year
    db.commit()
    return {"ok": True}


# ---------------------------------------------------------- delete account
class DeleteIn(BaseModel):
    password: str


@router.post("/delete-account")
def delete_account(data: DeleteIn, request: Request, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    guard(request, "delete", 5, 3600, me.id)
    if not verify_password(data.password, me.password_hash):
        raise HTTPException(403, "Wrong password.")
    uid = me.id
    # 1) remove personal data
    db.query(Friendship).filter(or_(Friendship.requester_id == uid, Friendship.addressee_id == uid)).delete(synchronize_session=False)
    mine = [m.id for m in db.query(DirectMessage.id).filter(or_(DirectMessage.sender_id == uid, DirectMessage.recipient_id == uid)).all()]
    if mine:
        db.query(MessageReaction).filter(MessageReaction.message_id.in_(mine)).delete(synchronize_session=False)
        db.query(DirectMessage).filter(DirectMessage.id.in_(mine)).delete(synchronize_session=False)
    db.query(MessageReaction).filter(MessageReaction.user_id == uid).delete(synchronize_session=False)
    db.query(Notification).filter(Notification.user_id == uid).delete(synchronize_session=False)
    sids = [s.id for s in db.query(Status.id).filter(Status.user_id == uid).all()]
    if sids:
        db.query(StatusView).filter(StatusView.status_id.in_(sids)).delete(synchronize_session=False)
    db.query(Status).filter(Status.user_id == uid).delete(synchronize_session=False)
    db.query(StatusView).filter(StatusView.viewer_id == uid).delete(synchronize_session=False)
    db.query(ChatGroupMember).filter(ChatGroupMember.user_id == uid).delete(synchronize_session=False)
    db.query(UserBlock).filter(or_(UserBlock.blocker_id == uid, UserBlock.blocked_id == uid)).delete(synchronize_session=False)
    db.query(UserReport).filter(UserReport.reporter_id == uid).delete(synchronize_session=False)
    db.query(UserSafety).filter(UserSafety.user_id == uid).delete(synchronize_session=False)
    db.query(UserPhoto).filter(UserPhoto.user_id == uid).delete(synchronize_session=False)
    from app.services import cloud_media
    cloud_media.forget_owner(db, uid)
    db.query(MediaFile).filter(MediaFile.owner_id == uid).delete(synchronize_session=False)
    db.query(EmailCode).filter(EmailCode.email == me.email).delete(synchronize_session=False)
    db.query(DeviceToken).filter(DeviceToken.user_id == uid).delete(synchronize_session=False)
    db.query(PushSettings).filter(PushSettings.user_id == uid).delete(synchronize_session=False)
    from app.models.verification import VerificationApplication
    app_ids = [a.id for a in db.query(VerificationApplication.id).filter(VerificationApplication.user_id == uid).all()]
    if app_ids:   # ID documents are wiped; payment/audit rows stay for accounting
        db.query(VerificationDocument).filter(VerificationDocument.application_id.in_(app_ids)).update(
            {"data": None, "deleted_at": datetime.now(timezone.utc)}, synchronize_session=False)
    from app.services import life as _life, reels as _reels
    _life.purge_user(db, uid)
    _reels.purge_user(db, uid)
    # 2) anonymise the account row so game/ledger history keeps working
    me.email = f"deleted-{uid}@deleted.invalid"
    me.username = f"deleted_{uid[:8]}"
    me.password_hash = hash_password(secrets.token_urlsafe(32))
    me.is_banned = True
    if me.profile:
        me.profile.bio = ""
        me.profile.country = ""
        me.profile.avatar_id = "default"
    db.commit()
    return {"ok": True}
