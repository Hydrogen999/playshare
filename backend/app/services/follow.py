"""Following (one-way) between users."""

from __future__ import annotations

import json

from sqlalchemy import or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models.reels import Reel, UserFollow
from app.models.social import Notification
from app.models.user import User
from app.services.safety import blocked_ids, is_blocked
from app.services.userextra import extras


class FollowError(Exception):
    def __init__(self, status_code: int, message: str):
        super().__init__(message)
        self.status_code = status_code
        self.message = message


def follow(db: Session, me: User, target_id: str) -> dict:
    if target_id == me.id:
        raise FollowError(400, "You cannot follow yourself.")
    target = db.get(User, target_id)
    if not target or target.is_banned:
        raise FollowError(404, "User not found.")
    if is_blocked(db, me.id, target_id):
        raise FollowError(403, "You can't follow this user.")
    if db.get(UserFollow, (me.id, target_id)) is None:
        db.add(UserFollow(follower_id=me.id, following_id=target_id))
        db.add(Notification(user_id=target_id, type="follow", payload=json.dumps(
            {"user_id": me.id, "username": me.username, "message": f"{me.username} started following you."})))
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
    return stats(db, me.id, target_id)


def unfollow(db: Session, me: User, target_id: str) -> dict:
    db.query(UserFollow).filter(UserFollow.follower_id == me.id, UserFollow.following_id == target_id).delete()
    db.commit()
    return stats(db, me.id, target_id)


def remove_between(db: Session, a: str, b: str) -> None:
    """Used when someone is blocked: nobody follows anybody."""
    db.query(UserFollow).filter(or_(
        (UserFollow.follower_id == a) & (UserFollow.following_id == b),
        (UserFollow.follower_id == b) & (UserFollow.following_id == a))).delete(synchronize_session=False)


def stats(db: Session, viewer_id: str, user_id: str) -> dict:
    return {
        "followers": db.query(UserFollow).filter(UserFollow.following_id == user_id).count(),
        "following": db.query(UserFollow).filter(UserFollow.follower_id == user_id).count(),
        "reels": db.query(Reel).filter(Reel.user_id == user_id).count(),
        "is_following": db.get(UserFollow, (viewer_id, user_id)) is not None,
        "follows_me": db.get(UserFollow, (user_id, viewer_id)) is not None,
    }


def _people(db: Session, viewer: User, ids: list[str]) -> list[dict]:
    hidden = blocked_ids(db, viewer.id)
    ids = [i for i in ids if i not in hidden]
    users = {u.id: u for u in db.query(User).filter(User.id.in_(ids), User.is_banned.is_(False)).all()} if ids else {}
    ex = extras(db, ids)
    mine = {r.following_id for r in db.query(UserFollow).filter(UserFollow.follower_id == viewer.id, UserFollow.following_id.in_(ids)).all()} if ids else set()
    out = []
    for i in ids:
        u = users.get(i)
        if not u:
            continue
        out.append({"id": u.id, "username": u.username,
                    "avatar_id": u.profile.avatar_id if u.profile else "default",
                    "avatar_url": ex[u.id]["avatar_url"], "is_verified": ex[u.id]["is_verified"],
                    "is_following": u.id in mine, "is_me": u.id == viewer.id})
    return out


def followers(db: Session, viewer: User, user_id: str, limit: int = 100) -> list[dict]:
    rows = db.query(UserFollow).filter(UserFollow.following_id == user_id).order_by(UserFollow.created_at.desc()).limit(min(limit, 200)).all()
    return _people(db, viewer, [r.follower_id for r in rows])


def following(db: Session, viewer: User, user_id: str, limit: int = 100) -> list[dict]:
    rows = db.query(UserFollow).filter(UserFollow.follower_id == user_id).order_by(UserFollow.created_at.desc()).limit(min(limit, 200)).all()
    return _people(db, viewer, [r.following_id for r in rows])
