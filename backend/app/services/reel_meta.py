"""Reel categories, hashtags, tagged users, audience, discovery and licensed music.

Design notes
* Everything here lives in NEW tables (models/reel_meta.py); the existing
  `reels` table is untouched, and a Reel without a `reel_meta` row is simply a
  public Reel with no category (how every Reel posted before this feature behaves).
* Every rule is enforced here on the server. The app's pickers are a convenience,
  never the protection.
* Discovery is deliberately plain: recency and real engagement, no boosts. Trending
  hashtags count DIFFERENT creators, so one account cannot make a tag trend, and
  feeds spread creators out so no one account fills a page.
"""

from __future__ import annotations

import json
from collections import defaultdict
from datetime import datetime, timedelta, timezone

from sqlalchemy import desc, distinct, func, or_
from sqlalchemy.orm import Session

from app.models.reel_meta import MusicTrack, ReelHashtag, ReelMeta, ReelTag, ReelTagSetting
from app.models.reels import Reel, UserFollow
from app.models.safety import MediaFile, UserReport
from app.models.social import Friendship, Notification
from app.models.user import User
from app.services import reel_meta_rules as rules
from app.services import reels_rules
from app.services.media import BadMedia, save_media
from app.services.reels import ReelError
from app.services.safety import blocked_ids, is_friend
from app.services.userextra import extras


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _aware(dt: datetime) -> datetime:
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


# ------------------------------------------------------------ reading
def meta_for(db: Session, reel_ids: list[str], hidden: set[str] | frozenset = frozenset(), viewer_id: str = "") -> dict[str, dict]:
    """category / hashtags / tagged people / audience / cover for many Reels in 4 queries.
    People the viewer has a block with (either direction) are left out of `tags`."""
    if not reel_ids:
        return {}
    metas = {m.reel_id: m for m in db.query(ReelMeta).filter(ReelMeta.reel_id.in_(reel_ids)).all()}
    tags: dict[str, list[str]] = defaultdict(list)
    for h in db.query(ReelHashtag).filter(ReelHashtag.reel_id.in_(reel_ids)).order_by(ReelHashtag.tag).all():
        tags[h.reel_id].append(h.tag)
    tagged = db.query(ReelTag).filter(ReelTag.reel_id.in_(reel_ids), ReelTag.status == "active").order_by(ReelTag.created_at).all()
    uids = list({t.tagged_user_id for t in tagged if t.tagged_user_id not in hidden})
    users = {u.id: u for u in db.query(User).filter(User.id.in_(uids)).all()} if uids else {}
    people: dict[str, list[dict]] = defaultdict(list)
    for t in tagged:
        u = users.get(t.tagged_user_id)
        if u is not None:
            people[t.reel_id].append({"id": t.id, "user_id": u.id, "username": u.username, "mine": u.id == viewer_id})
    from app.services import sounds as _sounds           # local import: sounds imports ReelError via reels
    sound_of = _sounds.for_reels(db, reel_ids)
    out = {}
    for rid in reel_ids:
        m = metas.get(rid)
        out[rid] = {
            "category": m.category if m else None,
            "visibility": m.visibility if m else "public",
            "cover_url": m.cover_url if m else None,
            "duration_ms": m.duration_ms if m else None,
            "hashtags": tags.get(rid, []),
            "tags": people.get(rid, []),
            "sound": sound_of.get(rid),
        }
    return out


def visibility_of(db: Session, reel_id: str) -> str:
    m = db.get(ReelMeta, reel_id)
    return m.visibility if m else "public"


def can_view_reel(db: Session, viewer: User, reel: Reel) -> bool:
    m = db.get(ReelMeta, reel.id)
    if m is None or m.visibility == "public":
        return True
    return rules.can_view(
        m.visibility,
        is_owner=reel.user_id == viewer.id,
        is_follower=db.get(UserFollow, (viewer.id, reel.user_id)) is not None,
        is_admin=viewer.role == "admin",
    )


def filter_viewable(db: Session, viewer: User, reels: list[Reel]) -> list[Reel]:
    """Drop Reels this viewer may not watch (followers-only / only-me)."""
    if not reels:
        return reels
    restricted = {m.reel_id: m.visibility for m in
                  db.query(ReelMeta).filter(ReelMeta.reel_id.in_([r.id for r in reels]), ReelMeta.visibility != "public").all()}
    if not restricted:
        return reels
    owners = list({r.user_id for r in reels if r.id in restricted and r.user_id != viewer.id})
    followed = {f.following_id for f in db.query(UserFollow).filter(
        UserFollow.follower_id == viewer.id, UserFollow.following_id.in_(owners)).all()} if owners else set()
    return [r for r in reels if r.id not in restricted or rules.can_view(
        restricted[r.id], is_owner=r.user_id == viewer.id, is_follower=r.user_id in followed,
        is_admin=viewer.role == "admin")]


