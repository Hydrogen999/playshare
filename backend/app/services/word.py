"""Word Battle game engine. The server is the only authority: it keeps the
secret word, checks every answer, counts attempts, scores rounds, runs the
timers and decides winners. Clients only display what the server tells them."""

from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy import or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models.social import Notification
from app.models.user import User
from app.models.word import WordGuess, WordMatch, WordQueue, WordRound, WordStat
from app.services import fcm, word_push
from app.services import word_rules as rules
from app.services.safety import check_interaction, is_blocked
from app.services.userextra import extras

log = logging.getLogger(__name__)
ACTIVE = ("waiting", "active")


class WordError(Exception):
    def __init__(self, status_code: int, message: str):
        super().__init__(message)
        self.status_code = status_code
        self.message = message


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _aware(dt: datetime | None) -> datetime | None:
    return dt if dt is None or dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _is_online(uid: str) -> bool:
    try:
        from app.ws.dm import dm_hub
        return dm_hub.is_online(uid)
    except Exception:
        return False


# ------------------------------------------------------------------ helpers
def _other(m: WordMatch, uid: str) -> str | None:
    return m.player2_id if uid == m.player1_id else m.player1_id


def _load(db: Session, match_id: str, uid: str, *, lock: bool = True) -> WordMatch:
    q = db.query(WordMatch).filter(WordMatch.id == match_id)
    m = (q.with_for_update() if lock else q).first()
    if not m or uid not in (m.player1_id, m.player2_id, m.invited_id):
        raise WordError(404, "Match not found.")     # same answer for "missing" and "not yours"
    return m


def _current_round(db: Session, m: WordMatch, *, lock: bool = False) -> WordRound | None:
    q = db.query(WordRound).filter(WordRound.match_id == m.id).order_by(WordRound.round_no.desc())
    return (q.with_for_update() if lock else q).first()


def _touch(m: WordMatch) -> None:
    m.version += 1
    m.last_activity_at = _now()


def active_match_of(db: Session, uid: str) -> WordMatch | None:
    return db.query(WordMatch).filter(
        WordMatch.status.in_(ACTIVE), or_(WordMatch.player1_id == uid, WordMatch.player2_id == uid)).first()


def _ensure_free(db: Session, uid: str) -> None:
    if active_match_of(db, uid):
        raise WordError(409, "You are already in a match. Finish or leave it first.")


# --------------------------------------------------------------------- view
def _player(db: Session, m: WordMatch, uid: str | None, *, mine: bool) -> dict | None:
    if not uid:
        return None
    u = db.get(User, uid)
    ex = extras(db, [uid])[uid]
    p1 = uid == m.player1_id
    return {"id": uid, "username": u.username if u else "player",
            "avatar_id": u.profile.avatar_id if u and u.profile else "default",
            "avatar_url": ex["avatar_url"], "is_verified": ex["is_verified"],
            "score": m.p1_score if p1 else m.p2_score, "streak": m.p1_streak if p1 else m.p2_streak,
            "online": _is_online(uid), "is_me": mine}


def view(db: Session, m: WordMatch, viewer: str) -> dict:
    """What ONE player is allowed to see. The secret word is included only for the
    round's creator, or for everyone once the round is over."""
    opp = _other(m, viewer) if viewer in (m.player1_id, m.player2_id) else m.player1_id   # invited players see their inviter
    r = _current_round(db, m)
    out: dict = {
        "id": m.id, "code": m.code, "mode": m.mode, "status": m.status, "version": m.version,
        "round_no": m.round_no, "rounds_total": rules.ROUNDS_PER_MATCH,
        "me": _player(db, m, viewer, mine=True) if viewer in (m.player1_id, m.player2_id) else None,
        "opponent": _player(db, m, opp, mine=False),
        "invited_me": m.invited_id == viewer and m.status == "waiting",
        "inviter": _player(db, m, m.player1_id, mine=False) if m.invited_id == viewer else None,
        "winner_id": m.winner_id, "ended_reason": m.ended_reason,
        "server_time": _now().isoformat(), "round": None,
        "rules": {"attempts": rules.MAX_ATTEMPTS, "min_len": rules.MIN_LEN, "max_len": rules.MAX_LEN,
                  "max_hint": rules.MAX_HINT, "max_response": rules.MAX_RESPONSE},
    }
    if r and m.status in ("active", "finished", "abandoned"):
        done = r.phase == "done"
        role = "creator" if viewer == r.creator_id else "guesser"
        guesses = [{"guess": g.guess, "correct": g.correct} for g in
                   db.query(WordGuess).filter(WordGuess.round_id == r.id).order_by(WordGuess.attempt_no).all()]
        shown = r.phase in ("guessing", "rescue", "done")
        out["round"] = {
            "no": r.round_no, "phase": r.phase, "role": role, "creator_id": r.creator_id,
            "scrambled": r.scrambled if shown else None, "hint": r.hint if shown else "",
            "attempts_used": r.attempts_used, "attempts_left": max(0, rules.MAX_ATTEMPTS - r.attempts_used),
            "deadline_at": _aware(r.deadline_at).isoformat() if r.deadline_at else None,
            "guesses": guesses,
            "word": r.word if (role == "creator" or done) else None,
            "result": r.result, "rescued": r.rescued, "response": r.response_text if (done or role == "creator") else "",
            "points": {"creator": r.points_creator, "guesser": r.points_guesser} if done else None,
            "length": len(r.word) if r.word else None,
        }
    rounds = db.query(WordRound).filter(WordRound.match_id == m.id, WordRound.phase == "done").order_by(WordRound.round_no).all()
    out["history"] = [{"no": x.round_no, "word": x.word, "result": x.result, "creator_id": x.creator_id,
                       "points_creator": x.points_creator, "points_guesser": x.points_guesser} for x in rounds]
    return out


