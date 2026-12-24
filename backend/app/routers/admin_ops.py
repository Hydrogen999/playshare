"""Admin dashboard tools (everything here sits behind a role permission and is written to the audit log).

 1. content review queue      /admin/content...
 2. app settings              /admin/settings...        (+ public /app/config)
 3. prices and coins          /admin/settings/prices
 4. partner / creator grants  /admin/partners...
 5. announcements             /admin/announcements...
 6. health and usage          /admin/health...
 7. payments and revenue      /admin/payments...
 8. featured sounds, challenges, trending hashtags   /admin/discovery...
 9. strikes, suspensions, everything reported against a user   /admin/users/{id}/safety...
"""

from __future__ import annotations

import json
import re
import uuid
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import desc, func
from sqlalchemy.orm import Session

from app.database import get_db, engine
from app.deps import get_current_user
from app.models.admin_log import AdminAction
from app.models.money import Checkout, RevenueEvent
from app.models.ops import (Announcement, Challenge, FeaturedSound, HashtagRule, PartnerGrant, Sanction, Takedown)
from app.models.premium import PremiumSubscription
from app.models.purchase import Purchase
from app.models.reel_meta import MusicTrack, ReelTag
from app.models.reels import Reel
from app.models.safety import MediaFile, UserReport
from app.models.social import Notification
from app.models.sounds import Sound
from app.models.user import Profile, User
from app.models.verification import VerificationPayment
from app.services import ops
from app.services.admin_deps import AdminContext, require_perm

router = APIRouter(prefix="/api/v1/admin", tags=["admin-ops"])
public = APIRouter(prefix="/api/v1", tags=["app-config"])


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(d: datetime | None) -> str | None:
    return d.isoformat() if d else None


def _aware(d: datetime | None) -> datetime | None:
    return d.replace(tzinfo=timezone.utc) if d is not None and d.tzinfo is None else d


def _log(db: Session, admin: User, action: str, target: str | None, details: str = "") -> None:
    db.add(AdminAction(admin_id=admin.id, action=action[:24], target_id=target, details=(details or "")[:255]))


def _notify(db: Session, user_id: str, kind: str, message: str, **extra) -> None:
    db.add(Notification(user_id=user_id, type=kind, payload=json.dumps({"message": message, **extra})))


def _names(db: Session, ids) -> dict[str, str]:
    ids = {i for i in ids if i}
    return {u.id: u.username for u in db.query(User).filter(User.id.in_(ids)).all()} if ids else {}


def _find_user(db: Session, username: str) -> User:
    u = db.query(User).filter(User.username.ilike((username or "").strip().lstrip("@"))).first()
    if not u:
        raise HTTPException(404, "No user with that username.")
    return u


# ====================================================================== public: what the app should obey
@public.get("/app/config")
def app_config():
    """No login needed: the app reads this on start (maintenance, banner, forced update, switches, limits)."""
    return ops.public_config()


