"""Business ads: create and pay for a campaign, get it approved, serve it to free users,
count views and clicks, refund if rejected."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

from sqlalchemy.orm import Session

from app.models.money import RevenueEvent
from app.models.promo import AdCampaign, AdEvent
from app.models.safety import MediaFile
from app.models.social import Notification
from app.models.user import User
from app.services import promo_rules as rules
from app.services.media import BadMedia, save_media
from app.services.premium import is_premium
from app.services.safety import blocked_ids


class PromoError(Exception):
    def __init__(self, status_code: int, message: str):
        super().__init__(message)
        self.status_code = status_code
        self.message = message


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _aware(d):
    return d if d is None or d.tzinfo else d.replace(tzinfo=timezone.utc)


def _note(db: Session, user_id: str, message: str) -> None:
    db.add(Notification(user_id=user_id, type="ads", payload=json.dumps({"message": message})))


def is_live(c: AdCampaign, now: datetime | None = None) -> bool:
    now = now or _now()
    return (c.status == "live" and not c.paused and c.starts_at is not None and c.ends_at is not None
            and _aware(c.starts_at) <= now < _aware(c.ends_at))


def _public(c: AdCampaign) -> dict:
    now = _now()
    left = max(0, int((_aware(c.ends_at) - now).total_seconds() // 86400) + 1) if c.ends_at and c.status == "live" else None
    ctr = round(100 * c.clicks / c.impressions, 1) if c.impressions else 0
    return {
        "id": c.id, "business_name": c.business_name, "title": c.title, "media_url": c.media_url,
        "cta_type": c.cta_type, "cta_label": rules.CTA_LABELS.get(c.cta_type, "Learn more"), "cta_value": c.cta_value,
        "countries": c.countries or [], "package": c.package, "days": c.days,
        "price_cents": c.price_cents, "price_label": rules.money(c.price_cents),
        "status": c.status, "paused": c.paused, "live_now": is_live(c, now), "days_left": left,
        "review_note": c.review_note, "refund_state": c.refund_state,
        "impressions": c.impressions, "completes": c.completes, "skips": c.skips, "clicks": c.clicks, "ctr": ctr,
        "starts_at": _aware(c.starts_at).isoformat() if c.starts_at else None,
        "ends_at": _aware(c.ends_at).isoformat() if c.ends_at else None,
        "created_at": _aware(c.created_at).isoformat(),
    }


# ----------------------------------------------------------- advertiser side
def create_campaign(db: Session, user: User, form: dict, data: bytes, filename: str) -> dict:
    name = rules.clean_text(form.get("business_name"), 80)
    title = rules.clean_text(form.get("title"), 120)
    if len(name) < 2:
        raise PromoError(422, "Enter your business name.")
    if len(title) < 3:
        raise PromoError(422, "Write a short headline for your ad.")
    pkg = rules.package(str(form.get("package", "")))
    if not pkg:
        raise PromoError(422, "Choose how long to promote.")
    url, err = rules.build_cta(str(form.get("cta_type", "")), str(form.get("cta_value", "")))
    if err:
        raise PromoError(422, err)
    open_unpaid = db.query(AdCampaign).filter(AdCampaign.advertiser_id == user.id, AdCampaign.status == "awaiting_payment").count()
    if open_unpaid >= 5:
        raise PromoError(429, "Finish or delete your unpaid ads first.")
    try:
        media = save_media(db, user.id, data, filename, only=("video",))
    except BadMedia as e:
        raise PromoError(400, str(e)) from None
    c = AdCampaign(advertiser_id=user.id, business_name=name, title=title, media_url=media,
                   cta_type=form["cta_type"], cta_value=str(form["cta_value"]).strip()[:300], cta_url=url,
                   countries=rules.clean_countries(form.get("countries")), package=pkg["id"], days=pkg["days"],
                   price_cents=pkg["price_cents"], status="awaiting_payment")
    db.add(c)
    db.commit()
    return _public(c)


def _mine(db: Session, user: User, cid: str) -> AdCampaign:
    c = db.get(AdCampaign, cid)
    if not c or c.advertiser_id != user.id:
        raise PromoError(404, "Ad not found.")
    return c


def list_mine(db: Session, user: User) -> list[dict]:
    rows = db.query(AdCampaign).filter(AdCampaign.advertiser_id == user.id).order_by(AdCampaign.created_at.desc()).limit(100).all()
    return [_public(c) for c in rows]


def get_mine(db: Session, user: User, cid: str) -> dict:
    return _public(_mine(db, user, cid))


def delete_unpaid(db: Session, user: User, cid: str) -> None:
    c = _mine(db, user, cid)
    if c.status != "awaiting_payment":
        raise PromoError(409, "Only unpaid ads can be deleted.")
    mid = c.media_url[7:].split(".")[0] if c.media_url.startswith("/media/") else None
    if mid:
        from app.services import cloud_media
        cloud_media.forget_ids(db, [mid])
        db.query(MediaFile).filter(MediaFile.id == mid).delete(synchronize_session=False)
    db.delete(c)
    db.commit()


def set_paused(db: Session, user: User, cid: str, paused: bool) -> dict:
    c = _mine(db, user, cid)
    if c.status != "live":
        raise PromoError(409, "Only live ads can be paused.")
    c.paused = paused
    db.commit()
    return _public(c)


# --------------------------------------------------------------- serving
def next_ad(db: Session, user: User, placement: str, last_id: str | None) -> dict | None:
    if is_premium(db, user.id):                      # Premium never sees ads
        return None
    now = _now()
    if db.query(AdEvent).filter(AdEvent.user_id == user.id, AdEvent.kind == "impression",
                                AdEvent.created_at >= now - timedelta(seconds=rules.MIN_GAP_SECONDS)).first():
        return None                                  # never two ads back to back
    hidden = blocked_ids(db, user.id)
    country = user.profile.country if user.profile else ""
    q = db.query(AdCampaign).filter(AdCampaign.status == "live", AdCampaign.paused.is_(False),
                                    AdCampaign.starts_at <= now, AdCampaign.ends_at > now,
                                    AdCampaign.advertiser_id != user.id)
    cands = [c for c in q.limit(200).all()
             if c.id != last_id and c.advertiser_id not in hidden and rules.targets_user(c.countries or [], country)]
    chosen = rules.pick([{"c": c, "impressions": c.impressions} for c in cands])
    if not chosen:
        return None
    c = chosen["c"]
    return {"id": c.id, "business_name": c.business_name, "title": c.title, "media_url": c.media_url,
            "cta_type": c.cta_type, "cta_label": rules.CTA_LABELS.get(c.cta_type, "Learn more"), "cta_url": c.cta_url,
            "skip_after": rules.SKIP_AFTER_SECONDS, "placement": placement}


def record_event(db: Session, user: User, cid: str, kind: str, placement: str) -> dict:
    if kind not in ("impression", "complete", "skip", "click"):
        raise PromoError(400, "Unknown event.")
    c = db.get(AdCampaign, cid)
    if not c or c.advertiser_id == user.id:
        return {"counted": False}
    now = _now()
    window = now - timedelta(minutes=10)
    recent = db.query(AdEvent).filter(AdEvent.campaign_id == cid, AdEvent.user_id == user.id,
                                      AdEvent.created_at >= window).all()
    kinds = {e.kind for e in recent}
    if kind == "impression":
        if "impression" in kinds:
            return {"counted": False}
        c.impressions += 1
    else:
        if "impression" not in kinds:                 # nothing can happen to an ad that was never shown
            return {"counted": False}
        if kind in ("complete", "skip"):
            if kinds & {"complete", "skip"}:
                return {"counted": False}
            if kind == "complete":
                c.completes += 1
            else:
                c.skips += 1
        elif "click" in kinds:
            return {"counted": False}
        else:
            c.clicks += 1
    db.add(AdEvent(campaign_id=cid, user_id=user.id, kind=kind, placement=placement[:8]))
    db.commit()
    return {"counted": True}


def end_expired(db: Session) -> int:
    rows = db.query(AdCampaign).filter(AdCampaign.status == "live", AdCampaign.ends_at <= _now()).all()
    for c in rows:
        c.status = "ended"
        _note(db, c.advertiser_id, f"Your ad \"{c.title}\" has finished its run. Check your results and run it again!")
    db.commit()
    return len(rows)


# --------------------------------------------------- admin console actions
def review_list(db: Session, status: str | None) -> list[dict]:
    q = db.query(AdCampaign).order_by(AdCampaign.created_at.desc())
    if status:
        q = q.filter(AdCampaign.status == status)
    out = []
    for c in q.limit(200).all():
        u = db.get(User, c.advertiser_id)
        d = _public(c)
        d["advertiser"] = u.username if u else "unknown"
        d["advertiser_email"] = u.email if u else ""
        out.append(d)
    return out


def approve(db: Session, admin_email: str, cid: str) -> dict:
    c = db.query(AdCampaign).filter(AdCampaign.id == cid).with_for_update().first()
    if not c or c.status != "pending_review":
        raise PromoError(409, "This ad is not waiting for review.")
    now = _now()
    c.status, c.starts_at, c.ends_at = "live", now, now + timedelta(days=c.days)   # the clock starts when it goes live
    c.reviewed_by, c.reviewed_at, c.review_note = admin_email, now, None
    _note(db, c.advertiser_id, f"Your ad \"{c.title}\" is approved and live for {c.days} day(s).")
    db.commit()
    return _public(c)


def reject(db: Session, admin_email: str, cid: str, reason: str) -> dict:
    reason = rules.clean_text(reason, 300)
    if len(reason) < 3:
        raise PromoError(422, "Give the advertiser a reason.")
    c = db.query(AdCampaign).filter(AdCampaign.id == cid).with_for_update().first()
    if not c or c.status not in ("pending_review", "live"):
        raise PromoError(409, "This ad cannot be rejected now.")
    c.status, c.review_note, c.reviewed_by, c.reviewed_at = "rejected", reason, admin_email, _now()
    c.refund_state = "due" if c.paid_at else "none"        # rejected ads get their money back
    _note(db, c.advertiser_id, f"Your ad \"{c.title}\" was not approved: {reason}. Your payment will be refunded.")
    db.commit()
    return _public(c)


def mark_refunded(db: Session, admin_email: str, cid: str) -> dict:
    c = db.query(AdCampaign).filter(AdCampaign.id == cid).with_for_update().first()
    if not c or c.refund_state != "due":
        raise PromoError(409, "No refund is due for this ad.")
    c.refund_state = "done"
    db.add(RevenueEvent(kind="refund", user_id=c.advertiser_id, amount_cents=-c.price_cents, provider="manual", ref=c.id))
    _note(db, c.advertiser_id, f"We refunded ${c.price_cents / 100:.2f} for your ad \"{c.title}\".")
    db.commit()
    return _public(c)
