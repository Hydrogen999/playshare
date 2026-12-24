"""Sounds: upload or record audio and use it under a Reel, like Snapchat Sounds.

* No approval step. A new sound is PRIVATE (only its owner can use it). The owner
  may share it with everyone, which needs a "this is mine / I have permission" tick.
* Safety without approval: people can report a shared sound; after
  FLAG_AFTER_REPORTS different reporters it is hidden from everyone until an admin
  reviews it, and an admin can remove any sound.
* The audio is mixed into the video on the phone. A removed sound stops being
  offered; Reels already published keep their audio (it is part of the video).
* Files go through save_media, so they live on Cloudinary when it is configured.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlalchemy import desc, distinct, func, or_
from sqlalchemy.orm import Session

from app.models.reel_meta import MusicTrack
from app.models.reels import Reel
from app.models.safety import MediaFile, UserReport
from app.models.sounds import ReelSound, Sound, SoundSave
from app.models.user import User
from app.services import sound_rules as rules
from app.services.media import BadMedia, save_media
from app.services.reels import ReelError
from app.services.video_probe import BadVideo, probe_audio_bytes


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _row(s: Sound, owner_name: str, viewer_id: str, saved: set[str], uses: dict[str, int] | None = None) -> dict:
    ref = rules.make_ref("sound", s.id)
    return {"ref": ref, "kind": "sound", "id": s.id, "title": s.title, "artist": owner_name or "",
            "duration_ms": s.duration_ms, "media_url": s.media_url, "mine": s.owner_id == viewer_id,
            "saved": ref in saved, "visibility": s.visibility, "status": s.status, "uses": (uses or {}).get(ref, 0)}


def _track_row(t: MusicTrack, saved: set[str], uses: dict[str, int] | None = None) -> dict:
    ref = rules.make_ref("track", t.id)
    return {"ref": ref, "kind": "track", "id": t.id, "title": t.title, "artist": t.artist, "duration_ms": t.duration_ms,
            "media_url": t.media_url, "mine": False, "saved": ref in saved, "visibility": "public", "status": "ok",
            "uses": (uses or {}).get(ref, 0)}


def _saved_refs(db: Session, user_id: str) -> set[str]:
    return {r for (r,) in db.query(SoundSave.ref).filter(SoundSave.user_id == user_id).all()}


def _names(db: Session, ids: set[str]) -> dict[str, str]:
    return {u.id: u.username for u in db.query(User).filter(User.id.in_(ids)).all()} if ids else {}


def _like(q: str) -> str:
    return "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


# ------------------------------------------------------------------ create / delete
def create(db: Session, user: User, title: str, data: bytes, filename: str, *, share: bool, rights: bool,
           source: str = "upload") -> dict:
    try:
        title = rules.clean_title(title)
        visibility = rules.visibility_for(share, rights)
    except ValueError as e:
        raise ReelError(422, str(e)) from None
    if db.query(Sound).filter(Sound.owner_id == user.id, Sound.status != "removed").count() >= rules.MAX_SOUNDS_PER_USER:
        raise ReelError(429, f"You can keep up to {rules.MAX_SOUNDS_PER_USER} sounds. Delete one first.")
    if db.query(Sound).filter(Sound.owner_id == user.id, Sound.created_at >= _now() - timedelta(days=1)).count() >= rules.MAX_SOUNDS_PER_DAY:
        raise ReelError(429, "You have added a lot of sounds today. Try again tomorrow.")
    try:
        seconds = probe_audio_bytes(data)            # None when ffprobe is not installed
    except BadVideo as e:
        raise ReelError(400, str(e)) from None
    try:
        url = save_media(db, user.id, data, filename or "sound", only=("audio",))
    except BadMedia as e:
        raise ReelError(400, str(e)) from None
    s = Sound(owner_id=user.id, title=title, media_url=url, duration_ms=int(seconds * 1000) if seconds else None,
              source="recorded" if source == "recorded" else "upload", visibility=visibility)
    db.add(s)
    db.commit()
    return _row(s, user.username, user.id, set())


def _remove_files(db: Session, s: Sound) -> None:
    if s.media_url.startswith("/media/"):
        mid = s.media_url[7:].split(".")[0]
        from app.services import cloud_media
        cloud_media.forget_ids(db, [mid])
        db.query(MediaFile).filter(MediaFile.id == mid).delete(synchronize_session=False)


def delete(db: Session, actor: User, sound_id: str) -> dict:
    s = db.get(Sound, sound_id)
    if not s or s.status == "removed" or (s.owner_id != actor.id and actor.role != "admin"):
        raise ReelError(404, "Sound not found.")
    s.status = "removed"
    _remove_files(db, s)
    db.query(SoundSave).filter(SoundSave.ref == rules.make_ref("sound", s.id)).delete(synchronize_session=False)
    db.commit()
    return {"ok": True}


# ------------------------------------------------------------------ resolve / use
def resolve(db: Session, user: User, ref: str) -> dict:
    """The sound behind `ref` if this person may use it, else a 422 the app can show."""
    parsed = rules.parse_ref(ref)
    if not parsed:
        raise ReelError(422, "That sound is not available.")
    kind, ident = parsed
    if kind == "track":
        t = db.get(MusicTrack, ident)
        if not t or not t.active:
            raise ReelError(422, "That sound is not available.")
        return _track_row(t, set())
    s = db.get(Sound, ident)
    if not s or not rules.can_use(owner_id=s.owner_id, viewer_id=user.id, visibility=s.visibility, status=s.status,
                                  is_admin=user.role == "admin"):
        raise ReelError(422, "That sound is not available.")
    return _row(s, (db.get(User, s.owner_id).username if db.get(User, s.owner_id) else ""), user.id, set())


def attach_to_reel(db: Session, reel_id: str, user_id: str, ref: str) -> None:
    db.add(ReelSound(reel_id=reel_id, ref=ref, user_id=user_id))


def for_reels(db: Session, reel_ids: list[str]) -> dict[str, dict]:
    """{reel_id: {ref, title, artist}} for the Reels that use a sound (3 queries)."""
    if not reel_ids:
        return {}
    links = db.query(ReelSound).filter(ReelSound.reel_id.in_(reel_ids)).all()
    if not links:
        return {}
    sids = {rules.parse_ref(l.ref)[1] for l in links if rules.parse_ref(l.ref) and l.ref.startswith("sound:")}
    tids = {rules.parse_ref(l.ref)[1] for l in links if rules.parse_ref(l.ref) and l.ref.startswith("track:")}
    sounds = {s.id: s for s in db.query(Sound).filter(Sound.id.in_(sids)).all()} if sids else {}
    tracks = {t.id: t for t in db.query(MusicTrack).filter(MusicTrack.id.in_(tids)).all()} if tids else {}
    names = _names(db, {s.owner_id for s in sounds.values()})
    out = {}
    for l in links:
        kind, ident = rules.parse_ref(l.ref) or (None, None)
        if kind == "sound" and ident in sounds:
            s = sounds[ident]
            if s.status == "removed":
                out[l.reel_id] = {"ref": l.ref, "title": "Original sound", "artist": ""}
            else:
                out[l.reel_id] = {"ref": l.ref, "title": s.title, "artist": names.get(s.owner_id, "")}
        elif kind == "track" and ident in tracks:
            out[l.reel_id] = {"ref": l.ref, "title": tracks[ident].title, "artist": tracks[ident].artist}
    return out


# ------------------------------------------------------------------ picker lists
def _uses(db: Session, refs: list[str]) -> dict[str, int]:
    if not refs:
        return {}
    return {r: n for r, n in db.query(ReelSound.ref, func.count(distinct(ReelSound.reel_id)))
            .filter(ReelSound.ref.in_(refs)).group_by(ReelSound.ref).all()}


def list_sounds(db: Session, user: User, tab: str, q: str = "", limit: int = 40) -> list[dict]:
    limit = max(1, min(limit, 60))
    q = str(q or "").strip()[:60]
    saved = _saved_refs(db, user.id)
    rows: list[dict] = []

    def sounds_from(query):
        got = query.limit(limit).all()
        names = _names(db, {s.owner_id for s in got})
        uses = _uses(db, [rules.make_ref("sound", s.id) for s in got])
        return [_row(s, names.get(s.owner_id, ""), user.id, saved, uses) for s in got]

    visible = or_(Sound.owner_id == user.id, Sound.visibility == "public")
    if tab == "featured":
        tq = db.query(MusicTrack).filter(MusicTrack.active.is_(True))
        if q:
            tq = tq.filter(or_(MusicTrack.title.ilike(_like(q), escape="\\"), MusicTrack.artist.ilike(_like(q), escape="\\")))
        rows = [_track_row(t, saved) for t in tq.order_by(MusicTrack.title).limit(limit).all()]
        if not q:       # sounds an admin pinned in Admin > Featured go first
            from app.models.ops import FeaturedSound
            pins = [r for (r,) in db.query(FeaturedSound.ref).order_by(FeaturedSound.position, FeaturedSound.created_at).all()]
            if pins:
                pinned = _by_refs(db, user, pins, saved, public_only=True)
                have = {r["ref"] for r in pinned}
                rows = pinned + [r for r in rows if r["ref"] not in have]
    elif tab == "mine":
        sq = db.query(Sound).filter(Sound.owner_id == user.id, Sound.status != "removed")
        if q:
            sq = sq.filter(Sound.title.ilike(_like(q), escape="\\"))
        rows = sounds_from(sq.order_by(Sound.created_at.desc()))
    elif tab == "saved":
        refs = [r for (r,) in db.query(SoundSave.ref).filter(SoundSave.user_id == user.id).order_by(SoundSave.created_at.desc()).limit(200).all()]
        rows = _by_refs(db, user, refs, saved)
        if q:
            rows = [r for r in rows if q.casefold() in (r["title"] + " " + r["artist"]).casefold()]
    elif tab == "recents":
        refs = []
        for (r,) in db.query(ReelSound.ref).filter(ReelSound.user_id == user.id).order_by(ReelSound.created_at.desc()).limit(100).all():
            if r not in refs:
                refs.append(r)
        rows = _by_refs(db, user, refs[:limit], saved)
        if q:
            rows = [r for r in rows if q.casefold() in (r["title"] + " " + r["artist"]).casefold()]
    elif tab == "trending":
        since = _now() - timedelta(days=7)
        top = (db.query(ReelSound.ref, func.count(distinct(ReelSound.user_id)).label("creators"),
                        func.count(distinct(ReelSound.reel_id)).label("reels"))
               .filter(ReelSound.created_at >= since)
               .group_by(ReelSound.ref).order_by(desc("creators"), desc("reels")).limit(60).all())
        rows = _by_refs(db, user, [r for r, _c, _n in top], saved, public_only=True)
        if q:
            rows = [r for r in rows if q.casefold() in (r["title"] + " " + r["artist"]).casefold()]
    elif tab == "community":       # every shared sound, newest first, so new ones can be found
        sq = db.query(Sound).filter(Sound.visibility == "public", Sound.status == "ok")
        if q:
            sq = sq.filter(Sound.title.ilike(_like(q), escape="\\"))
        rows = sounds_from(sq.order_by(Sound.created_at.desc()))
    else:
        raise ReelError(422, "Unknown tab.")
    return rows[:limit]


def _by_refs(db: Session, user: User, refs: list[str], saved: set[str], public_only: bool = False) -> list[dict]:
    """Rows for `refs`, in that order, leaving out anything this person may not use."""
    sids = [rules.parse_ref(r)[1] for r in refs if r.startswith("sound:") and rules.parse_ref(r)]
    tids = [rules.parse_ref(r)[1] for r in refs if r.startswith("track:") and rules.parse_ref(r)]
    sounds = {s.id: s for s in db.query(Sound).filter(Sound.id.in_(sids)).all()} if sids else {}
    tracks = {t.id: t for t in db.query(MusicTrack).filter(MusicTrack.id.in_(tids), MusicTrack.active.is_(True)).all()} if tids else {}
    names = _names(db, {s.owner_id for s in sounds.values()})
    uses = _uses(db, refs)
    out = []
    for r in refs:
        p = rules.parse_ref(r)
        if not p:
            continue
        kind, ident = p
        if kind == "track" and ident in tracks:
            out.append(_track_row(tracks[ident], saved, uses))
        elif kind == "sound" and ident in sounds:
            s = sounds[ident]
            ok = rules.can_use(owner_id=s.owner_id, viewer_id=user.id, visibility=s.visibility, status=s.status,
                               is_admin=False)
            if ok and (not public_only or s.visibility == "public"):
                out.append(_row(s, names.get(s.owner_id, ""), user.id, saved, uses))
    return out


# ------------------------------------------------------------------ save / report
def save(db: Session, user: User, ref: str) -> dict:
    resolve(db, user, ref)                                   # must be usable by this person
    if db.get(SoundSave, (user.id, ref)) is None:
        if db.query(SoundSave).filter(SoundSave.user_id == user.id).count() >= 200:
            raise ReelError(429, "You have saved a lot of sounds. Remove one first.")
        db.add(SoundSave(user_id=user.id, ref=ref))
        db.commit()
    return {"ok": True}


def unsave(db: Session, user: User, ref: str) -> dict:
    db.query(SoundSave).filter(SoundSave.user_id == user.id, SoundSave.ref == ref).delete(synchronize_session=False)
    db.commit()
    return {"ok": True}


def report(db: Session, reporter: User, sound_id: str, reason: str, details: str = "") -> dict:
    s = db.get(Sound, sound_id)
    if not s or s.status == "removed" or not (s.visibility == "public" or s.owner_id == reporter.id):
        raise ReelError(404, "Sound not found.")
    if s.owner_id == reporter.id:
        raise ReelError(400, "You cannot report your own sound.")
    reason = reason if reason in rules.REPORT_REASONS else "other"
    dup = db.query(UserReport).filter(UserReport.reporter_id == reporter.id, UserReport.target_type == "sound",
                                      UserReport.target_id == s.id).first()
    if dup is None:
        db.add(UserReport(reporter_id=reporter.id, target_type="sound", target_id=s.id, reported_user_id=s.owner_id,
                          reason=reason, details=str(details or "")[:500]))
        db.flush()
        n = db.query(UserReport).filter(UserReport.target_type == "sound", UserReport.target_id == s.id).count()
        if n >= rules.FLAG_AFTER_REPORTS and s.status == "ok":
            s.status = "flagged"            # hidden from everyone until an admin reviews it
    db.commit()
    return {"ok": True}


def review(db: Session, admin: User, sound_id: str, action: str) -> dict:
    """Admin decision on a flagged sound: 'restore' or 'remove'."""
    if admin.role != "admin":
        raise ReelError(403, "Only admins can do this.")
    s = db.get(Sound, sound_id)
    if not s:
        raise ReelError(404, "Sound not found.")
    if action == "restore":
        s.status = "ok"
        db.commit()
        return {"ok": True}
    if action == "remove":
        return delete(db, admin, sound_id)
    raise ReelError(422, "Action must be restore or remove.")


def reels_using(db: Session, viewer: User, ref: str, limit: int = 40) -> list[dict]:
    from app.services import reel_meta
    if not rules.parse_ref(ref):
        raise ReelError(422, "That sound is not available.")
    q = db.query(Reel).filter(Reel.id.in_(db.query(ReelSound.reel_id).filter(ReelSound.ref == ref)))
    return reel_meta._rank(db, viewer, q, limit)


def purge_user(db: Session, user_id: str) -> None:
    """Account deletion: remove the person's sounds, saves and sound links."""
    for s in db.query(Sound).filter(Sound.owner_id == user_id).all():
        _remove_files(db, s)
        db.query(SoundSave).filter(SoundSave.ref == rules.make_ref("sound", s.id)).delete(synchronize_session=False)
        db.delete(s)
    db.query(SoundSave).filter(SoundSave.user_id == user_id).delete(synchronize_session=False)
    db.query(ReelSound).filter(ReelSound.user_id == user_id).delete(synchronize_session=False)
