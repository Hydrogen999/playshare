# Sharing Reels and Reels streaks

## What users see
* The **send arrow** on a Reel now opens "Send to": search people, pick one or many (up to 20), press Send. Each person gets a Reel card in their chat; tapping it opens the Reel. If the Reel was deleted the card says so. "Share link" in the same sheet still opens the phone's normal share menu (WhatsApp etc.).
* A **streak** with a friend starts when you send them a Reel and they send a **different** Reel back within 24 hours. After that, one exchange per day keeps it alive. The chat header shows the streak, whose turn it is, and a countdown.
* Miss a whole day and the streak is "lost" but can be **restored for 3 days** for 100 coins (tap the streak in the chat). After 3 days it ends for good.

## Rules (all decided by the server, in UTC; the phone's clock is never used)
* Only **friends** can have a streak. Sharing with others still works but never counts.
* A Reel counts **once per pair, ever**. Sending the same Reel back and forth does nothing.
* Sharing to yourself does nothing. Sending twice in a row does not complete your own exchange.
* The streak goes up by **at most 1 per day**; extra exchanges the same day do not add.
* An exchange is dated by when it **began**, so sharing at 23:50 and getting a Reel back at 00:10 still counts.
* If the other person answers after 24 hours, it does not complete the exchange (it becomes their own first share).
* Restoring puts the streak back as of "yesterday", so one exchange **today** continues it. The old free restore was removed (it let anyone restore any streak for nothing).
* Both phones get the new streak state instantly (WebSocket event `streak:update`).

## Server pieces
`POST /api/v1/reels/{id}/share-to` {recipient_ids}  ·  `GET /api/v1/streaks`  ·  `GET /api/v1/streaks/{friend_id}`  ·
`POST /api/v1/streaks/{friend_id}/restore`  ·  `GET /api/v1/reels/item/{id}`
New tables (created automatically): `reel_shares`, `reel_streaks`. The old per-message streak columns are no longer used.

## Not done yet
* Push reminders ("your streak ends in 3 hours", "restore available").
* Per-user time zones (the streak day changes at midnight UTC, which is 1 AM in Nigeria).
* Reel tagging (@username) and categories: Phase 5 part 2.
