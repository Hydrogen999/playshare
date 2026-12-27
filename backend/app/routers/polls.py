import asyncio

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.database import get_db
from app.deps import get_current_user
from app.models.poll import GroupPoll, GroupPollVote
from app.models.social import ChatGroupMember, DirectMessage
from app.models.user import User
from app.services.ratelimit import hit
from app.ws.dm import _save_group_message, dm_hub

router = APIRouter(prefix="/api/v1/polls", tags=["polls"])


class PollIn(BaseModel):
    group_id: str
    question: str
    options: list[str]


class VoteIn(BaseModel):
    choice: int


def _member(db, group_id, user_id):
    if not db.query(ChatGroupMember).filter_by(group_id=group_id, user_id=user_id).first():
        raise HTTPException(403, "You are not a member of this group")


def _get(db, message_id, user_id):
    poll = db.get(GroupPoll, message_id)
    msg = db.get(DirectMessage, message_id)
    if not poll or not msg or msg.deleted_at is not None:
        raise HTTPException(404, "Poll not found")
    _member(db, poll.group_id, user_id)
    return poll


def _result(db, poll, user_id):
    counts = [0] * len(poll.options)
    mine = None
    for v in db.query(GroupPollVote).filter_by(message_id=poll.message_id):
        counts[v.choice] += 1
        if v.user_id == user_id:
            mine = v.choice
    return {"question": poll.question, "options": poll.options, "counts": counts, "my_vote": mine}


@router.post("")
async def create_poll(data: PollIn, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _member(db, data.group_id, me.id)
    question = data.question.strip()
    options = [o.strip() for o in data.options if o.strip()]
    if not 1 <= len(question) <= 200 or not 2 <= len(options) <= 6 or any(len(o) > 80 for o in options):
        raise HTTPException(400, "Add a question and 2 to 6 short options.")
    if not hit(f"poll:{me.id}", 20, 3600):
        raise HTTPException(429, "Too many polls. Try again later.")
    payload, members = await asyncio.to_thread(
        _save_group_message, me.id, data.group_id, f"\U0001F4CA Poll: {question}", None)
    if payload is None:
        raise HTTPException(403, "Only the admin can post here.")
    db.add(GroupPoll(message_id=payload["id"], group_id=data.group_id, question=question, options=options))
    db.commit()
    for uid in members:
        await dm_hub.send_to_user(str(uid), payload)
    return {"message_id": payload["id"]}


@router.get("/{message_id}")
def get_poll(message_id: str, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return _result(db, _get(db, message_id, me.id), me.id)


@router.post("/{message_id}/vote")
def vote(message_id: str, data: VoteIn, me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    poll = _get(db, message_id, me.id)
    if not 0 <= data.choice < len(poll.options):
        raise HTTPException(400, "Pick one of the options.")
    db.merge(GroupPollVote(message_id=message_id, user_id=me.id, choice=data.choice))
    db.commit()
    return _result(db, poll, me.id)
