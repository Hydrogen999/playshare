"""Free, built-in reply helper for chat (no outside AI, nothing leaves your server).

It is NOT a thinking AI. It recognises what the other person just said (greeting,
plan, sad news, thanks, a question...) with simple word patterns, then picks:
  1-2 fitting replies  +  1 question that keeps the conversation going.
It avoids repeating anything already said in the chat, and answers in Nigerian
Pidgin when the chat is in Pidgin.

All the words live in app/data/chat_ideas.json. To make it smarter, just add more
replies / questions / patterns to that file. No code changes needed.
"""

from __future__ import annotations

import json
import random
import re
from pathlib import Path

DATA_PATH = Path(__file__).resolve().parent.parent / "data" / "chat_ideas.json"
N_SUGGESTIONS = 3
_STRONG_PIDGIN = re.compile(r"\b(wetin|abeg|dey|wahala|oga|una|jare|sabi|gist|nko|comot|kampe)\b", re.I)

_cache: dict | None = None


def load(path: Path | None = None, *, fresh: bool = False) -> dict:
    """Read the word list (once) and compile its patterns."""
    global _cache
    if _cache is not None and path is None and not fresh:
        return _cache
    raw = json.loads((path or DATA_PATH).read_text(encoding="utf-8"))
    for it in raw["intents"]:
        it["_re"] = [re.compile(p, re.I) for p in it["patterns"]]
    raw["intents"].sort(key=lambda i: i.get("priority", 50))
    for t in raw["topics"].values():
        t["_kw"] = set(t["keywords"])
    raw["_pidgin_weak"] = [re.compile(p, re.I) for p in raw.get("pidgin_markers", [])]
    if path is None:
        _cache = raw
    return raw


def _tokens(text: str) -> set[str]:
    return set(re.findall(r"[a-z0-9']+", text.lower()))


def _similar(a: str, used: list[set[str]]) -> bool:
    ta = _tokens(a)
    if not ta:
        return True
    for tb in used:
        if not tb:
            continue
        if len(ta & tb) / len(ta | tb) >= 0.75:
            return True
    return False


def _is_pidgin(texts: list[str], data: dict) -> bool:
    blob = " ".join(texts)
    if _STRONG_PIDGIN.search(blob):
        return True
    weak = 0
    for rx in data["_pidgin_weak"]:
        weak += len(rx.findall(blob))
    return weak >= 3


def _detect_intent(text: str, data: dict) -> dict | None:
    for it in data["intents"]:
        if it["name"] == "crisis":
            continue                       # crisis is checked separately, over several messages
        if any(rx.search(text) for rx in it["_re"]):
            return it
    return None


def _crisis(data: dict) -> dict:
    return next(i for i in data["intents"] if i["name"] == "crisis")


def _detect_topic(texts: list[str], data: dict) -> str | None:
    words: list[str] = []
    for t in texts[-6:]:
        words += list(_tokens(t))
    best, score = None, 0
    for name, t in data["topics"].items():
        s = sum(1 for w in words if w in t["_kw"])
        if s > score:
            best, score = name, s
    return best


def _pool(d: dict, lang: str) -> list[str]:
    return list(d.get(lang) or d.get("en") or [])


def _take(rng: random.Random, pool: list[str], used: list[set[str]], n: int, taken: list[str]) -> list[str]:
    """Pick up to n fresh lines: not already said in the chat, not picked already."""
    pool = pool[:]
    rng.shuffle(pool)
    out: list[str] = []
    for line in pool:
        if len(out) == n:
            break
        if line in taken or line in out or _similar(line, used):
            continue
        out.append(line)
    return out


def _question(rng: random.Random, topic: str | None, lang: str, data: dict, used: list[set[str]], taken: list[str],
              bank: str | None = None) -> str | None:
    pools: list[list[str]] = []
    if bank and bank in data["question_banks"]:
        pools.append(_pool(data["question_banks"][bank], lang))      # light chat: easy questions first
    elif topic:
        pools.append(_pool(data["topics"][topic]["questions"], lang))
    banks = [_pool(b, lang) for b in data["question_banks"].values()]
    rng.shuffle(banks)
    pools += banks
    for p in pools:
        got = _take(rng, p, used, 1, taken)
        if got:
            return got[0]
    return None


def suggest(messages: list[tuple[bool, str]], rng: random.Random | None = None, data: dict | None = None) -> list[str]:
    """messages: [(is_me, text), ...] oldest first. Returns up to 3 ideas for what Me could type next."""
    rng = rng or random.Random()
    d = data or load()
    texts = [t for _, t in messages]
    used = [_tokens(t) for t in texts]
    lang = "pcm" if _is_pidgin(texts[-6:], d) else "en"
    taken: list[str] = []

    # Someone in real distress: only caring replies, never casual chat.
    recent_them = [t for is_me, t in messages[-4:] if not is_me]
    cr = _crisis(d)
    if any(rx.search(t) for t in recent_them for rx in cr["_re"]):
        return _take(rng, _pool(cr["replies"], lang), [], N_SUGGESTIONS, taken)

    # Brand new chat: openers.
    if not messages:
        out = _take(rng, _pool(d["openers"], lang), used, 2, taken)
        q = _question(rng, None, lang, d, used, out)
        return (out + ([q] if q else []))[:N_SUGGESTIONS]

    topic = _detect_topic(texts, d)

    # My message was the last one: help keep the conversation going.
    if messages[-1][0]:
        out: list[str] = []
        q1 = _question(rng, topic, lang, d, used, out)
        if q1:
            out.append(q1)
        q2 = _question(rng, None, lang, d, used, out)
        if q2:
            out.append(q2)
        out += _take(rng, _pool(d["continue_lines"], lang), used, 1, out)
        return out[:N_SUGGESTIONS]

    # Their message was the last one: answer it.
    run: list[str] = []
    for is_me, t in reversed(messages):
        if is_me:
            break
        run.append(t)
    text = " ".join(reversed(run[:2]))
    intent = _detect_intent(text, d)
    out = []
    if intent:
        want = 2 if intent.get("question", True) else N_SUGGESTIONS
        out = _take(rng, _pool(intent["replies"], lang), used, want, taken)
        if lang == "pcm" and len(out) < want:        # not enough Pidgin lines: top up from English
            out += _take(rng, _pool(intent["replies"], "en"), used, want - len(out), out)
        if intent.get("question", True):
            q = _question(rng, topic, lang, d, used, out, bank=intent.get("bank"))
            if q:
                out.append(q)
    else:
        out = _take(rng, _pool(d["fallback_replies"], lang), used, 2, taken)
        q = _question(rng, topic, lang, d, used, out)
        if q:
            out.append(q)
    if len(out) < N_SUGGESTIONS:
        out += _take(rng, _pool(d["fallback_replies"], lang), used, N_SUGGESTIONS - len(out), out)
    return out[:N_SUGGESTIONS]