def get_view(db: Session, uid: str, match_id: str) -> dict:
    return view(db, _load(db, match_id, uid, lock=False), uid)


def active_view(db: Session, uid: str) -> dict | None:
    m = db.query(WordMatch).filter(WordMatch.status.in_(ACTIVE), or_(
        WordMatch.player1_id == uid, WordMatch.player2_id == uid)).first()
    if not m:
        m = db.query(WordMatch).filter(WordMatch.status == "waiting", WordMatch.invited_id == uid).first()
    return view(db, m, uid) if m else None


# ------------------------------------------------------------------ lobby
def create_private(db: Session, me: User) -> dict:
    _ensure_free(db, me.id)
    for _ in range(10):
        code = rules.new_code()
        if not db.query(WordMatch).filter(WordMatch.code == code, WordMatch.status == "waiting").first():
            break
    m = WordMatch(mode="private", status="waiting", player1_id=me.id, code=code)
    db.add(m)
    db.commit()
    return view(db, m, me.id)


def join_code(db: Session, me: User, code: str) -> dict:
    _ensure_free(db, me.id)
    code = (code or "").strip().upper()
    m = db.query(WordMatch).filter(WordMatch.code == code, WordMatch.status == "waiting", WordMatch.mode == "private").with_for_update().first()
    if not m:
        raise WordError(404, "No open room with that code.")
    if m.player1_id == me.id:
        raise WordError(400, "That is your own room.")
    if is_blocked(db, me.id, m.player1_id):
        raise WordError(403, "You can't join this room.")
    _start(db, m, me.id)
    db.commit()
    word_push.notify(m.id)
    return view(db, m, me.id)


def invite(db: Session, me: User, target_id: str) -> dict:
    _ensure_free(db, me.id)
    target = db.get(User, target_id)
    if not target or target.is_banned:
        raise WordError(404, "User not found.")
    why = check_interaction(db, me.id, target_id, "message")
    if why:
        raise WordError(403, why)
    if active_match_of(db, target_id):
        raise WordError(409, f"{target.username} is already in a match.")
    m = WordMatch(mode="invite", status="waiting", player1_id=me.id, invited_id=target_id)
    db.add(m)
    db.flush()
    db.add(Notification(user_id=target_id, type="word_invite", payload=json.dumps(
        {"match_id": m.id, "from": me.username, "message": f"{me.username} challenged you to Word Battle!"})))
    db.commit()
    word_push.send_event(target_id, {"type": "word:invite", "match_id": m.id, "from_id": me.id, "from": me.username})
    fcm.send_to_user(target_id, {"type": "word_invite", "match_id": m.id, "from": me.username},
                     title="Word Battle", body=f"{me.username} challenged you!", kind="challenge")
    return view(db, m, me.id)


def respond_invite(db: Session, me: User, match_id: str, accept: bool) -> dict:
    m = _load(db, match_id, me.id)
    if m.invited_id != me.id or m.status != "waiting":
        raise WordError(409, "This invitation is no longer open.")
    if not accept:
        m.status, m.ended_reason = "cancelled", "declined"
        _touch(m)
        db.commit()
        word_push.notify(m.id)
        return view(db, m, me.id)
    _ensure_free(db, me.id)
    _start(db, m, me.id)
    db.commit()
    word_push.notify(m.id)
    return view(db, m, me.id)


