# Zuno website: what changed

## Brand
PlaySphere -> Zuno on every page, script, the admin dashboard, and the backend names users can see
(app name, Flutterwave and Premium checkout titles). Redis key prefixes (`playsphere:...`) were NOT renamed
on purpose: renaming them would drop live lobby/room state. Terms, Privacy and Refund body text still says
"PlaySphere" because it is legal wording for you to review.

## Design system (matches the Flutter app)
- `static/js/zuno-theme.js`: the app's 7 palettes (Zuno, Midnight, White, Pink, Ocean, Emerald, Sunset) as CSS variables.
  Tailwind's slate-* and brand-* colours now point at them, so every old page recolours.
  Non-Premium accounts are put back on the default theme, like the app.
- `static/css/zuno.css`: buttons, cards, inputs, chips, sheets, skeletons, toasts, bottom tab bar with the round + button,
  desktop side rail. Space Grotesk font, same radii as the app (18 / 14 / 28).
- `static/js/shell.js`: the app shell. Home | Chat | + | Reels | Celebs | Profile on phones, a side rail on desktop.
- `static/js/feed.js`: reel cards, comments, follow, stories viewer, status/reel/celeb upload sheets.

## New pages (same endpoints the app uses; routes added in main.py)
/home (stories + feed), /reels (full-screen, For you / Following), /celebs, /search (people + videos), /notifications,
/verify (see below). Existing pages were re-skinned: login/sign-up (with email codes, birthday, forgot password),
landing, Games (/dashboard), Chat (/friends), profile, settings, shop, premium, leaderboards, tournaments, battle pass,
achievements, referral, buy, lobby, room.

## Verification
- Website `/verify`: sign in, details form, document upload, $50 payment (card, and USDT when enabled), status page.
- Followers rule: 50,000 followers needed to apply or pay. Enforced on the SERVER (`MIN_FOLLOWERS` in
  `services/verification_rules.py`), and the page and the app show a note instead of the form.
- Admin "Verify a user for free" box (Admin > Verification): search username, badge type, required note,
  fresh 2FA code. Skips application, follower rule and fee. Only Super admin and Administrator
  (new permission `verification.grant`). Saved in the verification audit log and in Admin > Activity.
  Revoke with the existing "Remove badge" button.
- Flutter app: the apply and admin-review screens were removed. "Get verified" now opens `/verify`
  (after checking followers). The blue badge display is unchanged.

## Backend bugs found and fixed
`config.py` was missing settings the code reads (NOWPAYMENTS_*, PUBLIC_BASE_URL, CLOUDINARY_*, CONSOLE_*,
FIREBASE_SERVICE_ACCOUNT_JSON). `/verification/status` and `/pay/methods` returned HTTP 500 for everyone because of it.
Defaults were added (all empty = feature off), nothing else changed.
`services/push.py` reads FIREBASE_SERVICE_ACCOUNT_JSON while the README tells you to set FCM_SERVICE_ACCOUNT_JSON:
check which one your Render service uses.

---

# Admin dashboard: the 9 new tools (Admin menu, in this order)

All of them need a signed-in admin with 2FA. Every change is written to Admin > Activity log.
Sensitive ones ask for a fresh 2FA code (marked *).

1. **Content review** (admins + moderators): reported videos, reported tags and flagged sounds with Keep / Remove / Restore.
   Remove hides a video from every feed (nothing is deleted) and tells the owner; Restore brings it back.
2. **App settings**: maintenance mode*, announcement banner, forced update (minimum version)*, feature switches (calls,
   Word Battle, Sounds), limits (reel length, reels per day, strikes before a suspension).
   The app reads `GET /api/v1/app/config`; the Flutter app and the website both obey it.
3. **Prices and coins***: verification fee, the five ad package prices, Premium monthly and yearly, the 7 daily-bonus amounts, streak restore cost.
4. **Partners***: give free Premium days and/or coins with a required note; list of grants; remove the free Premium later.
5. **Announcements***: to everyone / Premium / free / verified / inactive for 7 days. Appears in notifications and as a push when Firebase is set up.
   "Test: send only to me" first. One send per minute.
6. **Health and usage**: database size, files stored inside the database, Cloudinary storage/bandwidth/credits, the cleanup queue
   (waiting, failing, oldest) with a "Run cleanup now" button, and which services are working.
7. **Payments**: list with failed/pending/refunded filters, revenue chart, refunds waiting, and "Record refund"*.
   Recording a refund does NOT move money: send it from Flutterwave/NOWPayments first, then record it here.
8. **Featured and trending**: pin sounds to the top of the Featured tab, weekly challenges (shown on the website Home), pin/ban hashtags in Trending.
9. **Strikes and suspensions** (in the Users drawer): strike, temporary suspension, everything reported against the person.
   Reaching the strike limit suspends automatically. A suspended person gets a clear message and cannot use the app.

Roles: Super admin and Administrator get all of it. Moderator gets 1, 8 and 9. Support and Analyst get none of it
(Analyst must stay totals-only, which an existing security test requires).

## More server bugs found and fixed while testing
- `sounds-backend.patch`, `cloudinary-media.patch` and `fix-promote-and-verification.patch` were in the repo but NOT applied. They are applied now.
  This is why Sounds, Cloudinary cleanup and the NOWPayments settings were missing from the running code.
- `services/push.py` imported a second copy of the `device_tokens` table, so any push send crashed. Fixed (duplicate model removed).
- The ad settings row could be created twice when two requests arrived together on a fresh database (HTTP 500). Fixed.
- The verification tests needed updating for the 50,000 follower rule; new tests added (`tests/test_admin_ops.py`).
- `python -m pytest tests` as one command cannot collect, because several old test files replace modules with fakes. Run the files one by one.

## Flutter app (not compiled here)
- Sends `X-App-Version` on every request. If the admin sets a minimum version, older apps get a full-screen "Please update" (`gate_screen.dart`).
- Maintenance mode shows "We'll be right back". The admin banner shows at the top of the main screen (`config_banner.dart`).
- Keep `AppConfig.version` equal to `version:` in pubspec.yaml each time you release.
- NOT done in the app yet: showing the weekly challenge, hiding buttons when a feature is switched off (the server already refuses with a clear message).
