"""Who connected from where, and which country's content to show first."""
from datetime import datetime, timedelta, timezone

from sqlalchemy import func

from app.models.access_event import AccessEvent
from app.models.user import User

MONEY = ("/payments", "/premium", "/earnings", "/gifts", "/streams")


def record(db, user_id, request):
    h = request.headers
    fwd = h.get("x-forwarded-for", "").split(",")[-1].strip()
    ip = (h.get("cf-connecting-ip") or fwd or (request.client.host if request.client else ""))[:64]
    country = h.get("cf-ipcountry", "").upper()[:2]
    country = "" if country in ("XX", "T1") else country
    device = h.get("user-agent", "")[:200]
    from app.services.geo_rules import lock_country
    lock_country(db, user_id, country)
    money = request.method == "POST" and any(p in request.url.path for p in MONEY)
    if not money:      # ordinary browsing: one row per network and device per day
        seen = db.query(AccessEvent.id).filter(AccessEvent.user_id == user_id, AccessEvent.ip == ip,
                                               AccessEvent.device == device,
                                               AccessEvent.at >= datetime.now(timezone.utc) - timedelta(days=1)).first()
        if seen:
            return
    db.add(AccessEvent(user_id=user_id, ip=ip, country=country, device=device,
                       action=f"{request.method} {request.url.path}"[:120]))
    db.commit()


def _newest(db):
    """Ids of each user's latest row with a known country (the database does the work)."""
    return db.query(func.max(AccessEvent.id)).filter(AccessEvent.country != "").group_by(AccessEvent.user_id)


def local_users(db, viewer_id, skip, limit):
    """Newest accounts in the viewer's country, however old they are compared with other countries'."""
    mine = countries(db, [viewer_id]).get(viewer_id)
    if not mine:
        return []
    here = db.query(AccessEvent.user_id).filter(AccessEvent.id.in_(_newest(db)), AccessEvent.country == mine)
    elsewhere = db.query(AccessEvent.user_id).filter(AccessEvent.id.in_(_newest(db)), AccessEvent.country != mine)
    by_profile = db.query(User.id).join(User.profile).filter(User.profile.property.mapper.class_.country == mine,
                                                            ~User.id.in_(elsewhere))
    q = db.query(User.id).filter(User.is_banned.is_(False), ~User.id.in_(list(skip)),
                                 User.id.in_(here) | User.id.in_(by_profile))
    return [i for (i,) in q.order_by(User.created_at.desc()).limit(limit).all()]


def countries(db, user_ids):
    """Latest connection country for each user, or the profile country if none is known."""
    ids = list(set(user_ids))
    out = {u.id: (u.profile.country if u.profile else "") or "" for u in db.query(User).filter(User.id.in_(ids))}
    newest = _newest(db).filter(AccessEvent.user_id.in_(ids))
    out.update(dict(db.query(AccessEvent.user_id, AccessEvent.country).filter(AccessEvent.id.in_(newest)).all()))
    return out


def local_first(db, viewer_id, items, owner):
    """About 9 from the viewer's country to every 1 from elsewhere, keeping each group's ranking."""
    where = countries(db, [viewer_id] + [owner(i) for i in items])
    mine = where.get(viewer_id)
    if not mine:
        return items
    near = [i for i in items if where.get(owner(i)) == mine]
    far = [i for i in items if where.get(owner(i)) != mine]
    out = []
    while near or far:
        out += near[:9] + far[:1]
        near, far = near[9:], far[1:]
    return out
