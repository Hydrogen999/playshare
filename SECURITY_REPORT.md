# Zuno backend: security review, Phase 9 (first pass)

Scope of this pass: code review of the backend you sent plus automated tests of the new protections.
It is **not** a penetration test. Nothing here was run against your live server.

## Fixed in this pass (each has an automated test in `backend/tests/test_security.py`)

| # | Problem | Fix |
|---|---------|-----|
| 1 | Server could start with the built-in default `SECRET_KEY`. Anyone knowing it can forge a login for any account, including admins. | On a real server (any non-SQLite database) the app now **refuses to start** unless `SECRET_KEY` is 32+ characters and not the default. |
| 2 | Login limit could be dodged: it counted per IP + email, and the IP comes from a header the visitor can fake. | Added a per-**account** limit (12 tries / 10 min, 10 password resets / hour) that ignores the IP header. |
| 3 | Payment check compared only the amount. Paying the same number in another currency, or reusing another transaction's record, was not caught. | One shared check (`payment_checks.py`) now verifies amount, currency and reference for coin purchases (Paystack + Flutterwave), Premium and Battle Pass. |
| 4 | Stolen login tokens stayed valid for 24 h, even after a password reset. | Added token revocation. Password reset now signs the account out everywhere; new `POST /api/v1/auth/logout-all`. Applies to the API and to the chat WebSocket. |
| 5 | Banned users could keep chatting and calling over the chat WebSocket with an old token. | The chat socket now refuses banned, deleted and revoked accounts. Banning cuts their live connection. |
| 6 | Tokens without an expiry or user id were accepted by the decoder. | The decoder now requires `exp` and `sub`; tokens carry `iat`. |
| 7 | No response security headers, no request size limit. | New middleware: `nosniff`, `Referrer-Policy`, `X-Frame-Options`, `Permissions-Policy`, HSTS on HTTPS; JSON bodies over 1 MB and uploads over 40 MB get HTTP 413. |
| 8 | `/docs` and `/openapi.json` publicly listed every endpoint (including admin). | Switched off on real servers (set `ENABLE_DOCS=true` to turn it on). |
| 9 | CORS `*` combined with `allow_credentials=True`. | Credentials are now off when origins are `*` (your logins use a header token, not cookies). |

## Reviewed and found OK
* No raw SQL: all queries go through the ORM (no SQL injection found in the code reviewed).
* No `eval`/`exec`/`pickle`/`subprocess`; outbound HTTP goes only to fixed provider URLs (no SSRF found).
* Passwords: bcrypt, cost 12 (acceptable; Argon2id is a "nice to have", not an emergency).
* Registration cannot set `role` (no mass-assignment); public user output has no email.
* Email codes: hashed, 10-minute expiry, 5-attempt cap, resend limits.
* Payment webhooks: signature checked in constant time; amount re-verified with the provider; coin grants are idempotent.
* File uploads: type sniffing and size limits exist (`services/media.py`).

## Known problems NOT fixed yet (please read)
1. **Media is stored in the database and served by public link.** Anyone with a media link can open it, including images from private chats. Needs object storage + signed URLs (planned with the move off the free database).
2. **Flutterwave Premium never activates.** `POST /premium/subscribe/flw` creates a pending subscription, but nothing verifies it (the verify code only talks to Paystack, and the webhook only handles coin purchases and verification fees). If any user pays this way they are charged without getting Premium. Not used by the app code I was given, but the route is live.
3. **Rate limits live in server memory** and reset on every restart / sleep (free Render). Fine for one server, not for several.
4. **`CORS_ORIGINS="*"` in `render.yaml`.** Set it to your real website address(es) before launch (mobile apps do not need CORS).
5. **Admin dashboard still lacks** two-factor login, separate admin sessions and roles beyond "admin" (Phase 8).
6. **No refresh tokens**: access tokens last 24 h (now revocable).
7. **IP for rate limiting** is taken from the first `X-Forwarded-For` entry, which a visitor can fake. Per-account limits cover login/reset; signup spam limits by IP are weak.
8. **Not reviewed yet:** per-endpoint ownership checks (IDOR) in every router, the lobby/room WebSockets, group chats, reels/life endpoints, dependency vulnerabilities (run `pip install pip-audit && pip-audit -r requirements.txt` on your computer), Flutter app secure storage, database user permissions, backups.