# ------------------------------------------------------------ posting
class Prepared:
    """Validated extras for a new Reel."""
    def __init__(self, category, hashtags, tagged_ids, visibility):
        self.category, self.hashtags, self.tagged_ids, self.visibility = category, hashtags, tagged_ids, visibility


def prepare(caption: str, category, hashtags, tagged_ids, visibility) -> Prepared:
    try:
        return Prepared(
            rules.clean_category(category),
            rules.collect_hashtags(caption, rules.parse_id_list(hashtags, 50) if hashtags else []),
            rules.parse_id_list(tagged_ids),
            rules.clean_visibility(visibility),
        )
    except ValueError as e:
        raise ReelError(422, str(e)) from None


def check_not_spam(db: Session, user: User, caption: str) -> None:
    if not caption:
        return
    same = db.query(Reel).filter(Reel.user_id == user.id, Reel.caption == caption,
                                 Reel.created_at >= _now() - timedelta(days=1)).count()
    if same >= rules.MAX_SAME_CAPTION_PER_DAY:
        raise ReelError(429, "You already posted this caption today. Write something new.")


def attach(db: Session, owner: User, reel: Reel, p: Prepared, *, cover_url: str | None, duration_ms: int | None) -> tuple[list[dict], list[dict]]:
    """Store the extras for a Reel that was just added (not yet committed).
    Returns (tagged, skipped)."""
    db.add(ReelMeta(reel_id=reel.id, category=p.category, visibility=p.visibility, cover_url=cover_url, duration_ms=duration_ms))
    for t in p.hashtags:
        db.add(ReelHashtag(reel_id=reel.id, tag=t))
    db.flush()
    return tag_users(db, owner, reel, p.tagged_ids, p.visibility)


# ------------------------------------------------------------ tagging
def tag_users(db: Session, owner: User, reel: Reel, user_ids: list[str], visibility: str | None = None) -> tuple[list[dict], list[dict]]:
    """Tag people in one of the owner's Reels. Returns (tagged, skipped). Adds the
    in-app notifications; the caller commits and sends the push."""
    if not user_ids:
        return [], []
    visibility = visibility or visibility_of(db, reel.id)
    if visibility == "private":
        return [], [{"id": i, "reason": "Only-me reels cannot tag people."} for i in user_ids]

    existing = {t.tagged_user_id: t for t in db.query(ReelTag).filter(
        ReelTag.reel_id == reel.id, ReelTag.tagged_user_id.in_(user_ids)).all()}
    active = db.query(ReelTag).filter(ReelTag.reel_id == reel.id, ReelTag.status == "active").count()
    today = db.query(ReelTag).filter(ReelTag.tagged_by == owner.id, ReelTag.created_at >= _now() - timedelta(days=1)).count()
    users = {u.id: u for u in db.query(User).filter(User.id.in_(user_ids), User.is_banned.is_(False)).all()}
    hidden = blocked_ids(db, owner.id)
    pref = {s.user_id: s.who_can_tag for s in db.query(ReelTagSetting).filter(ReelTagSetting.user_id.in_(user_ids)).all()}
    followers = {f.follower_id for f in db.query(UserFollow).filter(
        UserFollow.following_id == owner.id, UserFollow.follower_id.in_(user_ids)).all()}

    tagged, skipped = [], []
    for uid in user_ids:
        u = users.get(uid)
        if uid == owner.id:
            reason = "You cannot tag yourself."
        elif u is None or uid in hidden:
            reason = "That person is not available."
        elif uid in existing:
            reason = "Already tagged." if existing[uid].status == "active" else "That person is not available."
        elif active >= rules.MAX_TAGGED_PER_REEL:
            reason = f"A reel can tag up to {rules.MAX_TAGGED_PER_REEL} people."
        elif not rules.can_tag(pref.get(uid, "everyone"), is_friend=is_friend(db, owner.id, uid)):
            reason = f"@{u.username} does not allow tags from you."
        elif visibility == "followers" and uid not in followers:
            reason = f"@{u.username} cannot see followers-only reels."
        else:
            reason = None
        if reason:
            skipped.append({"id": uid, "reason": reason})
            continue
        if today >= rules.MAX_TAGS_PER_DAY:
            raise ReelError(429, "You have tagged a lot of people today. Try again tomorrow.")
        db.add(ReelTag(reel_id=reel.id, tagged_user_id=uid, tagged_by=owner.id))
        db.add(Notification(user_id=uid, type="reel_tag", payload=json.dumps({
            "message": f"@{owner.username} tagged you in a reel", "reel_id": reel.id, "by_id": owner.id})))
        active += 1
        today += 1
        tagged.append({"id": uid, "username": u.username})
    db.flush()
    return tagged, skipped


