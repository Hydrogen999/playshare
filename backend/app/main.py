from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from app import models  # noqa: F401
from app.config import settings
from app.database import Base, SessionLocal, engine
from app.routers import admin_ops
from app.routers import (
    achievements, admin, admin_auth, ads, ai, auth, avatars, battlepass, chess, daily, dm,
    friends, leaderboards, matches, me, notifications, pay, payments, promo,
    premium, push, referral, rooms, shop, stats, tokens, tournaments,
    users, xp, groups, polls, communities, reel_social, maps, engagement, admin_community, safety, media, calls, verification, life, follow, reel_share, reels, reel_discovery, sounds, word, live_location, snaps, trips, gifts, streams, earnings, admin_money,
)
from app.services import ops as ops_service
from app.services.http_security import SecurityMiddleware, secret_key_problem
from app.services.ledger import bootstrap_ledger
from app.ws import lobby as ws_lobby
from app.ws import room as ws_room
from app.ws import dm as ws_dm  # <-- Imported correctly here

Base.metadata.create_all(bind=engine)

_key_problem = secret_key_problem(settings.SECRET_KEY, settings.DATABASE_URL)
if _key_problem:
    # Refuse to start on a real server with a guessable signing key: anyone could forge a login.
    raise RuntimeError("[SECURITY] " + _key_problem)
if settings.SECRET_KEY.startswith("dev-secret"):
    print("[SECURITY WARNING] SECRET_KEY is the built-in default (fine only for local testing).")


@asynccontextmanager
async def lifespan(app: FastAPI):
    from app.services.video_probe import probe_available
    if not probe_available():
        print("[reels] ffprobe is not installed: uploaded videos are checked by file type and size only, "
              "not decoded (length, size and codec limits are skipped). Install ffmpeg on the server to enable them.")
    db = SessionLocal()
    try:
        bootstrap_ledger(db)
        try:                       # tidy up anything that expired while the server was off
            from app.services import life as _life
            _life.purge_expired(db)
        except Exception as e:
            print(f"[life purge at start failed] {e}")
        if settings.admin_usernames:
            from app.models.user import User as _User
            for uname in settings.admin_usernames:
                u = db.query(_User).filter(_User.username == uname).first()
                if u and u.role != "admin":
                    u.role = "admin"
                    print(f"[bootstrap] Promoted {uname} to admin")
            db.commit()
    finally:
        db.close()
    import asyncio

    async def _purge_loop():
        """Every 20 minutes delete lifestyle posts older than 3 days."""
        while True:
            await asyncio.sleep(1200)
            def _once():
                with SessionLocal() as s:
                    from app.services import life as _l
                    return _l.purge_expired(s)
            try:
                await asyncio.to_thread(_once)
            except Exception as e:
                print(f"[life purge failed] {e}")

    from app.services import word as _word, word_push as _wp
    _wp.set_loop(asyncio.get_running_loop())

    async def _word_loop():
        """Every 4 seconds: Word Battle timers, abandoned games, stale invites."""
        while True:
            await asyncio.sleep(4)
            def _tick():
                with SessionLocal() as s:
                    return _word.tick(s)
            try:
                for mid in await asyncio.to_thread(_tick):
                    await asyncio.to_thread(_wp.notify, mid)
            except Exception as e:
                print(f"[word tick failed] {e}")

    async def _trip_loop():
        """Every minute: tell friends about trips that have not arrived in time."""
        from app.services import trips as _trips
        from app.ws.dm import _push_dm, dm_hub
        while True:
            await asyncio.sleep(60)
            def _once():
                with SessionLocal() as s:
                    return _trips.tick(s)
            try:
                for ev in await asyncio.to_thread(_once):
                    await dm_hub.send_to_users([ev["recipient_id"], ev["owner_id"]], ev["payload"])
                    await asyncio.to_thread(_push_dm, ev["owner_id"], ev["recipient_id"], ev["payload"].get("content") or "Trip alert", None)
            except Exception as e:
                print(f"[trip tick failed] {e}")

    trip_task = asyncio.create_task(_trip_loop())
    task = asyncio.create_task(_purge_loop())
    word_task = asyncio.create_task(_word_loop())
    from app.services import daily_challenge
    challenge_task = asyncio.create_task(daily_challenge.loop())
    from app.services import play_refunds
    refund_task = asyncio.create_task(play_refunds.loop())  # noqa: F841
    yield
    challenge_task.cancel()
    task.cancel()
    word_task.cancel()
    trip_task.cancel()