def matchmake(db: Session, me: User) -> dict:
    """Random opponent: pair with whoever has waited longest, else wait in the queue."""
    _ensure_free(db, me.id)
    cutoff = _now() - timedelta(seconds=rules.QUEUE_SECONDS)
    db.query(WordQueue).filter(WordQueue.joined_at < cutoff).delete(synchronize_session=False)
    candidates = db.query(WordQueue).filter(WordQueue.user_id != me.id).order_by(WordQueue.joined_at).with_for_update().all()
    for c in candidates:
        if is_blocked(db, me.id, c.user_id) or active_match_of(db, c.user_id):
            continue
        db.delete(c)
        m = WordMatch(mode="random", status="waiting", player1_id=c.user_id)
        db.add(m)
        db.flush()
        _start(db, m, me.id)
        db.query(WordQueue).filter(WordQueue.user_id == me.id).delete(synchronize_session=False)
        db.commit()
        word_push.notify(m.id)
        return {"queued": False, "match": view(db, m, me.id)}
    if not db.get(WordQueue, me.id):
        db.add(WordQueue(user_id=me.id))
    db.commit()
    return {"queued": True, "match": None}


def leave_queue(db: Session, me: User) -> None:
    db.query(WordQueue).filter(WordQueue.user_id == me.id).delete(synchronize_session=False)
    db.commit()


def _start(db: Session, m: WordMatch, player2: str) -> None:
    m.player2_id, m.status, m.started_at, m.invited_id = player2, "active", _now(), None
    m.round_no = 0
    _touch(m)
    _new_round(db, m)


def _new_round(db: Session, m: WordMatch) -> WordRound:
    m.round_no += 1
    creator = rules.creator_for_round(m.round_no, m.player1_id, m.player2_id)
    guesser = m.player2_id if creator == m.player1_id else m.player1_id
    r = WordRound(match_id=m.id, round_no=m.round_no, creator_id=creator, guesser_id=guesser, phase="awaiting_word",
                  deadline_at=_now() + timedelta(seconds=rules.CREATE_SECONDS + rules.ANIMATION_GRACE))
    db.add(r)
    db.flush()
    return r


# ------------------------------------------------------------------ playing
def _idle(m: WordMatch, uid: str, timed_out: bool) -> None:
    p1 = uid == m.player1_id
    if p1:
        m.p1_idle = m.p1_idle + 1 if timed_out else 0
    else:
        m.p2_idle = m.p2_idle + 1 if timed_out else 0


def submit_word(db: Session, me: User, match_id: str, word: str, hint: str) -> dict:
    m = _load(db, match_id, me.id)
    r = _current_round(db, m, lock=True)
    if m.status != "active" or not r or r.phase != "awaiting_word" or r.creator_id != me.id:
        raise WordError(409, "It is not your turn to choose a word.")
    clean, err = rules.validate_word(word)
    if err:
        raise WordError(422, err)
    r.word, r.scrambled = clean, rules.scramble(clean)
    r.hint = " ".join(str(hint or "").split())[:rules.MAX_HINT]
    r.phase = "guessing"
    r.deadline_at = _now() + timedelta(seconds=rules.GUESS_SECONDS)
    _idle(m, me.id, False)
    _touch(m)
    db.commit()
    word_push.notify(m.id)
    return view(db, m, me.id)


def guess(db: Session, me: User, match_id: str, text: str) -> dict:
    m = _load(db, match_id, me.id)
    r = _current_round(db, m, lock=True)
    if m.status != "active" or not r or r.phase != "guessing" or r.guesser_id != me.id:
        raise WordError(409, "You can't answer right now.")
    if r.attempts_used >= rules.MAX_ATTEMPTS:
        raise WordError(409, "No attempts left.")
    g = rules.normalize(text)
    if not (rules.MIN_LEN <= len(g) <= rules.MAX_LEN):
        raise WordError(422, "Enter a word with the right number of letters.")
    if len(g) != len(r.word):
        raise WordError(422, f"The answer has {len(r.word)} letters.")
    if db.query(WordGuess).filter(WordGuess.round_id == r.id, WordGuess.guess == g).first():
        raise WordError(409, "You already tried that.")     # a repeat does not use an attempt
    ok = rules.is_correct(g, r.word)
    try:
        db.add(WordGuess(round_id=r.id, user_id=me.id, attempt_no=r.attempts_used + 1, guess=g, correct=ok))
        db.flush()
    except IntegrityError:      # double-tap / race: the unique (round, attempt) key refuses it
        db.rollback()
        raise WordError(409, "That answer was already submitted.") from None
    r.attempts_used += 1
    _idle(m, me.id, False)
    if ok:
        _finish_round(db, m, r, "solved")
    elif r.attempts_used >= rules.MAX_ATTEMPTS:
        r.phase = "rescue"                                   # the challenge returns to the creator
        r.deadline_at = _now() + timedelta(seconds=rules.RESCUE_SECONDS)
        _touch(m)
    else:
        _touch(m)
    db.commit()
    word_push.notify(m.id)
    return view(db, m, me.id)