def push_tagged(owner_username: str, reel_id: str, user_ids: list[str]) -> None:
    """Push notification for new tags (blocking; run it in a background task). The text only
    names who tagged you, never the reel's caption. Quietly does nothing when push is not set up."""
    from app.services import fcm
    for uid in user_ids:
        fcm.send_to_user(uid, {"type": "reel_tag", "reel_id": reel_id}, title="You were tagged",
                         body=f"@{owner_username} tagged you in a reel", kind="tag")


def add_tags(db: Session, owner: User, reel_id: str, user_ids: list[str]) -> dict:
    r = db.get(Reel, reel_id)
    if not r or r.user_id != owner.id:
        raise ReelError(404, "Reel not found.")
    try:
        ids = rules.parse_id_list(user_ids)
    except ValueError as e:
        raise ReelError(422, str(e)) from None
    tagged, skipped = tag_users(db, owner, r, ids)
    db.commit()
    return {"tagged": tagged, "skipped": skipped}


def remove_tag(db: Session, actor: User, reel_id: str, tagged_user_id: str) -> dict:
    """The tagged person, the Reel's owner or an admin can take a tag off."""
    r = db.get(Reel, reel_id)
    t = db.query(ReelTag).filter(ReelTag.reel_id == reel_id, ReelTag.tagged_user_id == tagged_user_id).first()
    if not r or not t or t.status != "active":
        raise ReelError(404, "Tag not found.")
    if actor.id not in (tagged_user_id, r.user_id) and actor.role != "admin":
        raise ReelError(403, "Not allowed.")
    t.status = "removed"
    db.commit()
    return {"ok": True}


_REPORT_REASONS = {"spam", "harassment", "unwanted", "inappropriate", "other"}


def report_tag(db: Session, reporter: User, tag_id: str, reason: str, details: str = "") -> dict:
    """Only the tagged person can report a tag. It is taken off straight away and
    sent to the moderation queue (as target 'reel_tag', against whoever tagged them)."""
    t = db.get(ReelTag, tag_id)
    if not t or t.tagged_user_id != reporter.id:
        raise ReelError(404, "Tag not found.")
    reason = reason if reason in _REPORT_REASONS else "other"
    if t.status != "reported":
        t.status = "reported"
        db.add(UserReport(reporter_id=reporter.id, target_type="reel_tag", target_id=t.id,
                          reported_user_id=t.tagged_by, reason=reason, details=str(details or "")[:500]))
    db.commit()
    return {"ok": True}


def get_tag_setting(db: Session, user_id: str) -> str:
    s = db.get(ReelTagSetting, user_id)
    return s.who_can_tag if s else "everyone"


def set_tag_setting(db: Session, user: User, value: str) -> str:
    try:
        v = rules.clean_tag_privacy(value)
    except ValueError as e:
        raise ReelError(422, str(e)) from None
    s = db.get(ReelTagSetting, user.id)
    if s is None:
        db.add(ReelTagSetting(user_id=user.id, who_can_tag=v))
    else:
        s.who_can_tag = v
    db.commit()
    return v


def suggest_users(db: Session, me: User, q: str, limit: int = 15) -> list[dict]:
    """People you may tag, friends and people you follow first. Anyone who blocked you,
    whom you blocked, or whose tag setting excludes you is left out."""
    q = str(q or "").strip().lstrip("@")[:24]
    limit = max(1, min(limit, 30))
    hidden = blocked_ids(db, me.id)
    friend_ids = set()
    for f in db.query(Friendship).filter(Friendship.status == "accepted",
                                         or_(Friendship.requester_id == me.id, Friendship.addressee_id == me.id)).all():
        friend_ids.add(f.addressee_id if f.requester_id == me.id else f.requester_id)
    following = {f.following_id for f in db.query(UserFollow).filter(UserFollow.follower_id == me.id).all()}

    qry = db.query(User).filter(User.is_banned.is_(False), User.id != me.id)
    if hidden:
        qry = qry.filter(~User.id.in_(list(hidden)))
    if q:
        safe = q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        qry = qry.filter(User.username.ilike(f"{safe}%", escape="\\"))
    else:
        known = list(friend_ids | following)
        if not known:
            return []
        qry = qry.filter(User.id.in_(known))
    rows = qry.order_by(User.username.asc()).limit(200).all()
    pref = {s.user_id: s.who_can_tag for s in db.query(ReelTagSetting).filter(
        ReelTagSetting.user_id.in_([u.id for u in rows])).all()} if rows else {}
    rows = [u for u in rows if rules.can_tag(pref.get(u.id, "everyone"), is_friend=u.id in friend_ids)]
    rows.sort(key=lambda u: (u.id not in friend_ids, u.id not in following, u.username.lower()))
    rows = rows[:limit]
    ex = extras(db, [u.id for u in rows])
    return [{"id": u.id, "username": u.username,
             "avatar_id": u.profile.avatar_id if u.profile else "default",
             "avatar_url": ex[u.id]["avatar_url"], "is_verified": ex[u.id]["is_verified"],
             "is_friend": u.id in friend_ids, "is_following": u.id in following} for u in rows]


