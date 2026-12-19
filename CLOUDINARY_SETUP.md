# Moving media to Cloudinary

## Why
Render suspended the app because the free 5 GB of monthly **bandwidth** ran out. Every photo, voice note and video was sent to users through the Render server. With this change Cloudinary sends the files and Render only sends a tiny redirect. (Neon storage was never the problem: media was only ~41 MB.)

## What changes
- With the three keys set, **new uploads go to Cloudinary**. The database keeps only a small record.
- Links never change: `/media/<id>.<ext>` still works, it now redirects.
- Old files keep working until you move them with the script.
- Deleting a reel / status / post / account also deletes its Cloudinary files (queued and retried, so a network blip leaves nothing behind).
- If Cloudinary is down during an upload, the file is saved in the database instead, so no upload is lost.
- With no keys set, the app behaves exactly as before.

## Steps (in this order)
1. **Neon backup**: Backup & Restore, create a branch of `production`.
2. **Render, Environment**: add `CLOUDINARY_CLOUD_NAME`, `CLOUDINARY_API_KEY`, `CLOUDINARY_API_SECRET` (or one `CLOUDINARY_URL` from the Cloudinary dashboard). Keep the secret out of chat and out of GitHub.
3. **Merge the changes** into your code (`cloudinary-media.patch` (from the folder that contains `backend/`: `patch -p1 < cloudinary-media.patch`), or copy the files listed below), push to GitHub.
4. **The app must be running** to deploy: either wait for the monthly reset or remove the usage limit.
5. Open the app, upload one photo. In the Cloudinary dashboard, Media Library, a `playsphere` folder should appear. In Neon, that row's `data` is empty.
6. **Move the old files** (Render, Shell):
   `python scripts/migrate_media_to_cloudinary.py --dry-run`, then `--limit 3`, then with no options.
7. In Neon's SQL editor, run alone: `VACUUM FULL media_files;`

## Files
New: `app/models/cloud_media.py`, `app/services/cloud_media.py`, `scripts/migrate_media_to_cloudinary.py`, `tests/test_cloud_media.py`
Changed: `app/models/__init__.py`, `app/services/media.py`, `app/routers/media.py`, `app/services/reels.py`, `app/services/reel_meta.py`, `app/services/life.py`, `app/services/promo.py`, `app/routers/safety.py`

## Tested (Cloudinary's network is faked; no account was used)
10 new tests: Cloudinary's documented signature example, keys on/off, signed upload, bytes leave the database, fallback when Cloudinary is down or refuses, redirect plus old files still served, reel deletion queues and runs Cloudinary cleanup, failed deletes retried then dropped, migration (dry run, one failure, re-run, same links). I broke the code on purpose three ways and the tests caught each. All 10 existing test files still pass.

## NOT tested
- A real upload to a real Cloudinary account. After step 5, check it by eye.
- Video playback through the redirect on a real phone (Android players follow redirects normally; test one reel).
- Cloudinary's free-plan limits: I did not check the current numbers. Look at your Cloudinary dashboard usage.

## Still open
- Uploads still pass through Render once (app, then server, then Cloudinary), about the file size per upload. Much smaller than playback, but the next step is uploading straight from the phone with a signed link.
- Files are public by link. Followers-only / only-me reels need signed expiring links (next step).
- Files sent in chat messages are not deleted when messages expire. If your disappearing-messages job deletes messages, make it call `cloud_media.forget_ids(db, ids)` before deleting the media rows.
