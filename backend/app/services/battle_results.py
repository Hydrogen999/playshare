"""Finished games between picked players, read from the game records the server itself wrote."""
from app.models.battle import BattlePick
from app.models.match import Match
from app.models.word import WordMatch


def results(db, battle, names):
    since = {p.user_id: p.at for p in db.query(BattlePick).filter(BattlePick.battle_id == battle.id)}
    if len(since) < 2:
        return []
    ids, word = list(since), "word" in battle.game.lower()
    model = WordMatch if word else Match
    a, b = (model.player1_id, model.player2_id) if word else (model.player_a, model.player_b)
    q = db.query(model).filter(a.in_(ids), b.in_(ids), model.finished_at.isnot(None), model.created_at >= min(since.values()))
    if not word:
        q = q.filter(model.game_slug == "chess")
    out = []
    for m in q.order_by(model.finished_at.desc()).limit(50):
        p1, p2 = (m.player1_id, m.player2_id) if word else (m.player_a, m.player_b)
        if m.created_at < max(since[p1], since[p2]):      # played before both were picked
            continue
        won = f"@{names.get(m.winner_id, '?')} won" if m.winner_id else "draw or no winner"
        out.append(f"@{names.get(p1, '?')} v @{names.get(p2, '?')}: {won}")
    return out[:10]