# ------------------------------------------------------------ discovery
def _present(db: Session, reels: list[Reel], viewer_id: str) -> list[dict]:
    from app.services import reels as reels_svc      # local: reels.py imports this module lazily too
    return reels_svc._present(db, reels, viewer_id)


def _rank(db: Session, viewer: User, query, limit: int) -> list[dict]:
    """Newest candidates from `query`, minus Reels hidden from this viewer, scored by
    real engagement and age (same formula as the main feed), creators spread out."""
    hidden = blocked_ids(db, viewer.id)
    if hidden:
        query = query.filter(~Reel.user_id.in_(list(hidden)))
    rows = filter_viewable(db, viewer, query.order_by(Reel.created_at.desc()).limit(150).all())
    now = _now()
    rows.sort(key=lambda r: reels_rules.score(r.views, r.likes, r.comments, r.shares,
                                              (now - _aware(r.created_at)).total_seconds() / 3600), reverse=True)
    rows = rules.spread_authors(rows, lambda r: r.user_id)
    return _present(db, rows[:max(1, min(limit, 60))], viewer.id)


def _like_escape(word: str) -> str:
    return word.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def search(db: Session, viewer: User, q: str, limit: int = 40) -> list[dict]:
    """'#tag' words match hashtags (starting with what you typed); other words must
    all appear in the caption."""
    terms = str(q or "").strip().casefold().split()[:6]
    if not terms:
        return []
    query = db.query(Reel)
    for t in terms:
        if t.startswith("#"):
            tag = rules.normalize_tag(t)
            if not tag:
                return []
            query = query.filter(Reel.id.in_(db.query(ReelHashtag.reel_id).filter(
                ReelHashtag.tag.like(f"{_like_escape(tag)}%", escape="\\"))))
        else:
            query = query.filter(Reel.caption.ilike(f"%{_like_escape(t)}%", escape="\\"))
    return _rank(db, viewer, query, limit)


def by_hashtag(db: Session, viewer: User, tag: str, limit: int = 40) -> list[dict]:
    t = rules.normalize_tag(tag)
    if not t:
        raise ReelError(422, "That is not a valid hashtag.")
    return _rank(db, viewer, db.query(Reel).filter(Reel.id.in_(db.query(ReelHashtag.reel_id).filter(ReelHashtag.tag == t))), limit)


def by_category(db: Session, viewer: User, category: str, limit: int = 40) -> list[dict]:
    try:
        c = rules.clean_category(category)
    except ValueError as e:
        raise ReelError(422, str(e)) from None
    if not c:
        raise ReelError(422, "Pick a category.")
    return _rank(db, viewer, db.query(Reel).filter(Reel.id.in_(db.query(ReelMeta.reel_id).filter(ReelMeta.category == c))), limit)