def respond(db: Session, me: User, match_id: str, message: str) -> dict:
    m = _load(db, match_id, me.id)
    r = _current_round(db, m, lock=True)
    if m.status != "active" or not r or r.phase != "rescue" or r.creator_id != me.id:
        raise WordError(409, "Nothing to respond to right now.")
    r.response_text = " ".join(str(message or "").split())[:rules.MAX_RESPONSE]
    r.rescued = True
    _idle(m, me.id, False)
    _finish_round(db, m, r, "failed")
    db.commit()
    word_push.notify(m.id)
    return view(db, m, me.id)


def leave(db: Session, me: User, match_id: str) -> dict:
    m = _load(db, match_id, me.id)
    if m.status == "waiting":
        m.status, m.ended_reason = "cancelled", "left"
        _touch(m)
    elif m.status == "active":
        _end_match(db, m, "forfeit", winner=_other(m, me.id))
    db.commit()
    word_push.notify(m.id)
    return view(db, m, me.id)


# ------------------------------------------------------- round / match end
def _finish_round(db: Session, m: WordMatch, r: WordRound, result: str) -> None:
    p1_is_creator = r.creator_id == m.player1_id
    g_streak = m.p2_streak if p1_is_creator else m.p1_streak
    c_streak = m.p1_streak if p1_is_creator else m.p2_streak
    s = rules.score_round(result, r.attempts_used, g_streak, c_streak, r.rescued)
    r.result, r.phase, r.finished_at, r.deadline_at = result, "done", _now(), None
    r.points_creator, r.points_guesser = s["creator"], s["guesser"]
    if p1_is_creator:
        m.p1_score += s["creator"]; m.p2_score += s["guesser"]
        m.p1_streak, m.p2_streak = s["creator_streak"], s["guesser_streak"]
    else:
        m.p2_score += s["creator"]; m.p1_score += s["guesser"]
        m.p2_streak, m.p1_streak = s["creator_streak"], s["guesser_streak"]
    _touch(m)
    if m.round_no >= rules.ROUNDS_PER_MATCH:
        _end_match(db, m, "completed", winner=rules.winner_of(m.player1_id, m.player2_id, m.p1_score, m.p2_score))
    else:
        nxt = _new_round(db, m)
        nxt.deadline_at = _now() + timedelta(seconds=rules.CREATE_SECONDS + rules.ANIMATION_GRACE)


def _end_match(db: Session, m: WordMatch, reason: str, winner: str | None) -> None:
    m.status = "abandoned" if reason in ("idle", "timeouts") else "finished"
    m.ended_reason, m.winner_id, m.finished_at = reason, winner, _now()
    _touch(m)
    if m.player2_id:
        _record_stats(db, m)


def _record_stats(db: Session, m: WordMatch) -> None:
    for uid, score, other_score in ((m.player1_id, m.p1_score, m.p2_score), (m.player2_id, m.p2_score, m.p1_score)):
        st = db.get(WordStat, uid) or WordStat(user_id=uid)
        db.add(st)
        won_rounds = db.query(WordRound).filter(
            WordRound.match_id == m.id, WordRound.phase == "done",
            or_((WordRound.guesser_id == uid) & (WordRound.result == "solved"),
                (WordRound.creator_id == uid) & (WordRound.result == "failed"))).count()
        st.matches = (st.matches or 0) + 1
        st.rounds_won = (st.rounds_won or 0) + won_rounds
        st.total_points = (st.total_points or 0) + score
        st.best_streak = max(st.best_streak or 0, m.p1_streak if uid == m.player1_id else m.p2_streak)
        if m.winner_id is None:
            st.draws = (st.draws or 0) + 1
        elif m.winner_id == uid:
            st.wins = (st.wins or 0) + 1
        else:
            st.losses = (st.losses or 0) + 1


