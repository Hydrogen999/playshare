"""Word Battle tables (new tables only; created automatically)."""

import uuid
from datetime import datetime, timezone

from sqlalchemy import Boolean, DateTime, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


def _uuid() -> str:
    return str(uuid.uuid4())


def _now() -> datetime:
    return datetime.now(timezone.utc)


class WordMatch(Base):
    __tablename__ = "word_matches"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    code: Mapped[str | None] = mapped_column(String(8), nullable=True, index=True)
    mode: Mapped[str] = mapped_column(String(10), nullable=False)          # private | invite | random
    status: Mapped[str] = mapped_column(String(10), default="waiting", index=True, nullable=False)  # waiting | active | finished | abandoned | cancelled
    player1_id: Mapped[str] = mapped_column(String(36), index=True, nullable=False)
    player2_id: Mapped[str | None] = mapped_column(String(36), index=True, nullable=True)
    invited_id: Mapped[str | None] = mapped_column(String(36), index=True, nullable=True)
    round_no: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    p1_score: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    p2_score: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    p1_streak: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    p2_streak: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    p1_idle: Mapped[int] = mapped_column(Integer, default=0, nullable=False)   # consecutive timeouts
    p2_idle: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    version: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    winner_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    ended_reason: Mapped[str | None] = mapped_column(String(20), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, index=True, nullable=False)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_activity_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, nullable=False)


class WordRound(Base):
    __tablename__ = "word_rounds"
    __table_args__ = (UniqueConstraint("match_id", "round_no", name="uq_word_round"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    match_id: Mapped[str] = mapped_column(String(36), index=True, nullable=False)
    round_no: Mapped[int] = mapped_column(Integer, nullable=False)
    creator_id: Mapped[str] = mapped_column(String(36), nullable=False)
    guesser_id: Mapped[str] = mapped_column(String(36), nullable=False)
    phase: Mapped[str] = mapped_column(String(14), default="awaiting_word", nullable=False)   # awaiting_word | guessing | rescue | done
    word: Mapped[str | None] = mapped_column(String(16), nullable=True)           # SECRET until the round is done
    scrambled: Mapped[str | None] = mapped_column(String(16), nullable=True)
    hint: Mapped[str] = mapped_column(String(100), default="", nullable=False)
    attempts_used: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    deadline_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, index=True)
    result: Mapped[str | None] = mapped_column(String(10), nullable=True)        # solved | failed | skipped
    rescued: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    response_text: Mapped[str] = mapped_column(String(140), default="", nullable=False)
    points_creator: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    points_guesser: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, nullable=False)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class WordGuess(Base):
    __tablename__ = "word_guesses"
    __table_args__ = (UniqueConstraint("round_id", "attempt_no", name="uq_word_attempt"),)   # no 3rd attempt, no double submit

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    round_id: Mapped[str] = mapped_column(String(36), index=True, nullable=False)
    user_id: Mapped[str] = mapped_column(String(36), nullable=False)
    attempt_no: Mapped[int] = mapped_column(Integer, nullable=False)
    guess: Mapped[str] = mapped_column(String(16), nullable=False)
    correct: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, nullable=False)


class WordQueue(Base):
    """Random matchmaking: people waiting for an opponent."""
    __tablename__ = "word_queue"

    user_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    joined_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, index=True, nullable=False)


class WordStat(Base):
    __tablename__ = "word_stats"

    user_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    matches: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    wins: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    losses: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    draws: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    rounds_won: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    best_streak: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    total_points: Mapped[int] = mapped_column(Integer, default=0, nullable=False, index=True)