## Do these on Render (5 minutes)
1. Environment: make sure `SECRET_KEY` is a long random value (the `render.yaml` blueprint generates one). If you ever used the default, every login token could have been forged: set a new key (this logs everyone out once).
2. Set `CORS_ORIGINS` to your real website origin(s), not `*`.
3. Never commit `.env`, Firebase JSON, payment keys. If any was pushed to GitHub, rotate it now.
4. After the move to Postgres: use a database user that can only read/write the app's tables, and turn on automatic daily backups; test a restore once.


---

# Phase 8: admin dashboard security (this pass)

## What changed (each point has automated tests: `test_admin_security.py`, `test_admin_deps.py`, `test_dashboard.js`)
| Area | Before | Now |
|---|---|---|
| Sign-in | Same login as a normal user; anyone with an admin's password or stolen app token had full admin power | Separate admin sign-in: password **plus 2FA code** (authenticator app). Dashboard tokens use a different signing key and audience, so a normal app token can never open the dashboard and the reverse. |
| 2FA | none | TOTP (RFC 6238, tested against the official test vectors). The secret is **not stored**: it is derived from `SECRET_KEY` + admin + version, so a stolen database copy gives nothing. One-time recovery codes (only hashes kept). A code can be used once. |
| Sessions | none (24 h app token) | Every dashboard session is a row that can be ended **immediately**; 30 min idle limit; 8 h absolute limit; banning/removing an admin ends their sessions; password and role changes end sessions. |
| Roles | one level, "admin" | super_admin, admin, moderator, support, analyst, checked **on the server** on every route. Support and moderators never receive email or IP data (the server hides it, and email search is disabled for them). |
| Sensitive actions | one click | Ban/unban, verification decisions, ads changes, coin grants, team changes and ending other sessions need a **2FA code from the last 10 minutes**. |
| Brute force | per-IP only (fakeable) | per-IP **and** per-account limits on sign-in and on 2FA codes; same error for every kind of wrong login (no account guessing); equal timing for unknown emails. |
| Logging | basic ban log | Security log: every sign-in, failure, lock-out, new-address sign-in, recovery-code use, blocked action (403), 2FA change, role change. Email alert to the admin on new-address sign-in, recovery-code use and 2FA reset (needs your email provider key). |
| Passwords | same as users | Admin password reset requires 12+ characters, mixed types, no common words. A weak current password is allowed (so nobody is locked out) but shows a warning banner and is logged. |
| Dangerous endpoint | `POST /tokens/dev/grant` let ANY admin create up to 10,000 coins per call | Now super admin only, needs a fresh 2FA code, and every grant is written to the audit log. |
| Reports | banning via a report left no record | Now logged, requires ban permission and a fresh 2FA code. |

## Known limitations (please read)
1. **First-time 2FA enrolment:** until an admin completes setup, someone who knows their password could enrol *their own* authenticator first. Do the setup straight after deploying. It is logged and the legitimate admin is alerted by email if email is configured.
2. **The Flutter app's own verification screen** signs in with a normal login and has no 2FA. It is limited to verification routes. Set `ADMIN_APP_TOKEN_ACCESS=false` to switch it off completely.
3. **IP addresses** come from the proxy header. They show where traffic appeared to come from, not exact locations, and a visitor can fake the first part of that header (the full chain is stored so you can see it).
4. **Rate limits are kept in server memory** and restart with the server. Account lock-outs are therefore short-lived on a free host that sleeps.
5. **`SECRET_KEY` rotation resets everyone's 2FA** (secrets are derived from it). Recovery: `python scripts/admin_reset_2fa.py USERNAME`.
6. **Not built yet:** payment monitoring page, media/content moderation queue, push or SMS alerts, hardware-key (WebAuthn) login, IP allow-listing for the dashboard.
7. **Testing honesty:** the permission, session, 2FA and dashboard code was run in automated tests with a simulated database and web framework. The database queries and new endpoints themselves have not been executed against a real database or a real browser. Test the checklist below after deploying.

## Test it after deploying (15 minutes)
1. Sign in, set up 2FA, download the recovery codes.
2. Sign out, sign in again with a fresh code. Try the same code twice: the second try must fail.
3. Ban a test account: a pop-up must ask for a code. Wait 10 minutes, ban another: asked again.
4. Add a test moderator on Team: sign in as them. They must see no emails/IPs and no Team or Security pages.
5. Copy a moderator session id and end it from Sessions as super admin: the moderator is kicked out within a second.
6. Open `/admin` API calls with a normal app token (browser dev tools): they must answer 401.
7. Try 10 wrong passwords: you must get "Too many attempts".
