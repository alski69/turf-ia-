"""Instantané des cotes à environ T-30 min : pour MESURER (backtest) le marché au moment utile. Ne fige rien à l'affichage.
Lancé à chaque rafraîchissement horaire des cotes : pour chaque course qui part dans les 90 prochaines minutes, on garde la photo
la plus proche de 30 min avant le départ (les photos plus éloignées sont remplacées par les plus proches)."""
from __future__ import annotations
import datetime as dt
from . import db

TARGET, WINDOW = 30.0, 90.0


def take(conn, now=None):
    now = now or dt.datetime.now(dt.timezone.utc)
    now_ms = now.timestamp() * 1000
    n = 0
    races = db.rows(conn, "SELECT race_id, start_ts FROM races WHERE status='SCHEDULED' AND start_ts BETWEEN ? AND ?",
                    (now_ms, now_ms + WINDOW * 60000))
    for r in races:
        mins = (r["start_ts"] - now_ms) / 60000.0
        runners = db.rows(conn, "SELECT num, odds FROM runners WHERE race_id=? AND status='PARTANT'", (r["race_id"],))
        if len(runners) < 4 or not all(x["odds"] for x in runners):
            continue                                       # lot incomplet : pas de photo exploitable
        old = conn.execute("SELECT minutes_before FROM odds_snapshot WHERE race_id=? LIMIT 1", (r["race_id"],)).fetchone()
        if old and abs(old["minutes_before"] - TARGET) <= abs(mins - TARGET):
            continue                                       # on garde la photo la plus proche de T-30
        conn.execute("DELETE FROM odds_snapshot WHERE race_id=?", (r["race_id"],))
        conn.executemany("INSERT INTO odds_snapshot VALUES (?,?,?,?,?)",
                         [(r["race_id"], x["num"], x["odds"], round(mins, 1), now.isoformat(timespec="seconds")) for x in runners])
        n += 1
    conn.commit()
    return {"snapshots": n}
