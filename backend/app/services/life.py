"""Lifestyle feed for verified accounts: posts that last 3 days, views, likes,
comments and view-milestone awards."""

from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models.life import CreatorAward, CreatorStat, LifeComment, LifeLike, LifePost, LifeView
from app.models.safety import MediaFile
from app.models.social import Notification
from app.models.user import User
from app.services import life_rules as rules
from app.services.media import BadMedia, save_media
from app.services.safety import blocked_ids
from app.services.userextra import extras, verified_bulk

log = logging.getLogger(__name__)


class LifeError(Exception):
    def __init__(self, status_code: int, message: str):
        super().__init__(message)
        self.status_code = status_code
        self.message = message


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _aware(dt: datetime) -> datetime:
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _media_id(url: str) -> str | None:
    if url.startswith("/media/"):
        return url[7:].split(".")[0]
    return None


def _live(q):
    return q.filter(LifePost.expires_at > _now())


# ------------------------------------------------------------ presentation
def _top_award(db: Session, user_ids: list[str]) -> dict[str, dict]:
    if not user_ids:
        return {}
    out: dict[str, dict] = {}
    for a in db.query(CreatorAward).filter(CreatorAward.user_id.in_(user_ids)).all():
        cur = out.get(a.user_id)
        if cur is None or a.milestone > cur["views"]:
            out[a.user_id] = {"name": a.name, "views": a.milestone}
    return out


def _present(db: Session, posts: list[LifePost], viewer_id: str) -> list[dict]:
    if not posts:
        return []
    uids = list({p.user_id for p in posts})
    users = {u.id: u for u in db.query(User).filter(User.id.in_(uids)).all()}
    ex = extras(db, uids)
    awards = _top_award(db, uids)
    ids = [p.id for p in posts]
    liked = {r.post_id for r in db.query(LifeLike).filter(LifeLike.post_id.in_(ids), LifeLike.user_id == viewer_id).all()}
    out = []
    for p in posts:
        u = users.get(p.user_id)
        if not u:
            continue
        out.append({
            "id": p.id, "caption": p.caption, "media_url": p.media_url, "media_kind": p.media_kind,
            "views": p.views, "likes": p.likes, "comments": p.comments,
            "liked_by_me": p.id in liked, "mine": p.user_id == viewer_id,
            "created_at": _aware(p.created_at).isoformat(),
            "expires_at": _aware(p.expires_at).isoformat(),
            "seconds_left": rules.seconds_left(p.expires_at),
            "author": {
                "id": u.id, "username": u.username,
                "avatar_id": u.profile.avatar_id if u.profile else "default",
                "avatar_url": ex[u.id]["avatar_url"], "is_verified": ex[u.id]["is_verified"],
                "top_award": awards.get(u.id),
            },
        })
    return out


# ------------------------------------------------------------ posting
def create_post(db: Session, user: User, caption: str, data: bytes, filename: str) -> dict:
    if user.id not in verified_bulk(db, [user.id]):
        raise LifeError(403, "Only verified accounts can post here.")
    recent = db.query(LifePost).filter(LifePost.user_id == user.id, LifePost.created_at >= _now() - timedelta(days=1)).count()
    if recent >= rules.MAX_POSTS_PER_DAY:
        raise LifeError(429, "You have reached today's posting limit.")
    caption = rules.clean_text(caption, rules.MAX_CAPTION)
    try:
        url = save_media(db, user.id, data, filename, only=("image", "video"))
    except BadMedia as e:
        raise LifeError(400, str(e)) from None
    kind = "video" if url.rsplit(".", 1)[-1] in ("mp4", "mov", "webm") else "image"
    now = _now()
    post = LifePost(user_id=user.id, caption=caption, media_url=url, media_kind=kind,
                    created_at=now, expires_at=rules.expires_at(now))
    db.add(post)
    db.commit()
    db.refresh(post)
    return _present(db, [post], user.id)[0]


def delete_post(db: Session, user: User, post_id: str) -> None:
    p = db.get(LifePost, post_id)
    if not p:
        raise LifeError(404, "Post not found.")
    if p.user_id != user.id and user.role != "admin":
        raise LifeError(403, "You can only delete your own posts.")
    _remove_posts(db, [p])
    db.commit()


