"""Makes "For you" personal: what someone likes, saves and reposts lifts similar videos."""
from collections import Counter
from datetime import datetime, timedelta, timezone

from app.models.engagement import ReelWatch
from app.models.reel_meta import ReelMeta
from app.models.reel_social import ReelRepost, ReelSaved
from app.models.reels import Reel, ReelLike, ReelView, UserFollow


def ranked(db, viewer_id: str, rows: list, base_score) -> list:
    """Sorts candidate videos for one person. base_score(reel) is the popularity and freshness score."""
    # Stronger signals count more: saving or reposting says more than a like.
    signals = Counter()
    settled = datetime.now(timezone.utc) - timedelta(hours=1)
    for model, weight in ((ReelLike, 1), (ReelRepost, 3), (ReelSaved, 3)):
        q = db.query(model.reel_id).filter(model.user_id == viewer_id)
        if hasattr(model, "created_at"):     # don't reshuffle pages while someone is scrolling
            q = q.filter(model.created_at < settled)
        for (reel_id,) in q.limit(300):
            signals[reel_id] += weight

    # Watch time: finishing counts, replaying counts more, skipping counts against.
    skipped = []
    q = db.query(ReelWatch.reel_id, ReelWatch.ratio).filter(
        ReelWatch.user_id == viewer_id, ReelWatch.created_at < settled)
    for reel_id, ratio in q.order_by(ReelWatch.created_at.desc()).limit(300):
        if ratio >= 1.6:
            signals[reel_id] += 2
        elif ratio >= 0.8:
            signals[reel_id] += 1
        elif ratio < 0.2:
            skipped.append(reel_id)
    disliked = Counter(t for (t,) in db.query(ReelMeta.category).filter(ReelMeta.reel_id.in_(skipped)) if t)

    creators, topics = Counter(), Counter()
    if signals:
        for reel_id, owner in db.query(Reel.id, Reel.user_id).filter(Reel.id.in_(list(signals))):
            creators[owner] += signals[reel_id]
        for reel_id, topic in db.query(ReelMeta.reel_id, ReelMeta.category).filter(ReelMeta.reel_id.in_(list(signals))):
            if topic:
                topics[topic] += signals[reel_id]

    ids = [r.id for r in rows]
    meta = dict(db.query(ReelMeta.reel_id, ReelMeta.category).filter(ReelMeta.reel_id.in_(ids)))
    seen = {i for (i,) in db.query(ReelView.reel_id).filter(
        ReelView.viewer_id == viewer_id, ReelView.reel_id.in_(ids), ReelView.created_at < settled)}
    follows = {f for (f,) in db.query(UserFollow.following_id).filter(UserFollow.follower_id == viewer_id)}
    total = sum(topics.values()) or 1

    def liking(r):
        return (min(creators[r.user_id], 6) * 0.3
                + 2.0 * topics.get(meta.get(r.id), 0) / total
                + (0.5 if r.user_id in follows else 0))

    def final(r):
        topic = meta.get(r.id)
        # A topic they mostly skip sinks, but never disappears.
        bored = 0.6 if disliked[topic] >= 3 and disliked[topic] > topics[topic] else 1
        return base_score(r) * (1 + liking(r)) * bored * (0.2 if r.id in seen else 1)

    best = sorted(rows, key=final, reverse=True)
    # Keep discovery alive: every 5th video is something outside their usual taste.
    fresh = [r for r in best if liking(r) == 0 and r.id not in seen]
    if not signals or not fresh:
        return best
    picks = {r.id for r in fresh[:40]}
    out = [r for r in best if r.id not in picks]
    for n, r in enumerate(fresh[:40]):
        out.insert(min(4 + n * 5, len(out)), r)
    return out