def trending_hashtags(db: Session, limit: int = 20, hours: int = 72) -> list[dict]:
    """Hashtags used by the most DIFFERENT creators lately (a tag one account spams
    does not trend). Only public Reels count."""
    since = _now() - timedelta(hours=hours)
    rows = (db.query(ReelHashtag.tag,
                     func.count(distinct(Reel.user_id)).label("creators"),
                     func.count(distinct(ReelHashtag.reel_id)).label("reels"))
            .join(Reel, Reel.id == ReelHashtag.reel_id)
            .outerjoin(ReelMeta, ReelMeta.reel_id == Reel.id)
            .filter(ReelHashtag.created_at >= since, or_(ReelMeta.reel_id.is_(None), ReelMeta.visibility == "public"))
            .group_by(ReelHashtag.tag)
            .order_by(desc("creators"), desc("reels"), ReelHashtag.tag)
            .limit(max(1, min(limit, 50)) + 30).all())
    from app.models.ops import HashtagRule          # admin curation: banned never shows, pinned always on top
    rules_ = {r.tag: r for r in db.query(HashtagRule).all()}
    out = [{"tag": r.tag, "creators": r.creators, "reels": r.reels} for r in rows if getattr(rules_.get(r.tag), "state", "") != "banned"]
    pinned = [{"tag": r.tag, "creators": 0, "reels": 0, "pinned": True} for r in sorted(rules_.values(), key=lambda x: x.position) if r.state == "pinned"]
    for p in pinned:
        for o in out:
            if o["tag"] == p["tag"]:
                p["creators"], p["reels"] = o["creators"], o["reels"]
    out = pinned + [o for o in out if o["tag"] not in {p["tag"] for p in pinned}]
    return out[:max(1, min(limit, 50))]


def tagged_reels(db: Session, viewer: User, user_id: str) -> list[dict]:
    if user_id != viewer.id and user_id in blocked_ids(db, viewer.id):
        return []
    rows = (db.query(Reel).join(ReelTag, ReelTag.reel_id == Reel.id)
            .filter(ReelTag.tagged_user_id == user_id, ReelTag.status == "active")
            .order_by(Reel.created_at.desc()).limit(60).all())
    hidden = blocked_ids(db, viewer.id)
    rows = [r for r in filter_viewable(db, viewer, rows) if r.user_id not in hidden]
    return _present(db, rows, viewer.id)


# ------------------------------------------------------------ cleanup
def purge(db: Session, reel_ids: list[str]) -> None:
    """Remove the extras (and the cover image) of Reels being deleted."""
    if not reel_ids:
        return
    covers = [m.cover_url for m in db.query(ReelMeta).filter(ReelMeta.reel_id.in_(reel_ids)).all() if m.cover_url]
    mids = [c[7:].split(".")[0] for c in covers if c.startswith("/media/")]
    if mids:
        from app.services import cloud_media
        cloud_media.forget_ids(db, mids)
        db.query(MediaFile).filter(MediaFile.id.in_(mids)).delete(synchronize_session=False)
    for model in (ReelMeta, ReelHashtag, ReelTag):
        db.query(model).filter(model.reel_id.in_(reel_ids)).delete(synchronize_session=False)
    from app.models.sounds import ReelSound
    db.query(ReelSound).filter(ReelSound.reel_id.in_(reel_ids)).delete(synchronize_session=False)


def purge_user(db: Session, user_id: str) -> None:
    db.query(ReelTag).filter(or_(ReelTag.tagged_user_id == user_id, ReelTag.tagged_by == user_id)).delete(synchronize_session=False)
    db.query(ReelTagSetting).filter(ReelTagSetting.user_id == user_id).delete(synchronize_session=False)


# ------------------------------------------------------------ licensed music
def list_music(db: Session) -> list[dict]:
    rows = db.query(MusicTrack).filter(MusicTrack.active.is_(True)).order_by(MusicTrack.title).limit(200).all()
    return [{"id": m.id, "title": m.title, "artist": m.artist, "license": m.license,
             "media_url": m.media_url, "duration_ms": m.duration_ms} for m in rows]


def add_music(db: Session, admin: User, title: str, artist: str, license_: str, data: bytes, filename: str, duration_ms: int | None) -> dict:
    if admin.role != "admin":
        raise ReelError(403, "Only admins can add music.")
    title, license_ = str(title or "").strip()[:80], str(license_ or "").strip()[:120]
    if not title:
        raise ReelError(422, "A title is required.")
    try:
        url = save_media(db, admin.id, data, filename, only=("audio",))
    except BadMedia as e:
        raise ReelError(400, str(e)) from None
    m = MusicTrack(title=title, artist=str(artist or "").strip()[:80], license=license_, media_url=url,
                   duration_ms=duration_ms, created_by=admin.id)
    db.add(m)
    db.commit()
    return {"id": m.id, "title": m.title, "artist": m.artist, "license": m.license, "media_url": m.media_url,
            "duration_ms": m.duration_ms}


def remove_music(db: Session, admin: User, track_id: str) -> dict:
    if admin.role != "admin":
        raise ReelError(403, "Only admins can remove music.")
    m = db.get(MusicTrack, track_id)
    if not m:
        raise ReelError(404, "Track not found.")
    m.active = False          # keep the row: Reels already published with it stay valid
    db.commit()
    return {"ok": True}