@public.get("/challenges/active")
def active_challenges(me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    now = _now()
    rows = (db.query(Challenge).filter(Challenge.active.is_(True), Challenge.starts_at <= now, Challenge.ends_at > now)
            .order_by(Challenge.ends_at).limit(5).all())
    return [{"id": c.id, "title": c.title, "hashtag": c.hashtag, "description": c.description,
             "ends_at": _iso(c.ends_at)} for c in rows]


# ====================================================================== 1. content review queue
KINDS = ("reel", "tag", "sound")


def _reel_card(r: Reel, names: dict, extra: dict) -> dict:
    return {"kind": "reel", "id": r.id, "title": (r.caption or "")[:140], "media_url": r.media_url, "media_type": "video",
            "author": names.get(r.user_id), "author_id": r.user_id, "created_at": _iso(r.created_at), **extra}


@router.get("/content")
def content_queue(kind: str = "reel", state: str = "pending", limit: int = 40,
                  ctx: AdminContext = Depends(require_perm("content.read")), db: Session = Depends(get_db)):
    if kind not in KINDS or state not in ("pending", "removed"):
        raise HTTPException(400, "Unknown list.")
    limit = max(1, min(limit, 100))
    counts = {}
    items: list[dict] = []

    def report_info(target_type: str, ids: list[str]) -> dict:
        if not ids:
            return {}
        out: dict[str, dict] = {}
        for tid, reason, rep in (db.query(UserReport.target_id, UserReport.reason, UserReport.reporter_id)
                                 .filter(UserReport.target_type == target_type, UserReport.target_id.in_(ids)).all()):
            o = out.setdefault(tid, {"reports": 0, "reasons": set(), "reporters": set()})
            o["reports"] += 1
            o["reasons"].add(reason)
            o["reporters"].add(rep)
        return out

    if kind == "reel":
        if state == "pending":
            top = (db.query(UserReport.target_id, func.count(UserReport.id).label("n")).filter(UserReport.target_type == "reel", UserReport.status == "open")
                   .group_by(UserReport.target_id).order_by(desc("n")).limit(limit).all())
            ids = [t for t, _ in top]
            reels = {r.id: r for r in db.query(Reel).filter(Reel.id.in_(ids)).execution_options(include_takedowns=True).all()} if ids else {}
            hidden = {t.target_id for t in db.query(Takedown).filter(Takedown.kind == "reel", Takedown.active.is_(True), Takedown.target_id.in_(ids)).all()} if ids else set()
            info = report_info("reel", ids)
            names = _names(db, {r.user_id for r in reels.values()})
            for tid, _n in top:
                r = reels.get(tid)
                if r and tid not in hidden:
                    i = info.get(tid, {})
                    items.append(_reel_card(r, names, {"reports": i.get("reports", 0), "reasons": sorted(i.get("reasons", []))}))
        else:
            tds = db.query(Takedown).filter(Takedown.kind == "reel", Takedown.active.is_(True)).order_by(Takedown.created_at.desc()).limit(limit).all()
            reels = {r.id: r for r in db.query(Reel).filter(Reel.id.in_([t.target_id for t in tds])).execution_options(include_takedowns=True).all()} if tds else {}
            names = _names(db, {r.user_id for r in reels.values()} | {t.admin_id for t in tds})
            for t in tds:
                r = reels.get(t.target_id)
                if r:
                    items.append(_reel_card(r, names, {"removed_reason": t.reason, "removed_by": names.get(t.admin_id), "removed_at": _iso(t.created_at)}))
    elif kind == "tag":
        want = "reported" if state == "pending" else "removed"
        q = db.query(ReelTag).filter(ReelTag.status == want).order_by(ReelTag.created_at.desc())
        if state == "removed":      # only the ones an admin removed
            q = q.filter(ReelTag.id.in_(db.query(Takedown.target_id).filter(Takedown.kind == "tag", Takedown.active.is_(True))))
        tags = q.limit(limit).all()
        reels = {r.id: r for r in db.query(Reel).filter(Reel.id.in_([t.reel_id for t in tags])).execution_options(include_takedowns=True).all()} if tags else {}
        names = _names(db, {x for t in tags for x in (t.tagged_user_id, t.tagged_by)})
        for t in tags:
            r = reels.get(t.reel_id)
            items.append({"kind": "tag", "id": t.id, "title": f"@{names.get(t.tagged_by, '?')} tagged @{names.get(t.tagged_user_id, '?')}",
                          "media_url": r.media_url if r else None, "media_type": "video", "author": names.get(t.tagged_by), "author_id": t.tagged_by,
                          "created_at": _iso(t.created_at), "reports": 1 if state == "pending" else 0, "reasons": ["reported tag"] if state == "pending" else []})
    else:  # sound
        want = "flagged" if state == "pending" else "removed"
        sounds = db.query(Sound).filter(Sound.status == want).order_by(Sound.created_at.desc()).limit(limit).all()
        info = report_info("sound", [s.id for s in sounds])
        names = _names(db, {s.owner_id for s in sounds})
        for s in sounds:
            i = info.get(s.id, {})
            items.append({"kind": "sound", "id": s.id, "title": s.title, "media_url": s.media_url, "media_type": "audio", "author": names.get(s.owner_id),
                          "author_id": s.owner_id, "created_at": _iso(s.created_at), "reports": i.get("reports", 0), "reasons": sorted(i.get("reasons", []))})

    counts = {
        "reel": db.query(func.count(func.distinct(UserReport.target_id))).filter(UserReport.target_type == "reel", UserReport.status == "open").scalar() or 0,
        "tag": db.query(ReelTag).filter(ReelTag.status == "reported").count(),
        "sound": db.query(Sound).filter(Sound.status == "flagged").count(),
    }
    return {"items": items, "pending": counts}


class ContentIn(BaseModel):
    reason: str = Field("", max_length=200)


@router.post("/content/{kind}/{item_id}/{action}")
def content_action(kind: str, item_id: str, action: str, data: ContentIn,
                   ctx: AdminContext = Depends(require_perm("content.moderate")), db: Session = Depends(get_db)):
    """action: remove | restore | keep   (keep = the reports were wrong, leave it up)"""
    if kind not in KINDS or action not in ("remove", "restore", "keep"):
        raise HTTPException(400, "Unknown action.")
    admin = ctx.user
    reason = data.reason.strip()
    if action == "remove" and len(reason) < 3:
        raise HTTPException(422, "Say why you are removing it (the person is told).")
    owner_id = None

    def close_reports(target_type: str, status: str) -> None:
        for r in db.query(UserReport).filter(UserReport.target_type == target_type, UserReport.target_id == item_id, UserReport.status == "open").all():
            r.status, r.reviewed_by, r.reviewed_at = status, admin.id, _now()

    if kind == "reel":
        r = db.query(Reel).filter(Reel.id == item_id).execution_options(include_takedowns=True).first()
        if not r:
            raise HTTPException(404, "Reel not found.")
        owner_id = r.user_id
        live = db.query(Takedown).filter(Takedown.kind == "reel", Takedown.target_id == item_id, Takedown.active.is_(True)).first()
        if action == "remove":
            if not live:
                db.add(Takedown(kind="reel", target_id=item_id, reason=reason, admin_id=admin.id))
            close_reports("reel", "actioned")
        elif action == "restore":
            if not live:
                raise HTTPException(409, "That reel is not removed.")
            live.active, live.restored_at = False, _now()
        else:
            close_reports("reel", "dismissed")
    elif kind == "tag":
        t = db.get(ReelTag, item_id)
        if not t:
            raise HTTPException(404, "Tag not found.")
        owner_id = t.tagged_by
        live = db.query(Takedown).filter(Takedown.kind == "tag", Takedown.target_id == item_id, Takedown.active.is_(True)).first()
        if action == "remove":
            t.status = "removed"
            if not live:
                db.add(Takedown(kind="tag", target_id=item_id, reason=reason, admin_id=admin.id))
        else:
            t.status = "active"
            if live:
                live.active, live.restored_at = False, _now()
    else:
        s = db.get(Sound, item_id)
        if not s:
            raise HTTPException(404, "Sound not found.")
        owner_id = s.owner_id
        if action == "remove":
            s.status = "removed"
            close_reports("sound", "actioned")
        else:
            s.status = "ok"
            close_reports("sound", "dismissed")

    _log(db, admin, f"content_{action}", item_id, f"{kind}: {reason}")
    if action == "remove" and owner_id:
        label = {"reel": "video", "tag": "tag", "sound": "sound"}[kind]
        _notify(db, owner_id, "content_removed", f"One of your {label}s was removed for breaking the rules: {reason}")
    db.commit()
    return {"ok": True}


# ====================================================================== 2 + 3. settings and prices
@router.get("/settings")
def settings_all(ctx: AdminContext = Depends(require_perm("settings.read")), db: Session = Depends(get_db)):
    from app.models.ops import AppSetting
    meta = {r.key: (_iso(r.updated_at), r.updated_by) for r in db.query(AppSetting).all()}
    names = _names(db, {v[1] for v in meta.values()})
    out = {}
    for g in ops.DEFAULTS:
        out[g] = {"value": ops.get(g, db), "defaults": ops.DEFAULTS[g],
                  "updated_at": meta.get(g, (None, None))[0], "updated_by": names.get(meta.get(g, (None, None))[1])}
    return out


class SettingsIn(BaseModel):
    value: dict


@router.put("/settings/{group}")
def settings_save(group: str, data: SettingsIn, ctx: AdminContext = Depends(require_perm("settings.write")), db: Session = Depends(get_db)):
    if group not in ops.DEFAULTS:
        raise HTTPException(404, "Unknown settings group.")
    if group in ("restrictions", "prices", "money", "maintenance", "version"):
        ctx.require_fresh()                 # money and lock-out switches need a recent 2FA code
    try:
        clean = ops.validate(group, data.value)
    except ValueError as e:
        raise HTTPException(422, str(e)) from None
    before = ops.get(group, db)
    saved = ops.save(db, group, clean, ctx.user.id)
    changed = [k for k in clean if before.get(k) != clean[k]]
    _log(db, ctx.user, "settings_change", group, f"{group}: " + ", ".join(f"{k}={clean[k]}" for k in changed)[:230] if changed else f"{group}: no change")
    db.commit()
    return saved


# ====================================================================== 4. partner / creator grants
class PartnerIn(BaseModel):
    username: str
    premium_days: int = Field(0, ge=0, le=3650)
    coins: int = Field(0, ge=0, le=100_000)
    note: str = Field("", max_length=200)


@router.post("/partners/grant")
def partner_grant(data: PartnerIn, ctx: AdminContext = Depends(require_perm("partners.grant", fresh=True)), db: Session = Depends(get_db)):
    from app.services.ledger import grant_tokens
    admin = ctx.user
    if data.premium_days == 0 and data.coins == 0:
        raise HTTPException(422, "Give some Premium days or some coins.")
    if len(data.note.strip()) < 3:
        raise HTTPException(422, "Add a short note saying why (it is saved in the audit log).")
    u = _find_user(db, data.username)
    if u.is_banned:
        raise HTTPException(409, "That account is banned.")
    g = PartnerGrant(user_id=u.id, admin_id=admin.id, premium_days=data.premium_days, coins=data.coins, note=data.note.strip())
    db.add(g)
    db.flush()
    if data.premium_days:
        now = _now()
        latest = (db.query(func.max(PremiumSubscription.expires_at)).filter(PremiumSubscription.user_id == u.id, PremiumSubscription.status == "active").scalar())
        start = max(now, _aware(latest) or now)               # stack on top of any Premium they already have
        sub = PremiumSubscription(user_id=u.id, plan="monthly", reference=f"grant-{uuid.uuid4().hex[:24]}", amount_kobo=0, currency="NGN",
                                  status="active", starts_at=start, expires_at=start + timedelta(days=data.premium_days))
        db.add(sub)
        db.flush()
        g.subscription_id = sub.id
    if data.coins:
        grant_tokens(db, u.id, data.coins, reason=f"partner_grant_by_{admin.username}", idempotency_key=f"partner-{g.id}")
    parts = []
    if data.premium_days:
        parts.append(f"{data.premium_days} days of Premium")
    if data.coins:
        parts.append(f"{data.coins:,} coins")
    _log(db, admin, "partner_grant", u.id, f"{' + '.join(parts)}: {data.note.strip()}")
    _notify(db, u.id, "gift", "The Zuno team gave you " + " and ".join(parts) + ". Enjoy!")
    db.commit()
    return {"ok": True, "id": g.id, "granted": parts}


@router.get("/partners")
def partner_list(ctx: AdminContext = Depends(require_perm("partners.read")), db: Session = Depends(get_db)):
    rows = db.query(PartnerGrant).order_by(PartnerGrant.created_at.desc()).limit(100).all()
    names = _names(db, {x for r in rows for x in (r.user_id, r.admin_id)})
    return [{"id": r.id, "user": names.get(r.user_id), "by": names.get(r.admin_id), "premium_days": r.premium_days, "coins": r.coins,
             "note": r.note, "revoked": r.revoked, "has_premium": bool(r.subscription_id), "created_at": _iso(r.created_at)} for r in rows]


@router.post("/partners/{grant_id}/revoke")
def partner_revoke(grant_id: str, ctx: AdminContext = Depends(require_perm("partners.grant", fresh=True)), db: Session = Depends(get_db)):
    """Ends the free Premium that this grant gave (coins already given stay with the person)."""
    g = db.get(PartnerGrant, grant_id)
    if not g:
        raise HTTPException(404, "Grant not found.")
    if g.revoked or not g.subscription_id:
        raise HTTPException(409, "There is no free Premium left to remove on this grant.")
    sub = db.get(PremiumSubscription, g.subscription_id)
    if sub:
        sub.status, sub.expires_at = "expired", _now()
    g.revoked = True
    _log(db, ctx.user, "partner_revoke", g.user_id, f"grant {grant_id[:8]}")
    db.commit()
    return {"ok": True}


# ====================================================================== 5. announcements
AUDIENCES = {"all": "Everyone", "premium": "Premium members", "free": "Free members", "verified": "Verified accounts", "inactive": "Not seen for 7 days"}


def _audience_ids(db: Session, audience: str) -> list[str]:
    from app.services.premium import premium_bulk
    q = db.query(User.id).filter(User.is_banned.is_(False))
    ids = [i for (i,) in q.all()]
    if audience == "all":
        return ids
    if audience in ("premium", "free"):
        prem = premium_bulk(db, ids)
        return [i for i in ids if bool(prem.get(i)) == (audience == "premium")]
    if audience == "verified":
        from app.models.verification import VerificationApplication as VA
        ok = {u for (u,) in db.query(VA.user_id).filter(VA.status == "approved").all()}
        return [i for i in ids if i in ok]
    if audience == "inactive":
        cutoff = _now() - timedelta(days=7)
        recent = {u for (u,) in db.query(Profile.user_id).filter(Profile.last_seen >= cutoff).all()}
        return [i for i in ids if i not in recent]
    raise HTTPException(400, "Unknown audience.")


@router.get("/announcements")
def announcement_list(audience: str = "", ctx: AdminContext = Depends(require_perm("announce.read")), db: Session = Depends(get_db)):
    out = {"audiences": AUDIENCES}
    if audience:
        out["count"] = len(_audience_ids(db, audience))
    rows = db.query(Announcement).order_by(Announcement.created_at.desc()).limit(30).all()
    names = _names(db, {r.admin_id for r in rows})
    out["history"] = [{"id": r.id, "title": r.title, "body": r.body, "audience": AUDIENCES.get(r.audience, r.audience), "recipients": r.recipients,
                       "push_sent": r.push_sent, "by": names.get(r.admin_id), "created_at": _iso(r.created_at)} for r in rows]
    from app.services.push import push_configured
    out["push_configured"] = push_configured()
    return out


class AnnounceIn(BaseModel):
    title: str = Field(..., min_length=3, max_length=80)
    body: str = Field(..., min_length=3, max_length=300)
    audience: str = "all"
    test_only: bool = False          # send only to me, to see how it looks


@router.post("/announcements")
def announcement_send(data: AnnounceIn, ctx: AdminContext = Depends(require_perm("announce.send", fresh=True)), db: Session = Depends(get_db)):
    from app.services.push import push_configured, send_push
    admin = ctx.user
    if data.audience not in AUDIENCES:
        raise HTTPException(400, "Choose who to send it to.")
    last = db.query(Announcement).order_by(Announcement.created_at.desc()).first()
    if last and not data.test_only and (_now() - _aware(last.created_at)).total_seconds() < 60:
        raise HTTPException(429, "Wait a minute between announcements.")
    ids = [admin.id] if data.test_only else _audience_ids(db, data.audience)
    payload = json.dumps({"message": f"{data.title.strip()}: {data.body.strip()}", "title": data.title.strip(), "body": data.body.strip()})
    for i in range(0, len(ids), 500):
        db.bulk_save_objects([Notification(user_id=u, type="announcement", payload=payload) for u in ids[i:i + 500]])
    pushed = False
    if push_configured() and ids:
        try:
            send_push(ids, data.title.strip(), data.body.strip(), data={"type": "announcement"}, category="announcement")
            pushed = True
        except Exception:
            pushed = False
    if not data.test_only:
        db.add(Announcement(title=data.title.strip(), body=data.body.strip(), audience=data.audience, recipients=len(ids), push_sent=pushed, admin_id=admin.id))
    _log(db, admin, "announce_send", None, f"{'TEST ' if data.test_only else ''}{data.audience} ({len(ids)}): {data.title.strip()}")
    db.commit()
    return {"ok": True, "recipients": len(ids), "push_sent": pushed}


# ====================================================================== 6. health and usage
@router.get("/health")
def health(ctx: AdminContext = Depends(require_perm("health.read")), db: Session = Depends(get_db)):
    from sqlalchemy import text
    from app.models.cloud_media import CloudDeleteQueue, CloudMedia
    from app.services import cloud_media as cm
    out: dict = {"checked_at": _iso(_now())}
    # database
    dialect = engine.dialect.name
    size = None
    try:
        if dialect == "postgresql":
            size = db.execute(text("select pg_database_size(current_database())")).scalar()
        elif dialect == "sqlite":
            size = (db.execute(text("pragma page_count")).scalar() or 0) * (db.execute(text("pragma page_size")).scalar() or 0)
    except Exception:
        size = None
    media_bytes = db.query(func.coalesce(func.sum(MediaFile.size), 0)).scalar() or 0
    out["database"] = {"engine": dialect, "size_bytes": size, "media_in_database_bytes": int(media_bytes),
                       "media_in_database_files": db.query(MediaFile).count()}
    out["counts"] = {"users": db.query(User).count(), "reels": db.query(Reel).count(), "sounds": db.query(Sound).count(),
                     "notifications": db.query(Notification).count()}
    # cloudinary
    cloud = {"configured": cm.enabled(), "files_tracked": db.query(CloudMedia).count()}
    if cm.enabled():
        try:
            import httpx
            c = cm.config()
            r = httpx.get(f"https://api.cloudinary.com/v1_1/{c.cloud}/usage", auth=(c.key, c.secret), timeout=8)
            if r.status_code == 200:
                u = r.json()
                cloud["usage"] = {"plan": u.get("plan"), "storage_bytes": (u.get("storage") or {}).get("usage"),
                                  "bandwidth_bytes": (u.get("bandwidth") or {}).get("usage"),
                                  "credits_used": (u.get("credits") or {}).get("usage"), "credits_limit": (u.get("credits") or {}).get("limit"),
                                  "credits_used_percent": (u.get("credits") or {}).get("used_percent"),
                                  "transformations": (u.get("transformations") or {}).get("usage"), "last_updated": u.get("last_updated")}
            else:
                cloud["error"] = f"Cloudinary said {r.status_code}. Check the API key and secret."
        except Exception as e:
            cloud["error"] = "Could not reach Cloudinary: " + str(e)[:120]
    out["cloudinary"] = cloud
    # cleanup queue
    q = db.query(CloudDeleteQueue)
    oldest = db.query(func.min(CloudDeleteQueue.created_at)).scalar()
    out["cleanup"] = {"waiting": q.count(), "failing": q.filter(CloudDeleteQueue.attempts > 0).count(),
                      "max_attempts": getattr(cm, "MAX_DELETE_ATTEMPTS", None), "oldest": _iso(oldest)}
    # services
    from app.config import settings
    from app.services.push import push_configured
    redis_ok = None
    try:
        from app.redis_client import get_redis
        redis_ok = bool(get_redis().ping())
    except Exception:
        redis_ok = None
    out["services"] = {"push": push_configured(), "redis": redis_ok, "flutterwave": bool(settings.FLW_SECRET_KEY),
                       "nowpayments": bool(settings.NOWPAYMENTS_API_KEY), "email": bool(getattr(settings, "RESEND_API_KEY", ""))}
    return out


@router.post("/health/cleanup")
def health_cleanup(ctx: AdminContext = Depends(require_perm("health.manage")), db: Session = Depends(get_db)):
    from app.services import cloud_media as cm
    if not cm.enabled():
        raise HTTPException(409, "Cloudinary is not set up on this server.")
    res = cm.run_delete_queue(db, limit=100)
    _log(db, ctx.user, "cleanup_run", None, f"deleted {res['deleted']}, failed {res['failed']}")
    db.commit()
    return res


# ====================================================================== 7. payments and revenue
def _pay_rows(db: Session, days: int) -> list[dict]:
    since = _now() - timedelta(days=days)
    rows: list[dict] = []
    for c in db.query(Checkout).filter(Checkout.created_at >= since).all():
        rows.append({"source": "checkout", "id": c.id, "kind": c.kind, "user_id": c.user_id, "provider": c.provider, "ref": c.provider_ref,
                     "amount": c.amount_cents / 100, "currency": c.currency, "status": c.status, "created_at": _iso(c.created_at)})
    for p in db.query(VerificationPayment).filter(VerificationPayment.created_at >= since).all():
        from app.models.verification import VerificationApplication as VA
        a = db.get(VA, p.application_id)
        rows.append({"source": "verification", "id": p.id, "kind": "verification", "user_id": a.user_id if a else None, "provider": p.provider,
                     "ref": p.provider_reference, "amount": p.amount_cents / 100, "currency": p.currency, "status": p.status, "created_at": _iso(p.created_at)})
    for p in db.query(Purchase).filter(Purchase.created_at >= since).all():
        rows.append({"source": "coins", "id": p.id, "kind": "coins", "user_id": p.user_id, "provider": "paystack", "ref": p.reference,
                     "amount": p.amount_kobo / 100, "currency": p.currency, "status": p.status, "created_at": _iso(p.created_at)})
    refunded = {r.ref for r in db.query(RevenueEvent).filter(RevenueEvent.kind == "refund").all()}
    for r in rows:
        if r["id"] in refunded or r["ref"] in refunded:
            r["status"] = "refunded"
    names = _names(db, {r["user_id"] for r in rows})
    for r in rows:
        r["user"] = names.get(r["user_id"])
    rows.sort(key=lambda r: r["created_at"] or "", reverse=True)
    return rows


@router.get("/payments")
def payments(days: int = 30, status: str = "", kind: str = "", ctx: AdminContext = Depends(require_perm("payments.read")), db: Session = Depends(get_db)):
    days = max(1, min(days, 365))
    rows = _pay_rows(db, days)
    summary: dict = {"paid": 0, "failed": 0, "pending": 0, "refunded": 0}
    for r in rows:
        s = r["status"] if r["status"] in summary else ("failed" if r["status"] in ("mismatch", "cancelled", "expired") else "pending")
        summary[s] = summary.get(s, 0) + 1
    if status:
        rows = [r for r in rows if r["status"] == status]
    if kind:
        rows = [r for r in rows if r["kind"] == kind]
    from app.models.promo import AdCampaign
    due = db.query(AdCampaign).filter(AdCampaign.refund_state == "due").all()
    names = _names(db, {c.advertiser_id for c in due})
    return {"summary": summary, "rows": rows[:200],
            "refunds_due": [{"id": c.id, "title": c.title, "user": names.get(c.advertiser_id), "amount": c.price_cents / 100, "currency": "USD"} for c in due]}


@router.get("/payments/revenue")
def revenue(days: int = 30, ctx: AdminContext = Depends(require_perm("payments.read")), db: Session = Depends(get_db)):
    days = max(7, min(days, 180))
    since = (_now() - timedelta(days=days - 1)).replace(hour=0, minute=0, second=0, microsecond=0)
    ev = db.query(RevenueEvent).filter(RevenueEvent.created_at >= since).all()
    series: dict[str, dict] = {}
    for i in range(days):
        d = (since + timedelta(days=i)).strftime("%Y-%m-%d")
        series[d] = {"date": d, "premium": 0, "ads": 0, "verification": 0, "refund": 0}
    totals = {"premium": 0, "ads": 0, "verification": 0, "refund": 0}
    for e in ev:
        d = _aware(e.created_at).strftime("%Y-%m-%d")
        if d in series and e.kind in totals:
            v = e.amount_cents / 100
            series[d][e.kind] += v
            totals[e.kind] += v
    gross = totals["premium"] + totals["ads"] + totals["verification"]
    return {"days": list(series.values()), "totals": {**totals, "gross": gross, "net": gross + totals["refund"]}, "currency": "USD"}


class RefundIn(BaseModel):
    source: str
    id: str
    note: str = Field("", max_length=200)


@router.post("/payments/refund")
def payments_refund(data: RefundIn, ctx: AdminContext = Depends(require_perm("payments.refund", fresh=True)), db: Session = Depends(get_db)):
    """RECORDS that you refunded the money. The refund itself is done in the Flutterwave / NOWPayments dashboard."""
    admin = ctx.user
    if len(data.note.strip()) < 3:
        raise HTTPException(422, "Add a short note (for example the refund reference).")
    if data.source == "ad":
        from app.services import promo
        try:
            promo.mark_refunded(db, admin.username, data.id)
        except Exception as e:
            raise HTTPException(getattr(e, "status_code", 409), getattr(e, "message", str(e))) from None
        _log(db, admin, "refund_record", data.id, f"ad: {data.note.strip()}")
        db.commit()
        return {"ok": True}
    rows = {r["id"]: r for r in _pay_rows(db, 365)}
    row = rows.get(data.id)
    if not row or row["source"] != data.source:
        raise HTTPException(404, "Payment not found.")
    if row["status"] != "paid":
        raise HTTPException(409, "Only paid payments can be refunded.")
    if row["currency"] != "USD" or row["source"] == "coins":
        raise HTTPException(409, "Only dollar payments can be recorded here.")
    db.add(RevenueEvent(kind="refund", user_id=row["user_id"], amount_cents=-int(round(row["amount"] * 100)), provider="manual", ref=data.id))
    _log(db, admin, "refund_record", data.id, f"{row['kind']} ${row['amount']}: {data.note.strip()}")
    db.commit()
    return {"ok": True}


# ====================================================================== 8. featured sounds, challenges, trending hashtags
@router.get("/discovery")
def discovery(ctx: AdminContext = Depends(require_perm("discovery.read")), db: Session = Depends(get_db)):
    pins = db.query(FeaturedSound).order_by(FeaturedSound.position, FeaturedSound.created_at).all()
    sounds = {s.id: s for s in db.query(Sound).filter(Sound.id.in_([p.ref.split(":", 1)[1] for p in pins if p.ref.startswith("sound:")])).all()}
    tracks = {t.id: t for t in db.query(MusicTrack).filter(MusicTrack.id.in_([p.ref.split(":", 1)[1] for p in pins if p.ref.startswith("track:")])).all()}
    feat = []
    for p in pins:
        kind, _, i = p.ref.partition(":")
        o = sounds.get(i) if kind == "sound" else tracks.get(i)
        feat.append({"ref": p.ref, "title": getattr(o, "title", "(deleted)"), "artist": getattr(o, "artist", "") if kind == "track" else "",
                     "status": getattr(o, "status", "ok")})
    chs = db.query(Challenge).order_by(Challenge.ends_at.desc()).limit(30).all()
    now = _now()
    ch = [{"id": c.id, "title": c.title, "hashtag": c.hashtag, "description": c.description, "starts_at": _iso(c.starts_at), "ends_at": _iso(c.ends_at),
           "active": c.active, "live": bool(c.active and _aware(c.starts_at) <= now < _aware(c.ends_at))} for c in chs]
    rules = db.query(HashtagRule).order_by(HashtagRule.state, HashtagRule.position, HashtagRule.tag).all()
    from app.services import reel_meta
    return {"featured": feat, "challenges": ch, "hashtag_rules": [{"tag": r.tag, "state": r.state} for r in rules],
            "trending_now": reel_meta.trending_hashtags(db, 15)}


@router.get("/discovery/sound-search")
def sound_search(q: str = "", ctx: AdminContext = Depends(require_perm("discovery.read")), db: Session = Depends(get_db)):
    q = q.strip()
    if len(q) < 2:
        return []
    like = f"%{q}%"
    out = [{"ref": f"track:{t.id}", "title": t.title, "artist": t.artist, "kind": "Library"}
           for t in db.query(MusicTrack).filter(MusicTrack.active.is_(True), MusicTrack.title.ilike(like)).limit(8).all()]
    out += [{"ref": f"sound:{s.id}", "title": s.title, "artist": "", "kind": "Creator sound"}
            for s in db.query(Sound).filter(Sound.status == "ok", Sound.visibility == "public", Sound.title.ilike(like)).limit(8).all()]
    return out


class FeatureIn(BaseModel):
    ref: str


@router.post("/discovery/featured")
def feature_add(data: FeatureIn, ctx: AdminContext = Depends(require_perm("discovery.manage")), db: Session = Depends(get_db)):
    kind, _, i = data.ref.partition(":")
    ok = (db.query(MusicTrack).filter(MusicTrack.id == i, MusicTrack.active.is_(True)).first() if kind == "track"
          else db.query(Sound).filter(Sound.id == i, Sound.status == "ok", Sound.visibility == "public").first() if kind == "sound" else None)
    if not ok:
        raise HTTPException(404, "That sound is not available (it must be public and not removed).")
    if db.get(FeaturedSound, data.ref):
        raise HTTPException(409, "Already featured.")
    n = db.query(func.count(FeaturedSound.ref)).scalar() or 0
    if n >= 30:
        raise HTTPException(409, "You can feature up to 30 sounds. Remove one first.")
    db.add(FeaturedSound(ref=data.ref, position=n))
    _log(db, ctx.user, "featured_sound", data.ref, f"add {getattr(ok, 'title', '')}")
    db.commit()
    return {"ok": True}


@router.delete("/discovery/featured/{ref}")
def feature_remove(ref: str, ctx: AdminContext = Depends(require_perm("discovery.manage")), db: Session = Depends(get_db)):
    row = db.get(FeaturedSound, ref)
    if row:
        db.delete(row)
        _log(db, ctx.user, "featured_sound", ref, "remove")
        db.commit()
    return {"ok": True}


class ChallengeIn(BaseModel):
    title: str = Field(..., min_length=3, max_length=60)
    hashtag: str = Field(..., min_length=2, max_length=30)
    description: str = Field("", max_length=300)
    days: int = Field(7, ge=1, le=60)
    starts_at: str | None = None


@router.post("/discovery/challenges")
def challenge_add(data: ChallengeIn, ctx: AdminContext = Depends(require_perm("discovery.manage")), db: Session = Depends(get_db)):
    tag = data.hashtag.strip().lstrip("#").lower()
    if not re.fullmatch(r"[\w]{2,30}", tag):
        raise HTTPException(422, "The hashtag can only have letters, numbers and _.")
    try:
        start = _aware(datetime.fromisoformat(data.starts_at)) if data.starts_at else _now()
    except ValueError:
        raise HTTPException(422, "Bad start date.") from None
    c = Challenge(title=data.title.strip(), hashtag=tag, description=data.description.strip(), starts_at=start,
                  ends_at=start + timedelta(days=data.days), admin_id=ctx.user.id)
    db.add(c)
    _log(db, ctx.user, "challenge_save", c.id, f"#{tag} for {data.days} days")
    db.commit()
    return {"ok": True, "id": c.id}


@router.post("/discovery/challenges/{cid}/end")
def challenge_end(cid: str, ctx: AdminContext = Depends(require_perm("discovery.manage")), db: Session = Depends(get_db)):
    c = db.get(Challenge, cid)
    if not c:
        raise HTTPException(404, "Challenge not found.")
    c.active = False
    _log(db, ctx.user, "challenge_save", cid, f"end #{c.hashtag}")
    db.commit()
    return {"ok": True}


class TagRuleIn(BaseModel):
    tag: str
    state: str          # pinned | banned | none


@router.post("/discovery/hashtags")
def hashtag_rule(data: TagRuleIn, ctx: AdminContext = Depends(require_perm("discovery.manage")), db: Session = Depends(get_db)):
    tag = data.tag.strip().lstrip("#").lower()
    if not re.fullmatch(r"[\w]{2,30}", tag):
        raise HTTPException(422, "The hashtag can only have letters, numbers and _.")
    if data.state not in ("pinned", "banned", "none"):
        raise HTTPException(400, "Unknown state.")
    row = db.get(HashtagRule, tag)
    if data.state == "none":
        if row:
            db.delete(row)
    else:
        if data.state == "pinned" and (db.query(HashtagRule).filter(HashtagRule.state == "pinned").count() >= 5) and not (row and row.state == "pinned"):
            raise HTTPException(409, "You can pin up to 5 hashtags.")
        if row:
            row.state = data.state
        else:
            db.add(HashtagRule(tag=tag, state=data.state, position=db.query(HashtagRule).count()))
    _log(db, ctx.user, "hashtag_rule", tag, data.state)
    db.commit()
    return {"ok": True}


# ====================================================================== 9. strikes, suspensions, everything reported against a user
def _sanction_row(s: Sanction, names: dict) -> dict:
    return {"id": s.id, "kind": s.kind, "reason": s.reason, "by": names.get(s.admin_id) if s.admin_id else "automatic", "active": s.active,
            "expires_at": _iso(s.expires_at), "created_at": _iso(s.created_at)}


@router.get("/users/{user_id}/safety")
def user_safety(user_id: str, ctx: AdminContext = Depends(require_perm("users.read")), db: Session = Depends(get_db)):
    u = db.get(User, user_id)
    if not u:
        raise HTTPException(404, "User not found.")
    sanctions = db.query(Sanction).filter(Sanction.user_id == user_id).order_by(Sanction.created_at.desc()).limit(50).all()
    reel_ids = [r for (r,) in db.query(Reel.id).filter(Reel.user_id == user_id).execution_options(include_takedowns=True).all()]
    q = db.query(UserReport).filter((UserReport.reported_user_id == user_id) | ((UserReport.target_type == "reel") & UserReport.target_id.in_(reel_ids or ["-"])))
    reports = q.order_by(UserReport.created_at.desc()).limit(100).all()
    names = _names(db, {x for r in reports for x in (r.reporter_id,)} | {s.admin_id for s in sanctions})
    removed = db.query(Takedown).filter(Takedown.kind == "reel", Takedown.active.is_(True), Takedown.target_id.in_(reel_ids or ["-"])).count()
    lim = ops.get("limits", db)
    active_strikes = sum(1 for s in sanctions if s.kind == "strike" and s.active)
    susp = ops.active_suspension(db, user_id)
    return {"username": u.username, "is_banned": bool(u.is_banned),
            "strikes_active": active_strikes, "strikes_to_suspend": lim["strikes_to_suspend"],
            "suspended_until": _iso(susp.expires_at) if susp else None,
            "removed_reels": removed, "reports_total": len(reports),
            "reports_open": sum(1 for r in reports if r.status == "open"),
            "sanctions": [_sanction_row(s, names) for s in sanctions],
            "reports": [{"id": r.id, "type": r.target_type, "target_id": r.target_id, "reason": r.reason, "details": r.details, "status": r.status,
                         "reporter": names.get(r.reporter_id), "created_at": _iso(r.created_at)} for r in reports]}


class StrikeIn(BaseModel):
    reason: str = Field(..., min_length=3, max_length=200)


@router.post("/users/{user_id}/strike")
def user_strike(user_id: str, data: StrikeIn, ctx: AdminContext = Depends(require_perm("users.sanction")), db: Session = Depends(get_db)):
    u = db.get(User, user_id)
    if not u:
        raise HTTPException(404, "User not found.")
    if u.role == "admin":
        raise HTTPException(403, "You cannot give a strike to an admin account.")
    db.add(Sanction(user_id=user_id, kind="strike", reason=data.reason.strip(), admin_id=ctx.user.id))
    db.flush()
    lim = ops.get("limits", db)
    n = db.query(Sanction).filter(Sanction.user_id == user_id, Sanction.kind == "strike", Sanction.active.is_(True)).count()
    auto = False
    if n >= lim["strikes_to_suspend"] and not ops.active_suspension(db, user_id):
        days = lim["auto_suspend_days"]
        db.add(Sanction(user_id=user_id, kind="suspension", reason=f"{n} strikes", admin_id=None, expires_at=_now() + timedelta(days=days)))
        for s in db.query(Sanction).filter(Sanction.user_id == user_id, Sanction.kind == "strike", Sanction.active.is_(True)).all():
            s.active = False                  # the strikes are "used up" by the suspension
        auto = True
        _notify(db, user_id, "suspended", f"Your account is suspended for {days} days after {n} strikes.")
    else:
        _notify(db, user_id, "strike", f"You got a strike: {data.reason.strip()} ({n} of {lim['strikes_to_suspend']} before a suspension).")
    _log(db, ctx.user, "strike_add", user_id, data.reason.strip())
    db.commit()
    return {"ok": True, "strikes": 0 if auto else n, "auto_suspended": auto}


class SuspendIn(BaseModel):
    days: int = Field(..., ge=1, le=365)
    reason: str = Field(..., min_length=3, max_length=200)


@router.post("/users/{user_id}/suspend")
def user_suspend(user_id: str, data: SuspendIn, ctx: AdminContext = Depends(require_perm("users.sanction")), db: Session = Depends(get_db)):
    u = db.get(User, user_id)
    if not u:
        raise HTTPException(404, "User not found.")
    if u.role == "admin":
        raise HTTPException(403, "You cannot suspend an admin account.")
    if ops.active_suspension(db, user_id):
        raise HTTPException(409, "They are already suspended. End that one first.")
    db.add(Sanction(user_id=user_id, kind="suspension", reason=data.reason.strip(), admin_id=ctx.user.id, expires_at=_now() + timedelta(days=data.days)))
    _notify(db, user_id, "suspended", f"Your account is suspended for {data.days} days: {data.reason.strip()}")
    _log(db, ctx.user, "suspend_add", user_id, f"{data.days}d: {data.reason.strip()}")
    db.commit()
    return {"ok": True}


@router.post("/sanctions/{sanction_id}/revoke")
def sanction_revoke(sanction_id: str, ctx: AdminContext = Depends(require_perm("users.sanction")), db: Session = Depends(get_db)):
    s = db.get(Sanction, sanction_id)
    if not s or not s.active:
        raise HTTPException(404, "Nothing active to remove.")
    s.active, s.revoked_at = False, _now()
    _log(db, ctx.user, "sanction_revoke", s.user_id, f"{s.kind}: {s.reason}")
    db.commit()
    return {"ok": True}
