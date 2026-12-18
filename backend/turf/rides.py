"""Table `rides` : une ligne par partant et par course PASSÉE (jockey/driver, entraîneur, résultat), collectée au PMU.

Base SÉPARÉE (rides.sqlite) : elle ne touche ni la base de production ni les pronostics. Sert à calculer, plus tard, des statistiques
jockey / entraîneur / associations sur plusieurs années, avec uniquement des courses ANTÉRIEURES à la course étudiée.

Résultat d'un partant (colonnes `status`, `place`, `code`) :
  status NON_PARTANT                  -> n'a pas couru : jamais compté dans un taux
  status PARTANT, place 1             -> vainqueur ; place 2..n -> classé
  status PARTANT, place NULL, code OK -> non classé (a fini hors des places données par le PMU)
  status PARTANT, code DQ/ARRET/TOMBE -> disqualifié / arrêté / tombé (a couru, n'est pas dans les places)
"""
from __future__ import annotations
import datetime as dt, logging, os, pathlib, sqlite3, time
from concurrent.futures import ThreadPoolExecutor

log = logging.getLogger("turf.rides")
DDL = """
CREATE TABLE IF NOT EXISTS rides(
  date TEXT NOT NULL, reunion INTEGER NOT NULL, course INTEGER NOT NULL, num INTEGER NOT NULL,
  hippodrome TEXT, discipline TEXT, distance INTEGER, horse_key TEXT, name TEXT,
  jockey TEXT, trainer TEXT, status TEXT, place INTEGER, code TEXT, n_partants INTEGER,
  PRIMARY KEY(date, reunion, course, num));
CREATE TABLE IF NOT EXISTS rides_races(
  date TEXT NOT NULL, reunion INTEGER NOT NULL, course INTEGER NOT NULL, hippodrome TEXT, discipline TEXT, distance INTEGER,
  name TEXT, statut TEXT, n_declares INTEGER, n_partants INTEGER, n_places INTEGER,
  PRIMARY KEY(date, reunion, course));
CREATE TABLE IF NOT EXISTS rides_days(date TEXT PRIMARY KEY, courses INTEGER, rides INTEGER, errors INTEGER, collected_at TEXT, attempts INTEGER DEFAULT 0);
CREATE INDEX IF NOT EXISTS ix_rides_jockey ON rides(jockey, date);
CREATE INDEX IF NOT EXISTS ix_rides_trainer ON rides(trainer, date);
CREATE INDEX IF NOT EXISTS ix_rides_horse ON rides(horse_key, date);
"""


def connect(path=None):
    path = pathlib.Path(path or os.environ.get("TURF_RIDES_DB") or "data/rides.sqlite")
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.executescript(DDL)
    return conn


def _course_rows(pmu, base, race):
    js = pmu.get_json(f"{base}/R{race['reunion']}/C{race['course']}/participants")
    return pmu.parse_participants(js, race)


def collect_day(conn, date_iso, pmu=None, workers=4):
    """Collecte les courses d'un jour passé. Retourne (nb courses, nb lignes, nb erreurs). Idempotent (REPLACE)."""
    if pmu is None:
        from .collect import pmu
    base = f"/programme/{pmu._ddmmyyyy(date_iso)}"
    races = pmu.parse_programme(pmu.get_json(base), date_iso)
    n_rides = n_err = 0
    with ThreadPoolExecutor(max_workers=workers) as ex:
        futs = [(r, ex.submit(_course_rows, pmu, base, r)) for r in races]
        for r, f in futs:
            try:
                rows = f.result()
            except Exception as e:                                  # une course en erreur ne perd pas le jour
                n_err += 1
                log.warning("rides %s R%s C%s : %s", date_iso, r["reunion"], r["course"], e)
                continue
            partants = [x for x in rows if x["status"] == "PARTANT"]
            conn.execute("INSERT OR REPLACE INTO rides_races VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                         (date_iso, r["reunion"], r["course"], r["hippodrome"], r["discipline"], r["distance"], r.get("name"),
                          r.get("_statut"), r.get("nb_runners"), len(partants), sum(1 for x in partants if x["finish_pos"])))
            for x in rows:
                conn.execute("INSERT OR REPLACE INTO rides VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                             (date_iso, r["reunion"], r["course"], x["num"], r["hippodrome"], r["discipline"], r["distance"],
                              x["horse_key"], x["name"], x.get("jockey"), x.get("trainer"), x["status"], x["finish_pos"],
                              x["finish_code"], len(partants)))
                n_rides += 1
    _mark_day(conn, date_iso, len(races), n_rides, n_err)
    return len(races), n_rides, n_err


def _mark_day(conn, date_iso, courses, rides, errors):
    prev = conn.execute("SELECT attempts FROM rides_days WHERE date=?", (date_iso,)).fetchone()
    conn.execute("INSERT OR REPLACE INTO rides_days(date,courses,rides,errors,collected_at,attempts) VALUES(?,?,?,?,?,?)",
                 (date_iso, courses, rides, errors, dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"), (prev[0] or 0) + 1 if prev else 1))
    conn.commit()


MAX_ATTEMPTS = 3          # un jour qui échoue (réponse vide du PMU…) est retenté, puis abandonné : il ne bloque jamais la collecte


def _pending(conn, end, days):
    state = {r[0]: (r[1], r[2]) for r in conn.execute("SELECT date, errors, attempts FROM rides_days")}
    out = []
    for i in range(days):
        d = (end - dt.timedelta(days=i)).isoformat()
        e = state.get(d)
        if e is None or (e[0] > 0 and (e[1] or 0) < MAX_ATTEMPTS):
            out.append(d)
    return out


def run(conn, end_date, days, minutes, pmu=None):
    """Remonte le temps depuis `end_date` sur `days` jours, jour par jour, dans la limite de `minutes`. Reprend là où il s'est arrêté
    (les jours déjà collectés sans erreur sont sautés). Retourne le nombre de jours restants à collecter."""
    t0 = time.time()
    end = dt.date.fromisoformat(end_date)
    for d in _pending(conn, end, days):
        if time.time() - t0 > minutes * 60:
            break
        try:
            res = collect_day(conn, d, pmu=pmu)
            log.info("rides %s : %s courses, %s lignes, %s erreurs", d, *res)
        except Exception as e:                                      # jour entier en erreur : noté, la collecte continue
            log.warning("rides %s : jour en erreur : %s", d, e)
            _mark_day(conn, d, 0, 0, 1)
    return len(_pending(conn, end, days))