_docs_on = settings.DATABASE_URL.startswith("sqlite") or settings.ENABLE_DOCS
app = FastAPI(
    title=settings.APP_NAME, version="1.0.0", lifespan=lifespan,
    # The interactive API explorer lists every endpoint (admin ones too): only on local test servers.
    docs_url="/docs" if _docs_on else None,
    redoc_url="/redoc" if _docs_on else None,
    openapi_url="/openapi.json" if _docs_on else None,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_list,
    allow_credentials="*" not in settings.cors_list,   # logins use a header token, not cookies; "*" + credentials is unsafe
    allow_methods=["*"],
    allow_headers=["*"],
)

ops_service.install_filters()               # admin-removed reels disappear from every query (and can be restored)


@app.middleware("http")
async def app_switches(request, call_next):
    """Maintenance mode and forced app updates (both set in Admin > Settings)."""
    from starlette.concurrency import run_in_threadpool
    path = request.url.path
    if path.startswith("/api/") and "/admin" not in path and not path.endswith(("/app/config", "/webhook", "/ipn")) and "callback" not in path:
        maint = ops_service.cached("maintenance") or await run_in_threadpool(ops_service.get, "maintenance")
        if maint["on"]:
            return JSONResponse({"detail": maint["message"], "maintenance": True}, status_code=503)
        sent = request.headers.get("x-app-version")
        if sent:
            ver = ops_service.cached("version") or await run_in_threadpool(ops_service.get, "version")
            mn = ver.get("min_android")
            if mn and ops_service.parse_version(sent) and ops_service.parse_version(sent) < ops_service.parse_version(mn):
                return JSONResponse({"detail": ver["message"], "update_required": True, "update_url": ver["update_url"], "min_version": mn}, status_code=426)
    return await call_next(request)


app.add_middleware(SecurityMiddleware)      # safe headers on every response + request size limits

# --- API ROUTERS ---
app.include_router(auth.router)
app.include_router(users.router)
app.include_router(me.router)
app.include_router(avatars.router)
app.include_router(rooms.router)
app.include_router(tokens.router)
app.include_router(stats.router)
app.include_router(xp.router)
app.include_router(daily.router)
app.include_router(friends.router)
app.include_router(dm.router)
app.include_router(notifications.router)
app.include_router(matches.router)
app.include_router(shop.router)
app.include_router(premium.router)
app.include_router(tournaments.router)
app.include_router(leaderboards.router)
app.include_router(referral.router)
app.include_router(achievements.router)
app.include_router(battlepass.router)
app.include_router(payments.router)
app.include_router(pay.router)
app.include_router(promo.router)
app.include_router(ads.router)
app.include_router(push.router)
app.include_router(chess.router)
app.include_router(groups.router)
app.include_router(polls.router)
app.include_router(admin_community.router)
app.include_router(engagement.router)
app.include_router(maps.router)
app.include_router(reel_social.router)
app.include_router(communities.router)
app.include_router(safety.router)
app.include_router(media.router)
app.include_router(calls.router, dependencies=[Depends(ops_service.feature_on("calls"))])
app.include_router(ai.router)
app.include_router(admin.router)
app.include_router(admin_auth.router)
app.include_router(reel_share.router)
app.include_router(verification.router)
app.include_router(life.router)
app.include_router(follow.router)
app.include_router(live_location.router, dependencies=[Depends(ops_service.feature_on("live_location"))])
app.include_router(snaps.router, dependencies=[Depends(ops_service.feature_on("snaps"))])
app.include_router(trips.router, dependencies=[Depends(ops_service.feature_on("trips"))])
app.include_router(gifts.router, dependencies=[Depends(ops_service.feature_on("gifts"))])
app.include_router(streams.router, dependencies=[Depends(ops_service.feature_on("live"))])
app.include_router(earnings.router)
app.include_router(admin_money.router)
app.include_router(reel_discovery.router)
app.include_router(admin_ops.router)
app.include_router(admin_ops.public)
app.include_router(sounds.router, dependencies=[Depends(ops_service.feature_on("sounds"))])
app.include_router(reels.router)
app.include_router(reels.public)
app.include_router(word.router, dependencies=[Depends(ops_service.feature_on("word_battle"))])

