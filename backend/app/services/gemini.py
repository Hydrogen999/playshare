"""One small helper for every Gemini call. The key stays on the server (Render environment)."""
from __future__ import annotations

import logging

import httpx

from app.config import settings

logger = logging.getLogger(__name__)


class GeminiError(Exception):
    """Gemini could not be reached or gave no answer."""


def api_key() -> str:
    return (settings.GEMINI_API_KEY or settings.GOOGLE_API_KEY).strip()


def generate(system: str, turns: list[tuple[str, str]], *, max_tokens: int = 2048, timeout: float = 20.0) -> str:
    """turns: [("user" | "model", text), ...], oldest first."""
    key = api_key()
    if not key:
        raise GeminiError("no key")
    try:
        r = httpx.post(
            f"https://generativelanguage.googleapis.com/v1beta/models/{settings.GEMINI_MODEL}:generateContent",
            headers={"x-goog-api-key": key},
            json={
                "systemInstruction": {"parts": [{"text": system}]},
                "contents": [{"role": role, "parts": [{"text": text}]} for role, text in turns],
                "generationConfig": {"maxOutputTokens": max_tokens},
            },
            timeout=timeout,
        )
    except httpx.HTTPError as e:
        logger.warning("Gemini request failed: %s", e.__class__.__name__)
        raise GeminiError("network") from e
    if r.status_code != 200:
        logger.warning("Gemini returned HTTP %s", r.status_code)      # never log chat text
        raise GeminiError(f"http {r.status_code}")
    try:
        parts = r.json()["candidates"][0]["content"]["parts"]
        text = "".join(p.get("text", "") for p in parts if not p.get("thought")).strip()
    except (KeyError, IndexError, TypeError, ValueError) as e:
        raise GeminiError("bad response") from e
    if not text:
        raise GeminiError("empty answer")
    return text
