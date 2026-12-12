"""HTTP hardening that does not need a database: secret-key check, request size limits
and safe response headers. Written as plain ASGI so it also works with the WebSocket routes untouched."""

from __future__ import annotations

import json

MB = 1024 * 1024
JSON_LIMIT = 1 * MB            # normal API calls (JSON) never need more than this
UPLOAD_LIMIT = 40 * MB         # multipart uploads (photos, videos, documents)


def secret_key_problem(secret: str, database_url: str) -> str | None:
    """On a real server (anything that is not the local SQLite test database) the login-token
    signing key must be long and private. A known key lets anyone forge a login for any account."""
    if (database_url or "").startswith("sqlite"):
        return None
    if (secret or "").startswith("dev-secret") or len(secret or "") < 32:
        return ("SECRET_KEY is missing, the built-in default, or shorter than 32 characters. "
                "Set a long random SECRET_KEY in the server environment, for example the output of: "
                "python -c \"import secrets; print(secrets.token_urlsafe(48))\"")
    return None


def max_body_bytes(content_type: str) -> int:
    return UPLOAD_LIMIT if (content_type or "").lower().startswith("multipart/") else JSON_LIMIT


def extra_headers(https: bool) -> list[tuple[bytes, bytes]]:
    h = [
        (b"x-content-type-options", b"nosniff"),
        (b"referrer-policy", b"no-referrer"),
        (b"x-frame-options", b"SAMEORIGIN"),
        (b"permissions-policy", b"camera=(self), microphone=(self), geolocation=()"),
    ]
    if https:
        h.append((b"strict-transport-security", b"max-age=31536000; includeSubDomains"))
    return h


class SecurityMiddleware:
    """Adds safe headers to every response and refuses oversized request bodies (HTTP 413)."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers", [])}
        if scope.get("method") in ("POST", "PUT", "PATCH"):
            try:
                length = int(headers.get("content-length", "0"))
            except ValueError:
                length = 0
            if length > max_body_bytes(headers.get("content-type", "")):
                body = json.dumps({"detail": "Request is too large."}).encode()
                await send({"type": "http.response.start", "status": 413,
                            "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())]
                            + extra_headers(False)})
                await send({"type": "http.response.body", "body": body})
                return
        https = scope.get("scheme") == "https" or headers.get("x-forwarded-proto", "").lower() == "https"

        async def send_with_headers(message):
            if message["type"] == "http.response.start":
                existing = {k.lower() for k, _ in message.get("headers", [])}
                message = dict(message)
                message["headers"] = list(message.get("headers", [])) + [
                    (k, v) for k, v in extra_headers(https) if k not in existing]
            await send(message)

        await self.app(scope, receive, send_with_headers)
