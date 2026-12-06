"""Réparations ponctuelles : dates d'historique décalées, remise à zéro de l'apprentissage contaminé."""
from __future__ import annotations
import pathlib
from datetime import date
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
            conn.execute("""INSERT OR IGNORE INTO hist_results(hist_id,horse_key,place,code,weight,rk,margin,name)
                            SELECT ?, horse_key, place, code, weight, rk, margin, name FROM hist_results WHERE hist_id=?""", (new_id, p["old"]))
            conn.execute("DELETE FROM hist_results WHERE hist_id=?", (p["old"],))
            conn.execute("DELETE FROM hist_races WHERE hist_id=?", (p["old"],))
            merged += 1
        else:
            conn.execute("UPDATE hist_results SET hist_id=? WHERE hist_id=?", (new_id, p["old"]))
            conn.execute("UPDATE hist_races SET hist_id=?, date=? WHERE hist_id=?", (new_id, p["new_date"], p["old"]))
            fixed += 1
    conn.commit()
    return {"candidates": len(pairs), "redated": fixed, "merged": merged}


def merge_duplicate_hist(conn):
    """Fusionne les doublons d'historique : même nom + distance, dates à 0/1 jour, au moins 3 chevaux (ou 60 %) en commun.
    On garde la date la plus récente (le décalage UTC rendait l'autre trop ancienne) et on complète les champs manquants."""
    from collections import defaultdict
    groups = defaultdict(list)
    for h in db.rows(conn, "SELECT hist_id, date, name, distance FROM hist_races WHERE name IS NOT NULL"):
        groups[(h["name"], h["distance"])].append(h)
    merged = 0
    for g in groups.values():
        if len(g) < 2:
            continue
        g.sort(key=lambda h: (h["date"], h["hist_id"]))
        gone = set()
        for i, a in enumerate(g):
            for b in g[i + 1:]:
                if a["hist_id"] in gone or b["hist_id"] in gone or a["hist_id"] == b["hist_id"]:
                    continue
                if (date.fromisoformat(b["date"]) - date.fromisoformat(a["date"])).days > 1:
                    continue
                ka = {r[0] for r in conn.execute("SELECT horse_key FROM hist_results WHERE hist_id=?", (a["hist_id"],))}
                kb = {r[0] for r in conn.execute("SELECT horse_key FROM hist_results WHERE hist_id=?", (b["hist_id"],))}
                common = len(ka & kb)
                if common < min(3, len(ka), len(kb)) or common < 0.6 * min(len(ka), len(kb)):
                    continue
                for col in ("margin", "rk", "weight", "place", "name"):          # complète b avec ce que a sait
                    conn.execute(f"""UPDATE hist_results SET {col}=COALESCE({col}, (SELECT o.{col} FROM hist_results o
                                     WHERE o.hist_id=? AND o.horse_key=hist_results.horse_key)) WHERE hist_id=?""", (a["hist_id"], b["hist_id"]))
                conn.execute("""INSERT OR IGNORE INTO hist_results(hist_id,horse_key,place,code,weight,rk,margin,name)
                                SELECT ?, horse_key, place, code, weight, rk, margin, name FROM hist_results WHERE hist_id=?""", (b["hist_id"], a["hist_id"]))
                conn.execute("DELETE FROM hist_results WHERE hist_id=?", (a["hist_id"],))
                conn.execute("DELETE FROM hist_races WHERE hist_id=?", (a["hist_id"],))
                gone.add(a["hist_id"]); merged += 1
    conn.commit()
    return {"merged_duplicates": merged}


def reset_learning(conn):
    """Efface tout ce qui a été appris/évalué (pronostics, post-mortem, métriques, poids, modèles) pour repartir propre."""
    for t in ("predictions", "post_mortem", "race_metrics", "model_state"):
        conn.execute(f"DELETE FROM {t}")
    conn.commit()
    for f in pathlib.Path(engine.MODEL_DIR).glob("*.pkl.gz"):
        f.unlink()
    engine._cache.clear()
