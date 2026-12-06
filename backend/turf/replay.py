"""Rejeu d'apprentissage « walk-forward » : pour chaque course déjà courue mais jamais pronostiquée (ex: historique chargé par
backfill), on refait le pronostic avec les connaissances de l'époque (aucune fuite), on le compare à l'arrivée et on applique
la même correction que le soir. Cela donne à l'app des centaines de courses d'expérience sans attendre."""
from __future__ import annotations
import logging
from . import db, engine, feedback, config

log = logging.getLogger("turf.replay")


def replay(conn, limit=None, since=None):
    sql = """SELECT race_id FROM races r WHERE status='SETTLED' AND NOT EXISTS (SELECT 1 FROM predictions p WHERE p.race_id=r.race_id)
             AND EXISTS (SELECT 1 FROM runners x WHERE x.race_id=r.race_id AND x.finish_pos=1)"""
    args = []
    if since:
        sql += " AND date>=?"; args.append(since)
    sql += " ORDER BY date, race_id" + (f" LIMIT {int(limit)}" if limit else "")
    ids = [r["race_id"] for r in db.rows(conn, sql, args)]
    done = 0
    for i, rid in enumerate(ids, 1):
        try:
            if engine.analyse_race(conn, rid, store=True, use_gbm=False, mask_odds=True) is None:
                continue
            if (feedback.settle_race(conn, rid) or {}).get("scored"):
                done += 1
        except Exception as e:                      # une course illisible n'arrête pas le rejeu
            log.warning("rejeu %s ignoré: %s", rid, e)
        if i % 200 == 0:
            conn.commit(); log.info("rejeu %d/%d", i, len(ids))
    conn.commit()
    out = {"candidates": len(ids), "replayed": done, "temperature": {}, "guard": []}
    for d in config.DISCIPLINES:
        out["temperature"][d] = feedback.recalibrate_temperature(conn, d)
        out["guard"].append(feedback.guard_weights(conn, d))
    return out
