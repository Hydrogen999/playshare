"""Pure rules for Word Battle (no database, no web framework).

Round flow
  1. The round's CREATOR enters a word (+ optional hint). The server scrambles it.
  2. The GUESSER gets exactly TWO attempts.
  3. Solved  -> guesser scores.  Failed twice (or time ran out) -> the round goes
     back to the creator ("rescue"): the creator responds, the answer is
     revealed, and the creator scores a stumper bonus plus a response bonus.
  Roles swap every round. All scoring happens on the server.
"""

from __future__ import annotations

import gzip
import os
import random
import re
from functools import lru_cache

# ---- match settings (change here; no other code needs to know the numbers) ----
ROUNDS_PER_MATCH = 6
MAX_ATTEMPTS = 2
CREATE_SECONDS = 60
GUESS_SECONDS = 60
RESCUE_SECONDS = 20
ANIMATION_GRACE = 6            # extra seconds so result animations can finish
IDLE_ABANDON_SECONDS = 300     # nobody acted for this long -> match abandoned
MAX_IDLE_TIMEOUTS = 2          # a player who times out this many rounds in a row forfeits
INVITE_SECONDS = 120
ROOM_SECONDS = 900
QUEUE_SECONDS = 90

MIN_LEN, MAX_LEN = 3, 12
MAX_HINT = 80
MAX_RESPONSE = 120

# ---- scoring (configurable) ----
SOLVE_POINTS = 10              # correct answer
FIRST_TRY_BONUS = 2            # solved with the first attempt
STUMP_POINTS = 5               # creator: opponent failed
RESPONSE_BONUS = 3             # creator: answered the rescue in time
STREAK_BONUS = 2               # per previous consecutive round win
STREAK_CAP = 10

# A small block list so nobody uses the game to send slurs. Extend as needed.
BLOCKED = {"nigger", "nigga", "faggot", "retard", "whore", "slut", "cunt", "rapist", "nazi"}


@lru_cache(maxsize=1)
def wordlist() -> frozenset[str] | None:
    """The English word list (app/data/words.txt.gz or $WORDLIST_PATH). None if missing."""
    path = os.environ.get("WORDLIST_PATH") or os.path.join(os.path.dirname(__file__), "..", "data", "words.txt.gz")
    try:
        opener = gzip.open if path.endswith(".gz") else open
        with opener(path, "rt", encoding="utf-8") as f:
            return frozenset(w.strip().lower() for w in f if w.strip())
    except OSError:
        return None


def normalize(text) -> str:
    return re.sub(r"[^a-z]", "", str(text or "").lower())


def validate_word(raw, words: frozenset[str] | None = None) -> tuple[str | None, str | None]:
    """Returns (clean_word, error). The word must be a real English word."""
    text = str(raw or "").strip()
    if text and not re.fullmatch(r"[A-Za-z]+", text):
        return None, "Use letters only, no spaces or symbols."
    w = normalize(text)
    if not (MIN_LEN <= len(w) <= MAX_LEN):
        return None, f"The word must have {MIN_LEN} to {MAX_LEN} letters."
    if len(set(w)) < 2:
        return None, "Use a word with at least two different letters."
    if w in BLOCKED:
        return None, "Please choose a different word."
    words = words if words is not None else wordlist()
    if words is not None and w not in words:
        return None, "That is not in our English dictionary."
    if words is None and not re.search(r"[aeiouy]", w):
        return None, "That does not look like an English word."
    return w, None


def scramble(word: str, rng: random.Random | None = None) -> str:
    """Shuffle letters so the result is never equal to the word."""
    rng = rng or random.SystemRandom()
    letters = list(word)
    for _ in range(40):
        rng.shuffle(letters)
        if "".join(letters) != word:
            return "".join(letters)
    # extremely unlikely (e.g. 'aab' with unlucky shuffles): rotate deterministically
    for i in range(1, len(word)):
        r = word[i:] + word[:i]
        if r != word:
            return r
    return word


def is_correct(guess, word: str, words: frozenset[str] | None = None) -> bool:
    """Exact word, or another real English word made from the same letters (an anagram)."""
    g = normalize(guess)
    if not g:
        return False
    if g == word:
        return True
    words = words if words is not None else wordlist()
    return words is not None and g in words and sorted(g) == sorted(word)


def streak_bonus(previous_streak: int) -> int:
    return min(max(previous_streak, 0) * STREAK_BONUS, STREAK_CAP)


def score_round(result: str, attempts_used: int, guesser_streak: int, creator_streak: int, rescued: bool) -> dict:
    """Points and new streaks for a finished round.
    result: solved | failed | skipped."""
    if result == "solved":
        pts = SOLVE_POINTS + (FIRST_TRY_BONUS if attempts_used == 1 else 0) + streak_bonus(guesser_streak)
        return {"guesser": pts, "creator": 0, "guesser_streak": guesser_streak + 1, "creator_streak": 0}
    if result == "failed":
        pts = STUMP_POINTS + (RESPONSE_BONUS if rescued else 0) + streak_bonus(creator_streak)
        return {"guesser": 0, "creator": pts, "guesser_streak": 0, "creator_streak": creator_streak + 1}
    return {"guesser": 0, "creator": 0, "guesser_streak": guesser_streak, "creator_streak": 0}


def creator_for_round(round_no: int, p1: str, p2: str) -> str:
    """Round 1 is created by player 1, round 2 by player 2, and so on."""
    return p1 if round_no % 2 == 1 else p2


def winner_of(p1: str, p2: str, s1: int, s2: int) -> str | None:
    return p1 if s1 > s2 else p2 if s2 > s1 else None


def new_code(rng: random.Random | None = None) -> str:
    rng = rng or random.SystemRandom()
    return "".join(rng.choice("ABCDEFGHJKMNPQRSTUVWXYZ23456789") for _ in range(6))
