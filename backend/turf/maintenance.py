"""Réparations ponctuelles : dates d'historique décalées, remise à zéro de l'apprentissage contaminé."""
from __future__ import annotations
import pathlib
from . import db, config, engine, feedback


def fix_hist_dates(conn):
    """Recale sur la vraie date les courses d'historique datées la veille (bug UTC), en fusionnant sans doublon.
    Appariement par (nom, hippodrome, distance) avec une de NOS courses réglées, à ±1 jour."""
    pairs = db.rows(conn, """SELECT h.hist_id old, r.date new_date, h.hippodrome, h.distance, h.name
        FROM hist_races h JOIN races r ON r.name=h.name AND upper(r.hippodrome)=h.hippodrome AND r.distance=h.distance
        WHERE r.status='SETTLED' AND h.date<>r.date AND ABS(julianday(r.date)-julianday(h.date))<=1""")
    fixed = merged = 0
    for p in pairs:
        new_id = f"{p['new_date']}|{p['hippodrome']}|{p['distance']}|{p['name']}"
        if new_id == p["old"]:
            continue
        if conn.execute("SELECT 1 FROM hist_races WHERE hist_id=?", (new_id,)).fetchone():
            conn.execute("""INSERT OR IGNORE INTO hist_results SELECT ?, horse_key, place, code, weight, rk, margin
                            FROM hist_results WHERE hist_id=?""", (new_id, p["old"]))
            conn.execute("DELETE FROM hist_results WHERE hist_id=?", (p["old"],))
            conn.execute("DELETE FROM hist_races WHERE hist_id=?", (p["old"],))
            merged += 1
        else:
            conn.execute("UPDATE hist_results SET hist_id=? WHERE hist_id=?", (new_id, p["old"]))
            conn.execute("UPDATE hist_races SET hist_id=?, date=? WHERE hist_id=?", (new_id, p["new_date"], p["old"]))
            fixed += 1
    conn.commit()
    return {"candidates": len(pairs), "redated": fixed, "merged": merged}


def reset_learning(conn):
    """Efface tout ce qui a été appris/évalué (pronostics, post-mortem, métriques, poids, modèles) pour repartir propre."""
    for t in ("predictions", "post_mortem", "race_metrics", "model_state"):
        conn.execute(f"DELETE FROM {t}")
    conn.commit()
    for f in pathlib.Path(engine.MODEL_DIR).glob("*.pkl.gz"):
        f.unlink()
    engine._cache.clear()
