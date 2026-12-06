"""Export JSON statique consommé par la PWA (hébergée gratuitement sur GitHub Pages)."""
from __future__ import annotations
import json, pathlib, datetime as dt
from . import db, engine, config


def _write(path: pathlib.Path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, ensure_ascii=False, separators=(",", ":")))


def export_day(conn, date_iso, out=None, predict=True):
    out = pathlib.Path(out or config.EXPORT_DIR)
    ids = db.rows(conn, "SELECT race_id FROM races WHERE date=? ORDER BY reunion, course", (date_iso,))
    summary = []
    for r in ids:
        rid = r["race_id"]
        n = conn.execute("SELECT COUNT(*) FROM runners WHERE race_id=? AND status='PARTANT'", (rid,)).fetchone()[0]
        if n < 3:
            continue
        status = conn.execute("SELECT status FROM races WHERE race_id=?", (rid,)).fetchone()[0]
        # on ne réécrit jamais un pronostic déjà réglé (il sert à l'auto-évaluation)
        res = engine.analyse_race(conn, rid, store=predict and status != "SETTLED")
        if res is None:
            continue
        race = res["race"]
        actual = {x["num"]: x["finish_pos"] for x in db.rows(conn, "SELECT num, finish_pos FROM runners WHERE race_id=?", (rid,))}
        pm = {x["num"]: x["tags"] for x in db.rows(conn, "SELECT num, tags FROM post_mortem WHERE race_id=?", (rid,))}
        for d in res["runners"]:
            d["finish_pos"] = actual.get(d["num"]); d["post_mortem"] = pm.get(d["num"])
            d.pop("z", None)
        meta = {k: race[k] for k in ("race_id", "date", "reunion", "course", "hippodrome", "name", "discipline", "distance",
                                    "track_type", "going", "corde", "start_mode", "prize", "start_ts", "status")}
        meta["weather"] = json.loads(race["weather_json"]) if race.get("weather_json") else None
        _write(out / "races" / f"{rid}.json", {**meta, "runners": res["runners"], "lines": res["lines"], "model": res["model"]})
        top = res["runners"][:3]
        summary.append({**meta, "n": n, "picks": [{"num": t["num"], "name": t["name"], "role": t["role"],
                         "confidence": round(t["confidence"], 1)} for t in top],
                        "winner": next((d["num"] for d in res["runners"] if d["finish_pos"] == 1), None)})
    _write(out / "index.json", {"date": date_iso, "generated": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
                                "races": summary})
    return len(summary)


def export_stats(conn, out=None):
    out = pathlib.Path(out or config.EXPORT_DIR)
    per = {}
    for disc in config.DISCIPLINES:
        m = db.rows(conn, "SELECT * FROM race_metrics WHERE discipline=? ORDER BY date DESC LIMIT 300", (disc,))
        if not m:
            continue
        n = len(m)
        per[disc] = {"races": n,
                     "winner_is_top1": round(sum(x["winner_rank"] == 1 for x in m) / n, 3),
                     "winner_in_top3": round(sum(x["winner_rank"] <= 3 for x in m) / n, 3),
                     "avg_winner_rank": round(sum(x["winner_rank"] for x in m) / n, 2),
                     "avg_top3_hits": round(sum(x["top3_hits"] for x in m) / n, 2),
                     "logloss": round(sum(x["logloss"] for x in m) / n, 3),
                     "updates": db.get_state(conn, disc, "n_updates", 0),
                     "temperature": db.get_state(conn, disc, "temperature", engine.DEFAULT_T),
                     "gbm_alpha": db.get_state(conn, disc, "gbm_alpha", 0.0)}
    cal = db.rows(conn, """SELECT CAST(MIN(confidence,79.9)/10 AS INT)*10 AS bin, COUNT(*) n,
        AVG(CASE WHEN r.finish_pos<=3 THEN 1.0 ELSE 0 END) AS hit FROM predictions p
        JOIN runners r USING(race_id,num) WHERE r.finish_pos IS NOT NULL GROUP BY bin ORDER BY bin""")
    tags = db.rows(conn, """SELECT tags, COUNT(*) n FROM post_mortem WHERE tags<>'' GROUP BY tags ORDER BY n DESC LIMIT 12""")
    from . import report
    _write(out / "learning.json", report.build(conn))
    _write(out / "stats.json", {"per_discipline": per, "calibration": cal, "error_causes": tags})
