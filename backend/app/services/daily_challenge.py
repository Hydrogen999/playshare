"""Today's challenge, and the 6:00 PM (Nigeria) reminder."""
import asyncio
from datetime import datetime, timedelta, timezone

from sqlalchemy.exc import IntegrityError

from app.database import SessionLocal
from app.models.engagement import ChallengeSent
from app.models.ops import Challenge
from app.models.push import DeviceToken
from app.services import fcm

LAGOS = timezone(timedelta(hours=1))     # Nigeria has no daylight saving
SEND_HOUR = 18

THEMES = [
    ("Show your dance move", "DanceMove"), ("Cook something", "CookIt"), ("Your best football skill", "SkillShow"),
    ("Outfit of the day", "OutfitToday"), ("Make us laugh", "MakeUsLaugh"), ("Show your city", "MyCity"),
    ("Sing one line", "SingOne"), ("Something you made", "IMadeThis"), ("Your pet or favourite animal", "AnimalTime"),
    ("A tip everyone should know", "QuickTip"),
]


def current(db, when=None):
    """(title, tag, entries_start, from_admin). Your admin challenge wins over the built-in themes."""
    now = when or datetime.now(timezone.utc)
    official = (db.query(Challenge).filter(Challenge.active.is_(True), Challenge.starts_at <= now, Challenge.ends_at > now)
                .order_by(Challenge.ends_at).first())
    if official:
        return official.title, official.hashtag, official.starts_at, True
    title, tag = THEMES[now.date().toordinal() % len(THEMES)]
    return title, tag, now.replace(hour=0, minute=0, second=0, microsecond=0), False


def send_today() -> bool:
    """Sends once per Nigeria day. Returns False if already sent or push isn't set up."""
    if not fcm.enabled():
        return False
    day = datetime.now(LAGOS).date().isoformat()
    with SessionLocal() as db:
        db.add(ChallengeSent(day=day, phones=0))
        try:
            db.commit()               # claim the day first, so two servers can't both send
        except IntegrityError:
            return False
        title, tag, _, _ = current(db)
        users = [u for (u,) in db.query(DeviceToken.user_id).distinct()]
    sent = 0
    for uid in users:
        try:
            sent += fcm.send_to_user(uid, {"type": "challenge"}, title="Today's challenge is live",
                                     body=f"{title}. Post with #{tag}")
        except Exception:             # one bad phone must not stop everyone else
            continue
    with SessionLocal() as db:
        db.get(ChallengeSent, day).phones = sent
        db.commit()
    return True


async def loop():
    while True:
        # A late start (server was asleep) still sends, but never after 9 PM.
        if SEND_HOUR <= datetime.now(LAGOS).hour < 21:
            try:
                await asyncio.to_thread(send_today)
            except Exception as e:
                print("[challenge] reminder failed:", e)
        await asyncio.sleep(60)
