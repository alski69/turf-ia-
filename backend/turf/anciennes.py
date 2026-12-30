"""Lignes : courses passées des partants des réunions hors PMU (ZEturf), déjà relevées dans la base horspmu.

Ajout TEMPORAIRE, le temps de publier : les lignes sont posées dans l'historique puis retirées, la base de production ne garde rien.
Aucune course n'est ajoutée si l'un de ses partants a déjà une course chez nous à un jour près (jamais de doublon)."""
from __future__ import annotations
import contextlib, datetime as dt, logging, os, sqlite3
from pathlib import Path

log = logging.getLogger("turf.anciennes")
PREFIXE = "ZR|"


def _retirer(conn):
    conn.execute("DELETE FROM hist_results WHERE hist_id LIKE 'ZR|%'")
    conn.execute("DELETE FROM hist_races WHERE hist_id LIKE 'ZR|%'")
    conn.commit()


def _ajouter(conn, z, date_iso):
    cles = [r[0] for r in conn.execute("""SELECT DISTINCT x.horse_key FROM runners x JOIN races r USING(race_id)
        WHERE r.date=? AND r.source='ZETURF' AND x.status='PARTANT'""", (date_iso,)) if r[0]]
    courses = {}
    for k in cles:
        for d, hippo, n, disc, dist in z.execute("SELECT date, hippo, course, discipline, distance FROM zrides WHERE horse_key=? AND date<?",
                                                 (k, date_iso)):
            courses[(d, hippo, n)] = (disc, dist)
    ajoutees = 0
    for (d, hippo, n), (disc, dist) in sorted(courses.items()):
        partants = z.execute("SELECT horse_key, place FROM zrides WHERE date=? AND hippo=? AND course=?", (d, hippo, n)).fetchall()
        jour = dt.date.fromisoformat(d)
        autour = [(jour + dt.timedelta(days=i)).isoformat() for i in (-1, 0, 1)]
        q = ",".join("?" * len(partants))
        if conn.execute(f"""SELECT 1 FROM hist_results x JOIN hist_races h USING(hist_id)
                WHERE x.horse_key IN ({q}) AND h.date IN (?,?,?) AND h.hist_id NOT LIKE 'ZR|%' LIMIT 1""",
                        [p[0] for p in partants] + autour).fetchone():
            continue
        hid = f"{PREFIXE}{d}|{hippo}|{n}"
        conn.execute("INSERT OR IGNORE INTO hist_races(hist_id,date,hippodrome,discipline,distance,field_size) VALUES(?,?,?,?,?,?)",
                     (hid, d, hippo, disc, dist, len(partants)))
        conn.executemany("INSERT OR IGNORE INTO hist_results(hist_id,horse_key,place,code) VALUES(?,?,?,'OK')",
                         [(hid, k, p) for k, p in partants])
        ajoutees += 1
    conn.commit()
    return ajoutees


@contextlib.contextmanager
def le_temps_de_publier(conn, date_iso):
    chemin = os.environ.get("TURF_HORSPMU")
    _retirer(conn)                                        # reste d'une exécution interrompue
    if chemin and Path(chemin).exists():
        try:
            z = sqlite3.connect(f"file:{chemin}?mode=ro", uri=True)
            try:
                log.info("courses ZEturf ajoutées aux lignes du %s : %s", date_iso, _ajouter(conn, z, date_iso))
            finally:
                z.close()
        except Exception as e:                            # jamais bloquant : sans ces courses, on publie comme avant
            log.warning("courses ZEturf non ajoutées : %s", e)
            _retirer(conn)
    try:
        yield
    finally:
        _retirer(conn)
