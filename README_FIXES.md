# Backend fixes and additions (round 7)

Everything here is additive: no existing route, table or response field was removed or renamed.
New tables are created automatically by `Base.metadata.create_all` on the next start (no manual SQL).

## What was broken, and what is fixed

| Problem found in the old backend | Fix |
|---|---|
| **Block / unblock / blocked list / report / privacy / birthday / delete-account did not exist** (the app called `/safety/*`, every call failed) | New `routers/safety.py` + tables `user_blocks`, `user_reports`, `user_safety` |
| Blocking was not enforced anywhere (blocked people could still message, call, find you, add you) | Enforced in search, profile, friend requests, REST DMs, WebSocket DMs, groups, reactions, typing, calls, presence |
| Privacy settings (who can message / call / add, birthday, last seen, online) did not exist | Stored and enforced server-side |
| **Image uploads**: file type trusted from the client (an `.html` file labelled `image/png` could be stored and served from your domain = script injection), no size limit, files lost on every Render restart | `services/media.py`: type read from the file's bytes, size limits per type, stored in the database, served from `/media/<id>.<ext>` with `nosniff` + sandbox CSP, Range support for video/voice |
| Chat `media_url` accepted any string, so anyone could forge "gift:1000" / "challenge:..." messages | Only your own `/media/...` URLs accepted |
| Profile photo upload/delete (`/me/profile/photo`) did not exist | Added |
| `avatar_url` and `is_verified` missing from every user list | Added to `/auth/me`, friends, requests, search, profile, conversations, statuses, suggestions |
| Last-seen never saved (was written to a column that does not exist on `User`) | Now saved on `Profile.last_seen` |
| Online/offline events were sent to **every** connected user | Now only to friends who are allowed to see it, plus a snapshot of who is online when you connect |
| Anyone could react to any message id; anyone could send call signals to anyone | Participants only; call signals only inside a call that passed the permission checks |
| Calls: callee asleep = caller rings forever; no TURN; no quality settings | Offline callee gets "unavailable" (or a push + queued offer if FCM is configured); `/calls/ice` serves STUN + TURN; app asks for echo-cancelled audio and 720p video |
| No push notifications at all (`/push/register` missing, nothing sends) | Token registration + FCM HTTP v1 sender (DMs and incoming calls to phones with no live connection) |
| Missing: `/auth/config`, `/auth/email/send-code`, `/auth/password/forgot|reset`, `/friends/birthdays`, `/friends/suggestions` | Added (email via Resend HTTPS API; Render's free plan blocks SMTP) |
| No brute-force protection on login/signup/codes | Rate limiting (10 logins / 10 min per email+IP, etc.) |
| Webhook hash compared with `==` | Constant-time compare |
| Anyone could add anyone to a group; anyone could mark any status "viewed" | Friends only; friends/self only |
| **Verified accounts** | Full feature: application, private evidence, Flutterwave $50 fee, admin review, audit log, blue tick derived from the approved application |
| Age: no minimum | Signup birthday (when sent) and `/safety/birthday` require age 13+ |

## Signup crash on the live database (found from your Render log)
`IntegrityError: null value in column "last_seen" of relation "profiles" violates not-null constraint`.
Your code says `profiles.last_seen` may be empty, but the real Neon table was created with NOT NULL, and `create_all` never changes existing columns. So every new signup failed. Two fixes (either works, doing both is fine):
- Code (in this zip): new profiles now get `last_seen = now`.
- Database, instant, no redeploy: in the Neon SQL editor run
  `ALTER TABLE profiles ALTER COLUMN last_seen DROP NOT NULL;`

## Deploy (Render)
1. Replace your repo files with this folder (or copy `backend/` over it) and push. `requirements.txt` gained `google-auth` and `requests`.
2. Existing env vars stay. **New / optional env vars** (Render dashboard > Environment):
   - `ADMIN_USERNAMES` = your username (comma separated). On the next start that account becomes admin. Register the account in the app first.
   - `VERIFICATION_RETURN_URL` (optional) – https page after payment. Default: `<your site>/verification/done`, already built.
   - Flutterwave: you already have `FLW_SECRET_KEY`, `FLW_SECRET_HASH`, `FLW_CALLBACK_URL`. Nothing new. Your existing Flutterwave webhook URL (`/api/v1/payments/flutterwave/webhook`) now also settles verification payments (references starting `vfy_`). In the Flutterwave dashboard enable **Google Pay** (Settings > Payment methods) and USD.
   - Calls on mobile data: `TURN_URLS` (e.g. `turn:turn.example.com:3478,turns:turn.example.com:5349`) plus EITHER `TURN_SECRET` (your own coturn) OR `TURN_USERNAME` + `TURN_CREDENTIAL` (hosted TURN such as Metered/Twilio).
   - Push: `FCM_SERVICE_ACCOUNT_JSON` = the whole Firebase service-account JSON (Firebase console > Project settings > Service accounts > Generate key).
   - Email codes / password reset: `RESEND_API_KEY` and `MAIL_FROM` (verified sender domain at resend.com). Without them the app hides email codes and password reset answers "not available yet".
   - Make sure `SECRET_KEY` is a long random value (a warning is printed at start-up if it is still the default).
3. After deploy open `/health`, then test in this order: login, block someone, report, upload a photo, apply for verification (use Flutterwave TEST keys first), approve it from the admin screen, make a call.

## Tests
`python -m unittest discover -s backend/tests -v` runs 19 tests of the pure logic (status rules, upload sniffing, fee checks, Flutterwave request/verify handling against a fake, privacy rules, age rule, TURN credentials). They need no installed packages.

## NOT tested (be honest)
I could not run the server, a database, a phone, Flutterwave or a real call from here. Everything that touches the database, the routes, the websockets, FCM, email and WebRTC is syntax-checked and reviewed only. Test each item above on your staging service before real users.

## Things you must decide
- **Media in the database** keeps images alive across restarts, but Neon's free tier is ~0.5 GB. Watch the size; the `save_media` function is the single place to switch to S3/R2 later.
- **Images in chat are not Premium-only** over WebSocket (the old REST route was Premium-only). I left the old REST rule as is; tell me which you want.
- **Refunds** are manual (Flutterwave dashboard). Duplicate payments are flagged `duplicate_paid`.
- **Old JWTs stay valid after a password reset** (stateless tokens). Tell me if you want sessions that can be revoked.
- **Google Play**: selling the verification badge through an outside web checkout can break Play's billing policy. Check before publishing.


## Round 8: Premium bonuses, Lifestyle feed for verified accounts
- **Premium now really gives** 2x daily rewards (`services/daily.py`) and 1.5x XP (`services/xp.py`). Before, only the website text promised them.
- **Lifestyle** (verified accounts only post; everyone can watch, like, comment, report, block):
  - Tables: `life_posts`, `life_views`, `life_likes`, `life_comments`, `creator_stats`, `creator_awards` (auto-created).
  - Routes under `/api/v1/life`: `GET /feed`, `GET /users/{id}`, `POST /posts` (photo or video + caption), `DELETE /posts/{id}`, `POST /posts/{id}/view|like`, comments, `GET /me/dashboard`, `GET /awards`.
  - **3-day lifetime:** a post is hidden the moment it expires and physically deleted (with its file) by a background job every 20 minutes and at start-up. Owners (and admins) can delete earlier.
  - **Views:** one per person per post, never the author's own, blocked users excluded, rate-limited. Lifetime views are summed over all of a creator's posts and never go down when posts expire.
  - **Awards (lifetime views, YouTube-style):** 100K Silver Creator Award, 1M Gold Creator Award, 5M Platinum Creator Award, 10M Diamond Creator Award, 50M Master Creator Award, 100M Ruby Diamond Award, 500M Royal Diamond Award, 1B Billion Club Award. Earning one stores the award and sends an in-app notification; the top award shows next to the creator's name. Edit the list in `services/life_rules.py` to change names or numbers.
  - Reports accept `target_type: "post"`; account deletion removes everything a user posted.
- Tests: 23 backend logic tests now (award ladder, 3-day expiry).
- Watch the database size: posts store their photo/video in the database (max 30 MB each, 10 posts per user per day).

## Round 9: Followers and Reels (Instagram-style)
- **Follow system** (one-way): table `user_follows`; routes under `/api/v1/follow`: `POST/DELETE /{user_id}`, `GET /stats/{user_id}`, `GET /{user_id}/followers`, `GET /{user_id}/following`. Follow sends an in-app notification. Blocking someone removes follows both ways; blocked users cannot follow you.
- **Reels** (any user posts a short video, up to 30 MB, 20 per day): tables `reels`, `reel_views`, `reel_likes`, `reel_comments`; routes under `/api/v1/reels`: `GET /feed?tab=foryou|following`, `GET /users/{id}`, `POST` (video + caption + allow_download), `DELETE /{id}`, `/{id}/view|like|share`, comments. One view per person per reel (never your own). "For you" ranks fresh and popular reels (shares > comments > likes > views, decaying with age); "Following" shows people you follow.
- **Public share page** `GET /r/{id}`: a plain page that plays the reel in any browser, so shared links work outside the app.
- Reports accept `target_type: "reel"`; deleting an account removes reels, follows and likes.
- Tests: 26 backend logic tests (ranking, paging, text cleaning added).

## Round 10: Word Battle, notifications fix
- **Word Battle** (real two-player, server-controlled). Tables `word_matches`, `word_rounds`, `word_guesses`, `word_queue`, `word_stats` (auto-created). Routes under `/api/v1/word`: `GET /active`, `GET /matches/{id}`, `POST /rooms`, `POST /join {code}`, `POST /invite/{user_id}`, `POST /matches/{id}/accept|decline|word|guess|respond|leave`, `POST|DELETE /matchmake`, `GET /history|stats|leaderboard`.
  - **Round flow:** the creator enters a real English word (checked against a 98,809-word list in `app/data/words.txt.gz`, built from the Hunspell en_US dictionary by `tools/build_wordlist.py`) and an optional hint; the server scrambles it. The other player gets exactly 2 attempts (enforced by a unique database key, repeats are refused without costing an attempt). If they fail twice or run out of time the challenge goes back to the creator ("rescue"): they respond, the answer is revealed and they earn the stumper + response bonus. Roles swap each round; 6 rounds per match.
  - **Secrecy:** the secret word is only ever placed in the creator's copy of the state, and in everyone's copy once the round is over.
  - **Scoring (server only, edit in `services/word_rules.py`):** correct 10, first-try +2, stumper 5, response +3, streak +2 per previous consecutive win (max +10). Wins, points, win rate and a leaderboard are stored.
  - **Real time:** every change is pushed to both players over the existing websocket (`word:state`), the app also re-reads the match every 4 s, and `GET /word/active` resumes a match after a disconnect or app restart.
  - **Timers and abandoned games:** a background job (every 4 s) enforces: 60 s to choose a word, 60 s to guess, 20 s to respond; two missed turns in a row forfeits the match; a match nobody touches for 5 minutes is ended (the online player wins); stale invites (2 min), rooms (15 min) and queue entries (90 s) expire.
  - **Fair play:** only the two players can see or act on a match; blocked users cannot be invited or paired; one active match per person; room-code guessing is rate limited.
- **Bug fixed:** `GET /me/notifications` declared `payload: str` but returned an object, which would crash as soon as any notification existed. Now `dict`.
- `.gitignore` now ignores a plain file named `env` (that was how the Flutterwave key leaked).
- Tests: 33 backend logic tests (word validation, scrambling, anagram answers, scoring, roles, room codes, 98k word list).

## Round 11: dollars + USDT, business ads, admin console
**Prices (all US dollars):** Premium $3 / month, $30 / year (save $6) in `services/premium.py`; ad packages 1 day $3, 1 week $15, 1 month $50, 6 months $240, 1 year $420 in `services/promo_rules.py`; verification $50. Edit those files to change prices.

**Paying:** one checkout for Premium, ads and verification. Methods are switched on by environment variables:
- USDT (crypto) through NOWPayments: `NOWPAYMENTS_API_KEY`, `NOWPAYMENTS_IPN_SECRET`, optional `NOWPAYMENTS_PAY_CURRENCY` (default `usdttrc20`), `PUBLIC_BASE_URL` (e.g. https://playshare.onrender.com). In the NOWPayments dashboard set the IPN callback to `<PUBLIC_BASE_URL>/api/v1/pay/nowpayments/ipn` and copy the IPN secret into Render.
- Card / Google Pay in USD through Flutterwave: your existing `FLW_*` settings. Your existing Flutterwave webhook now also settles card payments for Premium and ads (references starting `chk_`).
- A payment is only ever marked paid after the provider confirms it: the USDT webhook signature is checked AND NOWPayments' API is asked; card payments use verify_by_reference. Underpaying never activates anything.
- The old naira Paystack Premium checkout is retired (the website /premium page can no longer buy; Premium is bought in the app).

**Ads:** routes under `/api/v1/promo`. Free users get one ad after every 2 reels and after every 2 stories; unskippable for 10 seconds; Premium users never get ads. Targeting by country (matches the profile country text), fair rotation, one view per person per 5 minutes, clicks/skips/completes counted once. Admin approval is required before an ad goes live; rejected ads are marked "refund due" and a console admin marks them refunded after sending the money back from the provider. Five reports pause an ad for review.

**Admin console (separate from the app):** open `https://<your-site>/console`. Own accounts (not app users), password + authenticator code (2FA), 30 minute sessions, lockout after 5 wrong tries, audit log of every action, optional `CONSOLE_ALLOWED_IPS`. Create the first admin on the server (Render shell): `python -m scripts.create_console_admin you@example.com` (you choose the password; it prints a 2FA secret to add to Google Authenticator). Set `CONSOLE_SECRET` to a long random string. The dashboard shows revenue (today / 7 days / month / all time, by source, 30-day chart), active (24h / 7d / 30d), inactive, banned, premium vs free, verified, plus queues for ads, verification, reports and refunds, and user search with ban / unban.
The in-app admin card was removed. The old role-based `/verification/admin/*` endpoints still exist; do not give any app account the admin role if you do not need it.

**Tests:** 42 backend logic tests (ad rules, targeting, 2FA against the official test vector, signed tokens, USDT signature and amount checks).
**Not tested:** the database code, routes, NOWPayments and Flutterwave calls, and the console in a browser (I had no server). Test with small amounts first.
