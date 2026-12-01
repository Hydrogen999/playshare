"""Reels: short videos from any user, with likes, comments, shares and a
'For you' / 'Following' feed."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models.reels import Reel, ReelComment, ReelLike, ReelView, UserFollow
from app.models.safety import MediaFile
from app.models.user import User
from app.services import reels_rules as rules
from app.services.media import BadMedia, save_media
from app.services.safety import blocked_ids
from app.services.userextra import extras


class ReelError(Exception):
    def __init__(self, status_code: int, message: str):
        super().__init__(message)
        self.status_code = status_code
        self.message = message


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _aware(dt: datetime) -> datetime:
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _media_id(url: str) -> str | None:
    return url[7:].split(".")[0] if url.startswith("/media/") else None


def _present(db: Session, reels: list[Reel], viewer_id: str) -> list[dict]:
    if not reels:
        return []
    uids = list({r.user_id for r in reels})
    users = {u.id: u for u in db.query(User).filter(User.id.in_(uids)).all()}
    ex = extras(db, uids)
    ids = [r.id for r in reels]
    liked = {x.reel_id for x in db.query(ReelLike).filter(ReelLike.reel_id.in_(ids), ReelLike.user_id == viewer_id).all()}
    following = {x.following_id for x in db.query(UserFollow).filter(UserFollow.follower_id == viewer_id, UserFollow.following_id.in_(uids)).all()}
    out = []
    for r in reels:
        u = users.get(r.user_id)
        if not u:
            continue
        out.append({
            "id": r.id, "caption": r.caption, "media_url": r.media_url, "allow_download": r.allow_download,
            "views": r.views, "likes": r.likes, "comments": r.comments, "shares": r.shares,
            "liked_by_me": r.id in liked, "mine": r.user_id == viewer_id,
            "created_at": _aware(r.created_at).isoformat(),
            "author": {"id": u.id, "username": u.username,
                       "avatar_id": u.profile.avatar_id if u.profile else "default",
                       "avatar_url": ex[u.id]["avatar_url"], "is_verified": ex[u.id]["is_verified"],
                       "is_following": u.id in following},
        })
    return out


# ------------------------------------------------------------ posting
def create_reel(db: Session, user: User, caption: str, data: bytes, filename: str, allow_download: bool) -> dict:
    recent = db.query(Reel).filter(Reel.user_id == user.id, Reel.created_at >= _now() - timedelta(days=1)).count()
    if recent >= rules.MAX_REELS_PER_DAY:
        raise ReelError(429, "You have reached today's reel limit.")
    try:
        url = save_media(db, user.id, data, filename, only=("video",))
    except BadMedia as e:
        raise ReelError(400, str(e)) from None
    reel = Reel(user_id=user.id, caption=rules.clean_caption(caption), media_url=url, allow_download=allow_download)
    db.add(reel)
    db.commit()
    db.refresh(reel)
    return _present(db, [reel], user.id)[0]


def _remove(db: Session, reels: list[Reel]) -> None:
    ids = [r.id for r in reels]
    if not ids:
        return
    mids = [m for m in (_media_id(r.media_url) for r in reels) if m]
    for model in (ReelView, ReelLike):
        db.query(model).filter(model.reel_id.in_(ids)).delete(synchronize_session=False)
    db.query(ReelComment).filter(ReelComment.reel_id.in_(ids)).delete(synchronize_session=False)
    if mids:
        db.query(MediaFile).filter(MediaFile.id.in_(mids)).delete(synchronize_session=False)
    db.query(Reel).filter(Reel.id.in_(ids)).delete(synchronize_session=False)


def delete_reel(db: Session, user: User, reel_id: str) -> None:
    r = db.get(Reel, reel_id)
    if not r:
        raise ReelError(404, "Reel not found.")
    if r.user_id != user.id and user.role != "admin":
        raise ReelError(403, "You can only delete your own reels.")
    _remove(db, [r])
    db.commit()


def purge_user(db: Session, user_id: str) -> None:
    _remove(db, db.query(Reel).filter(Reel.user_id == user_id).all())
    db.query(ReelLike).filter(ReelLike.user_id == user_id).delete(synchronize_session=False)
    db.query(ReelView).filter(ReelView.viewer_id == user_id).delete(synchronize_session=False)
    db.query(ReelComment).filter(ReelComment.user_id == user_id).delete(synchronize_session=False)
    db.query(UserFollow).filter((UserFollow.follower_id == user_id) | (UserFollow.following_id == user_id)).delete(synchronize_session=False)


# ------------------------------------------------------------ feeds
def feed(db: Session, viewer: User, tab: str, offset: int, limit: int) -> dict:
    hidden = blocked_ids(db, viewer.id)
    q = db.query(Reel)
    if hidden:
        q = q.filter(~Reel.user_id.in_(list(hidden)))
    if tab == "following":
        ids = [f.following_id for f in db.query(UserFollow).filter(UserFollow.follower_id == viewer.id).all()]
        if not ids:
            return {"reels": [], "next_offset": None}
        rows = q.filter(Reel.user_id.in_(ids)).order_by(Reel.created_at.desc()).limit(200).all()
    else:
        since = _now() - timedelta(days=rules.FEED_WINDOW_DAYS)
        rows = q.filter(Reel.created_at >= since, Reel.user_id != viewer.id).order_by(Reel.created_at.desc()).limit(rules.CANDIDATES).all()
        now = _now()
        rows.sort(key=lambda r: rules.score(r.views, r.likes, r.comments, r.shares,
                                            (now - _aware(r.created_at)).total_seconds() / 3600), reverse=True)
    chunk, nxt = rules.page(rows, offset, limit)
    return {"reels": _present(db, chunk, viewer.id), "next_offset": nxt}


def user_reels(db: Session, viewer: User, user_id: str) -> list[dict]:
    if user_id != viewer.id and user_id in blocked_ids(db, viewer.id):
        return []
    rows = db.query(Reel).filter(Reel.user_id == user_id).order_by(Reel.created_at.desc()).limit(60).all()
    return _present(db, rows, viewer.id)


def get_reel(db: Session, viewer: User, reel_id: str) -> Reel:
    r = db.get(Reel, reel_id)
    if not r or (r.user_id != viewer.id and r.user_id in blocked_ids(db, viewer.id)):
        raise ReelError(404, "Reel not found.")
    return r


# ------------------------------------------------------------ interaction
def register_view(db: Session, viewer: User, reel_id: str) -> dict:
    r = get_reel(db, viewer, reel_id)
    if r.user_id == viewer.id:
        return {"counted": False, "views": r.views}
    try:
        db.add(ReelView(reel_id=r.id, viewer_id=viewer.id))
        db.flush()
    except IntegrityError:
        db.rollback()
        return {"counted": False, "views": r.views}
    r = db.query(Reel).filter(Reel.id == reel_id).with_for_update().first()
    r.views += 1
    db.commit()
    return {"counted": True, "views": r.views}


def toggle_like(db: Session, viewer: User, reel_id: str) -> dict:
    r = get_reel(db, viewer, reel_id)
    existing = db.get(ReelLike, (r.id, viewer.id))
    if existing:
        db.delete(existing)
        r.likes = max(0, r.likes - 1)
        liked = False
    else:
        db.add(ReelLike(reel_id=r.id, user_id=viewer.id))
        r.likes += 1
        liked = True
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
    return {"liked": liked, "likes": r.likes}


def add_share(db: Session, viewer: User, reel_id: str) -> dict:
    r = get_reel(db, viewer, reel_id)
    r.shares += 1
    db.commit()
    return {"shares": r.shares}


def list_comments(db: Session, viewer: User, reel_id: str) -> list[dict]:
    r = get_reel(db, viewer, reel_id)
    hidden = blocked_ids(db, viewer.id)
    rows = [c for c in db.query(ReelComment).filter(ReelComment.reel_id == r.id).order_by(ReelComment.created_at).limit(200).all()
            if c.user_id not in hidden]
    uids = list({c.user_id for c in rows})
    users = {u.id: u for u in db.query(User).filter(User.id.in_(uids)).all()} if uids else {}
    ex = extras(db, uids)
    return [{"id": c.id, "text": c.text, "created_at": _aware(c.created_at).isoformat(),
             "mine": c.user_id == viewer.id, "can_delete": c.user_id == viewer.id or r.user_id == viewer.id,
             "author": {"id": c.user_id, "username": users[c.user_id].username if c.user_id in users else "unknown",
                        "avatar_id": users[c.user_id].profile.avatar_id if c.user_id in users and users[c.user_id].profile else "default",
                        "avatar_url": ex[c.user_id]["avatar_url"], "is_verified": ex[c.user_id]["is_verified"]}}
            for c in rows]


def add_comment(db: Session, viewer: User, reel_id: str, text: str) -> dict:
    r = get_reel(db, viewer, reel_id)
    text = rules.clean_comment(text)
    if not text:
        raise ReelError(422, "Write something first.")
    db.add(ReelComment(reel_id=r.id, user_id=viewer.id, text=text))
    r.comments += 1
    db.commit()
    return {"comments": r.comments}


def delete_comment(db: Session, viewer: User, comment_id: str) -> dict:
    c = db.get(ReelComment, comment_id)
    if not c:
        raise ReelError(404, "Comment not found.")
    r = db.get(Reel, c.reel_id)
    if c.user_id != viewer.id and not (r and r.user_id == viewer.id) and viewer.role != "admin":
        raise ReelError(403, "Not allowed.")
    db.delete(c)
    if r:
        r.comments = max(0, r.comments - 1)
    db.commit()
    return {"ok": True}