# --- WEBSOCKET ROUTERS ---
app.include_router(ws_lobby.router)
app.include_router(ws_room.router)
app.include_router(ws_dm.router)  # <-- Added correctly at the bottom

FRONTEND_DIR = Path(__file__).resolve().parents[2] / "frontend"
STATIC_DIR = FRONTEND_DIR / "static"


@app.get("/health")
def health():
    return {"status": "ok", "app": settings.APP_NAME}


@app.get("/api/v1/stats/live")
async def live_stats():
    try:
        from app.redis_client import get_redis
        r = get_redis()
        count = await r.hlen("playsphere:lobby:players")
        return {"online": count}
    except Exception:
        return {"online": 0}


if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


def _serve(filename: str):
    page = FRONTEND_DIR / filename
    if not page.exists():
        return JSONResponse({"error": f"{filename} not found"}, status_code=500)
    return FileResponse(page)


@app.get("/")
def root():
    return _serve("landing.html")


@app.get("/admin")
def admin_page():
    """The administrator dashboard. It still needs an admin login to show any data."""
    page = FRONTEND_DIR / "admin.html"
    if not page.exists():
        return JSONResponse({"error": "admin.html not found"}, status_code=500)
    return FileResponse(page, headers={
        "Cache-Control": "no-store", "X-Frame-Options": "DENY",
        "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer",
    })


@app.get("/login")
def login_page():
    return _serve("login.html")


# --- Zuno web pages (same screens as the mobile app) ---
@app.get("/home")
def home_page():
    return _serve("home.html")


@app.get("/reels")
def reels_page():
    return _serve("reels.html")


@app.get("/celebs")
def celebs_page():
    return _serve("celebs.html")


@app.get("/search")
def search_page():
    return _serve("search.html")


@app.get("/notifications")
def notifications_page():
    return _serve("notifications.html")


@app.get("/verify")
def verify_page():
    """Get verified: sign in, apply, upload documents, pay, and see the status."""
    return _serve("verify.html")


@app.get("/dashboard")
def dashboard():
    return _serve("dashboard.html")


@app.get("/profile")
def profile_page():
    return _serve("profile.html")


@app.get("/lobby")
def lobby_page():
    return _serve("lobby.html")


@app.get("/room")
def room_page():
    return _serve("room.html")


@app.get("/user")
def user_page():
    return _serve("user.html")


@app.get("/friends")
def friends_page():
    return _serve("friends.html")


@app.get("/shop")
def shop_page():
    return _serve("shop.html")


@app.get("/tournaments")
def tournaments_page():
    return _serve("tournaments.html")


@app.get("/buy")
def buy_page():
    return _serve("buy.html")


@app.get("/buy/callback")
def buy_callback():
    return _serve("buy.html")




@app.get("/premium")
def premium_page():
    return _serve("premium.html")




@app.get("/leaderboards")
def leaderboards_page():
    return _serve("leaderboards.html")


@app.get("/referral")
def referral_page():
    return _serve("referral.html")


@app.get("/achievements")
def achievements_page():
    return _serve("achievements.html")


@app.get("/identity")
def identity_page():
    return _serve("identity.html")


from app.routers import relays as _relays  # noqa: E402
app.include_router(_relays.router)
from app.routers import battles as _battles  # noqa: E402
app.include_router(_battles.router)
from app.routers import support as _support  # noqa: E402
app.include_router(_support.router)
from app.routers import payout_options as _po  # noqa: E402
app.include_router(_po.router)
from app.routers import pay_return as _pay_return  # noqa: E402
app.include_router(_pay_return.router)


