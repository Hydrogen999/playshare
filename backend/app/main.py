from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from app import models  # noqa: F401
from app.config import settings
from app.database import Base, SessionLocal, engine
from app.routers import (
    achievements, ads, auth, avatars, battlepass, chess, daily, dm,
    friends, leaderboards, matches, me, notifications, payments,
    premium, push, referral, rooms, shop, stats, tokens, tournaments,
    users, xp, groups, safety, media, calls, verification, life, follow, reels, word, promo, pay, console,
)
from app.services.ledger import bootstrap_ledger
from app.ws import lobby as ws_lobby
from app.ws import room as ws_room
from app.ws import dm as ws_dm  # <-- Imported correctly here

Base.metadata.create_all(bind=engine)

if settings.SECRET_KEY.startswith("dev-secret"):
    print("[SECURITY WARNING] SECRET_KEY is the built-in default. Set a long random SECRET_KEY in the environment.")


@asynccontextmanager
async def lifespan(app: FastAPI):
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
                    from app.services import life as _l, promo as _p
                    _p.end_expired(s)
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

    task = asyncio.create_task(_purge_loop())
    word_task = asyncio.create_task(_word_loop())
    yield
    task.cancel()
    word_task.cancel()


app = FastAPI(title=settings.APP_NAME, version="1.0.0", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_list,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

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
app.include_router(ads.router)
app.include_router(push.router)
app.include_router(chess.router)
app.include_router(groups.router)
app.include_router(safety.router)
app.include_router(media.router)
app.include_router(calls.router)
app.include_router(verification.router)
app.include_router(life.router)
app.include_router(follow.router)
app.include_router(reels.router)
app.include_router(reels.public)
app.include_router(word.router)
app.include_router(promo.router)
app.include_router(pay.router)
app.include_router(console.router)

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


@app.get("/login")
def login_page():
    return _serve("login.html")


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


@app.get("/buy/flw-callback")
def buy_flw_callback():
    return _serve("buy.html")    


@app.get("/premium")
def premium_page():
    return _serve("premium.html")


@app.get("/premium/callback")
def premium_callback():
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


@app.get("/battlepass")
def battlepass_page():
    return _serve("battlepass.html")


@app.get("/battlepass/callback")
def battlepass_callback():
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
    """Where Flutterwave sends people after paying for account verification."""
    from fastapi.responses import HTMLResponse
    return HTMLResponse(
        "<!doctype html><meta name=viewport content='width=device-width,initial-scale=1'>"
        "<title>Payment received</title>"
        "<body style='font-family:system-ui;background:#0b0b14;color:#fff;display:flex;min-height:100vh;"
        "align-items:center;justify-content:center;text-align:center;margin:0'>"
        "<div style='max-width:340px;padding:24px'><h2>Thank you</h2>"
        "<p>Your payment is being confirmed. Go back to the app to see your verification status.</p></div></body>"
    )


@app.get("/pay/done")
def pay_done():
    """Where the payment pages send people afterwards (Premium, ads, verification)."""
    from fastapi.responses import HTMLResponse
    return HTMLResponse(
        "<!doctype html><meta name=viewport content='width=device-width,initial-scale=1'>"
        "<title>Payment</title>"
        "<body style='font-family:system-ui;background:#0b0b14;color:#fff;display:flex;min-height:100vh;"
        "align-items:center;justify-content:center;text-align:center;margin:0'>"
        "<div style='max-width:340px;padding:24px'><h2>Thank you</h2>"
        "<p>We are confirming your payment. Go back to the app: it updates by itself in a moment.</p></div></body>"
    )


_CONSOLE_DIR = FRONTEND_DIR / "console"
_CONSOLE_HEADERS = {
    "Cache-Control": "no-store",
    "X-Frame-Options": "DENY",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "X-Robots-Tag": "noindex, nofollow",
    "Content-Security-Policy": "default-src 'self'; img-src 'self' blob: data:; media-src 'self' blob:; "
                               "style-src 'self' 'unsafe-inline'; script-src 'self'; connect-src 'self'; frame-ancestors 'none'",
}


@app.get("/console", include_in_schema=False)
def console_page():
    return FileResponse(_CONSOLE_DIR / "index.html", headers=_CONSOLE_HEADERS)


@app.get("/console/app.js", include_in_schema=False)
def console_js():
    return FileResponse(_CONSOLE_DIR / "app.js", media_type="application/javascript", headers=_CONSOLE_HEADERS)
