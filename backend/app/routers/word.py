from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.database import get_db
from app.deps import get_current_user
from app.models.user import User
from app.services import word as svc
from app.services.ratelimit import guard

router = APIRouter(prefix="/api/v1/word", tags=["word-battle"])


def _run(fn, *a, **kw):
    try:
        return fn(*a, **kw)
    except svc.WordError as e:
        raise HTTPException(e.status_code, e.message)


@router.get("/active")
def active(me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Resume after a lost connection or an app restart."""
    return {"match": svc.active_view(db, me.id)}


@router.get("/matches/{match_id}")
def get_match(match_id: str, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return _run(svc.get_view, db, me.id, match_id)


@router.post("/rooms")
def create_room(request: Request, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    guard(request, "wordroom", 30, 3600, me.id)
    return _run(svc.create_private, db, me)


class CodeIn(BaseModel):
    code: str


@router.post("/join")
def join(data: CodeIn, request: Request, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    guard(request, "wordjoin", 40, 600, me.id)       # stops guessing room codes
    return _run(svc.join_code, db, me, data.code)


@router.post("/invite/{user_id}")
def invite(user_id: str, request: Request, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    guard(request, "wordinvite", 40, 3600, me.id)
    return _run(svc.invite, db, me, user_id)


@router.post("/matches/{match_id}/accept")
def accept(match_id: str, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return _run(svc.respond_invite, db, me, match_id, True)


@router.post("/matches/{match_id}/decline")
def decline(match_id: str, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return _run(svc.respond_invite, db, me, match_id, False)


@router.post("/matchmake")
def matchmake(request: Request, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    guard(request, "wordqueue", 60, 3600, me.id)
    return _run(svc.matchmake, db, me)


@router.delete("/matchmake")
def cancel_matchmake(me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    svc.leave_queue(db, me)
    return {"ok": True}


class WordIn(BaseModel):
    word: str
    hint: str = ""


@router.post("/matches/{match_id}/word")
def submit_word(match_id: str, data: WordIn, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return _run(svc.submit_word, db, me, match_id, data.word, data.hint)


class GuessIn(BaseModel):
    guess: str


@router.post("/matches/{match_id}/guess")
def guess(match_id: str, data: GuessIn, request: Request, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    guard(request, "wordguess", 120, 600, me.id)
    return _run(svc.guess, db, me, match_id, data.guess)


class RespondIn(BaseModel):
    message: str = ""


@router.post("/matches/{match_id}/respond")
def respond(match_id: str, data: RespondIn, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return _run(svc.respond, db, me, match_id, data.message)


@router.post("/matches/{match_id}/leave")
def leave(match_id: str, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return _run(svc.leave, db, me, match_id)


@router.get("/history")
def history(me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return svc.history(db, me)


@router.get("/stats")
def stats(me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return svc.stats(db, me.id)


@router.get("/leaderboard")
def leaderboard(me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return svc.leaderboard(db)