def _remove_posts(db: Session, posts: list[LifePost]) -> None:
    """Delete posts and everything attached (views, likes, comments, the media file).
    The creator's lifetime view total and awards are NOT touched."""
    ids = [p.id for p in posts]
    if not ids:
        return
    mids = [m for m in (_media_id(p.media_url) for p in posts) if m]
    db.query(LifeView).filter(LifeView.post_id.in_(ids)).delete(synchronize_session=False)
    db.query(LifeLike).filter(LifeLike.post_id.in_(ids)).delete(synchronize_session=False)
    db.query(LifeComment).filter(LifeComment.post_id.in_(ids)).delete(synchronize_session=False)
    if mids:
        from app.services import cloud_media
        cloud_media.forget_ids(db, mids)
        db.query(MediaFile).filter(MediaFile.id.in_(mids)).delete(synchronize_session=False)
    db.query(LifePost).filter(LifePost.id.in_(ids)).delete(synchronize_session=False)


def purge_expired(db: Session, batch: int = 200) -> int:
    """Auto-delete posts older than 3 days (also hidden from every query the moment they expire)."""
    posts = db.query(LifePost).filter(LifePost.expires_at <= _now()).limit(batch).all()
    if not posts:
        return 0
    _remove_posts(db, posts)
    db.commit()
    return len(posts)


def purge_user(db: Session, user_id: str) -> None:
    """Used by delete-account: remove everything a user posted, liked, commented, viewed, earned."""
    posts = db.query(LifePost).filter(LifePost.user_id == user_id).all()
    _remove_posts(db, posts)
    db.query(LifeLike).filter(LifeLike.user_id == user_id).delete(synchronize_session=False)
    db.query(LifeView).filter(LifeView.viewer_id == user_id).delete(synchronize_session=False)
    db.query(LifeComment).filter(LifeComment.user_id == user_id).delete(synchronize_session=False)
    db.query(CreatorAward).filter(CreatorAward.user_id == user_id).delete(synchronize_session=False)
    db.query(CreatorStat).filter(CreatorStat.user_id == user_id).delete(synchronize_session=False)


# ------------------------------------------------------------ reading
def feed(db: Session, viewer: User, before: str | None, limit: int) -> dict:
    limit = max(1, min(limit, 30))
    hidden = blocked_ids(db, viewer.id)
    q = _live(db.query(LifePost))
    if hidden:
        q = q.filter(~LifePost.user_id.in_(list(hidden)))
    if before:
        try:
            q = q.filter(LifePost.created_at < datetime.fromisoformat(before))
        except ValueError:
            pass
    rows = q.order_by(LifePost.created_at.desc()).limit(limit + 1).all()
    more = len(rows) > limit
    rows = rows[:limit]
    return {"posts": _present(db, rows, viewer.id), "next_before": _aware(rows[-1].created_at).isoformat() if more and rows else None}


def user_posts(db: Session, viewer: User, user_id: str) -> list[dict]:
    if user_id != viewer.id and user_id in blocked_ids(db, viewer.id):
        return []
    rows = _live(db.query(LifePost)).filter(LifePost.user_id == user_id).order_by(LifePost.created_at.desc()).all()
    return _present(db, rows, viewer.id)


# ------------------------------------------------------------ interaction
def _visible_post(db: Session, viewer: User, post_id: str) -> LifePost:
    p = _live(db.query(LifePost)).filter(LifePost.id == post_id).first()
    if not p or (p.user_id != viewer.id and p.user_id in blocked_ids(db, viewer.id)):
        raise LifeError(404, "Post not found.")
    return p


def register_view(db: Session, viewer: User, post_id: str) -> dict:
    """Count one view per person per post (never the author's own)."""
    p = _visible_post(db, viewer, post_id)
    if p.user_id == viewer.id:
        return {"counted": False, "views": p.views}
    try:
        db.add(LifeView(post_id=p.id, viewer_id=viewer.id))
        db.flush()
    except IntegrityError:
        db.rollback()
        return {"counted": False, "views": p.views}

    p = db.query(LifePost).filter(LifePost.id == post_id).with_for_update().first()
    p.views += 1
    stat = db.query(CreatorStat).filter(CreatorStat.user_id == p.user_id).with_for_update().first()
    if stat is None:
        stat = CreatorStat(user_id=p.user_id, total_views=0)
        db.add(stat)
        db.flush()
    old = int(stat.total_views)
    stat.total_views = old + 1
    earned = rules.new_awards(old, old + 1)
    for need, name in earned:
        db.add(CreatorAward(user_id=p.user_id, milestone=need, name=name))
        db.add(Notification(user_id=p.user_id, type="award", payload=json.dumps(
            {"award": name, "views": need,
             "message": f"You earned the {name} award for reaching {need:,} views!"})))
    db.commit()
    return {"counted": True, "views": p.views}


