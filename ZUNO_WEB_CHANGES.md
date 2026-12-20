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