# -------------------------------------------------------------- timers
def tick(db: Session) -> list[str]:
    """Runs every few seconds: expires timers, abandoned games, stale invites and
    queue entries. Returns the ids of matches that changed (to push)."""
    changed: list[str] = []
    now = _now()
    db.query(WordQueue).filter(WordQueue.joined_at < now - timedelta(seconds=rules.QUEUE_SECONDS)).delete(synchronize_session=False)

    # stale lobbies
    for m in db.query(WordMatch).filter(WordMatch.status == "waiting").with_for_update().all():
        limit = rules.INVITE_SECONDS if m.mode == "invite" else rules.ROOM_SECONDS
        if _aware(m.created_at) < now - timedelta(seconds=limit):
            m.status, m.ended_reason = "cancelled", "expired"
            _touch(m)
            changed.append(m.id)

    # round timers
    due = db.query(WordRound).filter(WordRound.phase != "done", WordRound.deadline_at.is_not(None), WordRound.deadline_at < now).with_for_update().all()
    for r in due:
        m = db.query(WordMatch).filter(WordMatch.id == r.match_id).with_for_update().first()
        if not m or m.status != "active":
            continue
        if r.phase == "awaiting_word":                   # creator never chose a word
            _idle(m, r.creator_id, True)
            _finish_round(db, m, r, "skipped")
        elif r.phase == "guessing":                      # time ran out: counts as failing
            _idle(m, r.guesser_id, True)
            _finish_round(db, m, r, "failed")
        elif r.phase == "rescue":                        # creator did not respond in time: no response bonus
            _idle(m, r.creator_id, True)
            _finish_round(db, m, r, "failed")
        for uid, idle in ((m.player1_id, m.p1_idle), (m.player2_id, m.p2_idle)):
            if m.status == "active" and idle >= rules.MAX_IDLE_TIMEOUTS:
                _end_match(db, m, "timeouts", winner=_other(m, uid))
        changed.append(m.id)

    # nobody has done anything for a long time
    stale = db.query(WordMatch).filter(WordMatch.status == "active",
                                       WordMatch.last_activity_at < now - timedelta(seconds=rules.IDLE_ABANDON_SECONDS)).with_for_update().all()
    for m in stale:
        on1, on2 = _is_online(m.player1_id), _is_online(m.player2_id)
        _end_match(db, m, "idle", winner=m.player1_id if on1 and not on2 else m.player2_id if on2 and not on1 else None)
        changed.append(m.id)

    db.commit()
    return list(dict.fromkeys(changed))


# ------------------------------------------------------- history & stats
def history(db: Session, me: User, limit: int = 30) -> list[dict]:
    rows = db.query(WordMatch).filter(WordMatch.status.in_(("finished", "abandoned")),
                                      or_(WordMatch.player1_id == me.id, WordMatch.player2_id == me.id)
                                      ).order_by(WordMatch.finished_at.desc()).limit(min(limit, 100)).all()
    out = []
    for m in rows:
        opp = _other(m, me.id)
        u = db.get(User, opp) if opp else None
        mine, theirs = (m.p1_score, m.p2_score) if me.id == m.player1_id else (m.p2_score, m.p1_score)
        out.append({"id": m.id, "opponent": u.username if u else "player", "my_score": mine, "their_score": theirs,
                    "result": "draw" if m.winner_id is None else "win" if m.winner_id == me.id else "loss",
                    "reason": m.ended_reason, "rounds": m.round_no,
                    "finished_at": _aware(m.finished_at).isoformat() if m.finished_at else None})
    return out


def stats(db: Session, uid: str) -> dict:
    st = db.get(WordStat, uid)
    if not st:
        return {"matches": 0, "wins": 0, "losses": 0, "draws": 0, "rounds_won": 0, "best_streak": 0, "total_points": 0, "win_rate": 0}
    return {"matches": st.matches, "wins": st.wins, "losses": st.losses, "draws": st.draws, "rounds_won": st.rounds_won,
            "best_streak": st.best_streak, "total_points": st.total_points,
            "win_rate": round(100 * st.wins / st.matches) if st.matches else 0}


def leaderboard(db: Session, limit: int = 50) -> list[dict]:
    rows = db.query(WordStat).order_by(WordStat.total_points.desc()).limit(min(limit, 100)).all()
    users = {u.id: u for u in db.query(User).filter(User.id.in_([r.user_id for r in rows])).all()} if rows else {}
    ex = extras(db, [r.user_id for r in rows])
    out = []
    for r in rows:
        u = users.get(r.user_id)
        if not u or u.is_banned:
            continue
        out.append({"rank": len(out) + 1, "id": u.id, "username": u.username,
                    "avatar_id": u.profile.avatar_id if u.profile else "default",
                    "avatar_url": ex[u.id]["avatar_url"], "is_verified": ex[u.id]["is_verified"],
                    "points": r.total_points, "wins": r.wins, "matches": r.matches})
    return out