def toggle_like(db: Session, viewer: User, post_id: str) -> dict:
    p = _visible_post(db, viewer, post_id)
    existing = db.get(LifeLike, (p.id, viewer.id))
    if existing:
        db.delete(existing)
        p.likes = max(0, p.likes - 1)
        liked = False
    else:
        db.add(LifeLike(post_id=p.id, user_id=viewer.id))
        p.likes += 1
        liked = True
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
    return {"liked": liked, "likes": p.likes}


def list_comments(db: Session, viewer: User, post_id: str, limit: int = 100) -> list[dict]:
    p = _visible_post(db, viewer, post_id)
    hidden = blocked_ids(db, viewer.id)
    rows = db.query(LifeComment).filter(LifeComment.post_id == p.id).order_by(LifeComment.created_at).limit(min(limit, 200)).all()
    rows = [c for c in rows if c.user_id not in hidden]
    uids = list({c.user_id for c in rows})
    users = {u.id: u for u in db.query(User).filter(User.id.in_(uids)).all()} if uids else {}
    ex = extras(db, uids)
    return [{"id": c.id, "text": c.text, "created_at": _aware(c.created_at).isoformat(),
             "mine": c.user_id == viewer.id, "can_delete": c.user_id == viewer.id or p.user_id == viewer.id,
             "author": {"id": c.user_id, "username": users[c.user_id].username if c.user_id in users else "unknown",
                        "avatar_id": users[c.user_id].profile.avatar_id if c.user_id in users and users[c.user_id].profile else "default",
                        "avatar_url": ex[c.user_id]["avatar_url"], "is_verified": ex[c.user_id]["is_verified"]}}
            for c in rows]


def add_comment(db: Session, viewer: User, post_id: str, text: str) -> dict:
    p = _visible_post(db, viewer, post_id)
    text = rules.clean_text(text, rules.MAX_COMMENT)
    if not text:
        raise LifeError(422, "Write something first.")
    db.add(LifeComment(post_id=p.id, user_id=viewer.id, text=text))
    p.comments += 1
    db.commit()
    return {"comments": p.comments}


def delete_comment(db: Session, viewer: User, comment_id: str) -> dict:
    c = db.get(LifeComment, comment_id)
    if not c:
        raise LifeError(404, "Comment not found.")
    p = db.get(LifePost, c.post_id)
    if c.user_id != viewer.id and not (p and p.user_id == viewer.id) and viewer.role != "admin":
        raise LifeError(403, "Not allowed.")
    db.delete(c)
    if p:
        p.comments = max(0, p.comments - 1)
    db.commit()
    return {"ok": True}


# ------------------------------------------------------------ creator page
def ladder(db: Session | None = None, user_id: str | None = None) -> list[dict]:
    earned = {}
    if db is not None and user_id:
        earned = {a.milestone: a.earned_at for a in db.query(CreatorAward).filter(CreatorAward.user_id == user_id).all()}
    return [{"views": need, "name": name, "earned": need in earned,
             "earned_at": _aware(earned[need]).isoformat() if need in earned else None} for need, name in rules.AWARDS]


def dashboard(db: Session, user: User) -> dict:
    stat = db.get(CreatorStat, user.id)
    total = int(stat.total_views) if stat else 0
    live = _live(db.query(LifePost)).filter(LifePost.user_id == user.id).order_by(LifePost.created_at.desc()).all()
    return {
        "is_verified": user.id in verified_bulk(db, [user.id]),
        "total_views": total,
        "active_posts": len(live),
        "active_likes": sum(p.likes for p in live),
        "active_comments": sum(p.comments for p in live),
        "progress": rules.progress_to_next(total),
        "awards": ladder(db, user.id),
        "posts": _present(db, live, user.id),
        "post_lifetime_days": rules.POST_TTL.days,
    }