@app.get("/vendor")
def vendor_page():
    return _serve("vendor.html")


@app.get("/support")
def support_page():
    return _serve("support.html")


@app.get("/join/{kind}/{item_id}")
def invite_page(kind: str, item_id: str):
    import re
    from fastapi.responses import HTMLResponse
    # only a plain id of a known kind may go into the page
    ok = kind in ("live", "relay") and re.fullmatch(r"[A-Za-z0-9-]{1,36}", item_id)
    button = f'<p><a href="zuno://join/{kind}/{item_id}" style="display:inline-block;padding:14px 26px;background:#7c3aed;color:#fff;border-radius:30px;text-decoration:none">Open in Zuno</a></p>' if ok else ""
    what = "a live" if kind == "live" else "a Sound Relay"    # nothing from the URL is put in the page
    return HTMLResponse(f"""<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta property="og:title" content="Join {what} on Zuno"><title>Join {what}</title>
<body style="font-family:sans-serif;text-align:center;padding:40px"><h2>Your friend invited you to {what} on Zuno</h2>
{button}<p>Sign in to the Zuno app to join. New here? <a href="/">Create your account</a>.</p>""")


@app.get("/battlepass")
def battlepass_page():
    return _serve("battlepass.html")




@app.get("/settings")
def settings_page():
    return _serve("settings.html")


@app.get("/terms")
def terms_page():
    return _serve("terms.html")


@app.get("/privacy")
def privacy_page():
    return _serve("privacy.html")


@app.get("/refund")
def refund_page():
    return _serve("refund.html")


@app.get("/admin/ads")
def admin_ads_page():
    return _serve("admin-ads.html")

@app.get("/join")
def join_page():
    return _serve("join.html")


@app.get("/verification/done")
def verification_done():
    """Where Flutterwave sends people after paying. Straight back to their status page."""
    from fastapi.responses import RedirectResponse
    return RedirectResponse("/verify?paid=1", status_code=302)


from app.routers import market as _market  # noqa: E402
from app.models.market import Shop as _Shop  # noqa: E402
app.include_router(_market.router)
from app.routers import market_orders as _orders  # noqa: E402
app.include_router(_orders.router)
from app.routers import market_promos as _promos  # noqa: E402
app.include_router(_promos.router)
from app.routers import market_digital as _digital  # noqa: E402
app.include_router(_digital.router)
from app.routers import market_share as _share  # noqa: E402
app.include_router(_share.router)
from app.models.google_link import GoogleLink as _GoogleLink  # noqa: E402
from app.routers import auth_google as _google  # noqa: E402
app.include_router(_google.router)
from app.models.play_purchase import PlayPurchase as _Play  # noqa: E402
from app.routers import market_play as _market_play  # noqa: E402
app.include_router(_market_play.router)
from app.routers import premium_play as _premium_play  # noqa: E402
app.include_router(_premium_play.router)
from app.routers import paystack_webhook as _paystack  # noqa: E402
app.include_router(_paystack.router)
from app.models.play_purchase import PlayIntent as _Intent  # noqa: E402
from app.routers import pay_play as _pay_play  # noqa: E402
app.include_router(_pay_play.router)
from app.services import safety_watch as _safety_watch  # noqa: E402,F401  (starts the chat safety checks)
from app.routers import crashes as _crashes  # noqa: E402
app.include_router(_crashes.router)
from app.routers import market_chat as _market_chat  # noqa: E402
app.include_router(_market_chat.router)
from app.routers import market_ai as _ai  # noqa: E402
app.include_router(_ai.router)
Base.metadata.create_all(bind=engine, tables=[_Intent.__table__, Base.metadata.tables["play_refunds"]])
Base.metadata.create_all(bind=engine, tables=[_Play.__table__])
Base.metadata.create_all(bind=engine, tables=[_GoogleLink.__table__])
Base.metadata.create_all(bind=engine, tables=[t for n, t in Base.metadata.tables.items() if n.startswith("market_")])
