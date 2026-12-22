"""Courses absentes du PMU (ex. des courses de Son Pardo), pour la seule case « cheval + driver sur cet hippodrome ».

Base SÉPARÉE (data/horspmu.sqlite) : ni la base de production, ni l'historique des lignes, ni les pronostics ne la lisent.
Source : les pages publiques ZEturf déjà utilisées par collect/zeturf.py (mêmes pages, même pause entre deux appels).
La collecte part d'hier et remonte le temps (3 ans) par petites tranches ; un jour déjà lu n'est pas relu."""
from __future__ import annotations
import datetime as dt, logging, os, pathlib, re, sqlite3, time, unicodedata
from . import db

log = logging.getLogger("turf.horspmu")
DEPTH = 3 * 365
MAX_ATTEMPTS = 3
DDL = """
CREATE TABLE IF NOT EXISTS zrides(date TEXT, hippo TEXT, reunion INTEGER, course INTEGER, discipline TEXT, distance INTEGER,
  horse_key TEXT, jockey TEXT, place INTEGER, shoes TEXT, PRIMARY KEY(date, hippo, course, horse_key));
CREATE INDEX IF NOT EXISTS ix_zrides_horse ON zrides(horse_key, hippo);
CREATE TABLE IF NOT EXISTS zdays(date TEXT PRIMARY KEY, done INTEGER, attempts INTEGER);
"""


def connect(path=None):
    path = pathlib.Path(path or os.environ.get("TURF_HORSPMU") or "data/horspmu.sqlite")
    path.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(path)
    c.executescript(DDL)
    return c


def _name(name):
    """(nom de famille, initiale du prénom, initiale du 2e nom) pour « J. BENNASAR R. » (PMU) comme « Bennasar Riera Jos. » (ZEturf)."""
    s = unicodedata.normalize("NFKD", str(name or "")).encode("ascii", "ignore").decode().upper()
    first, words = "", []
    for t in re.findall(r"[A-Z'-]+\.?", s):
        if t.rstrip(".") in ("MME", "MLLE"):
            continue
        if t.endswith("."):
            if not words:                       # PMU : prénom abrégé devant
                first = first or t[0]
            elif len(t) == 2:                   # « BENNASAR R. » : initiale du 2e nom, ou prénom d'une lettre chez ZEturf
                words.append(t[0])
            else:
                first = first or t[0]           # ZEturf : « Jos. » à la fin
        else:
            words.append(t)
    if not words:
        return None
    if not first and len(words) > 2 and len(words[-1]) > 1:        # « Mestre Rossello Juan » : deux noms puis le prénom en entier
        first, words = words[-1][0], words[:-1]
    second = words[1][0] if len(words) > 1 else ""
    if not first and len(words) > 1 and len(words[-1]) == 1:       # « Pocovi Mme S. » : la lettre seule est le prénom
        first, second = words[-1], (words[1][0] if len(words) > 2 else "")
    return words[0], first, second


def same_driver(a, b):
    """Même driver/jockey malgré les deux écritures. Exige le même nom ET la même initiale du prénom ; sinon non (jamais de rapprochement au doute)."""
    x, y = _name(a), _name(b)
    if not x or not y or x[0] != y[0] or not x[1] or x[1] != y[1]:
        return False
    return not (x[2] and y[2] and x[2] != y[2])


def rides_for(path, horse_key, hippo, before, jockey):
    """Courses hors PMU de ce cheval, sur cette piste, avec ce driver, avant `before` : [(date, place, ferrure)]. Base absente : liste vide."""
    if not path or not pathlib.Path(path).exists():
        return []
    c = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        rows = c.execute("SELECT date, place, shoes, jockey FROM zrides WHERE horse_key=? AND hippo=? AND date<?", (horse_key, hippo, before)).fetchall()
    finally:
        c.close()
    return [(d, p, s) for d, p, s, j in rows if same_driver(jockey, j)]


def _pmu_known(rides_conn, day):
    """Pistes que le PMU couvre parfois (les seules utiles) et courses déjà fournies par le PMU ce jour-là (inutile de les relire)."""
    tracks = {db.hippo_key(r[0]) for r in rides_conn.execute("SELECT DISTINCT hippodrome FROM rides_races") if r[0]}
    have = {(db.hippo_key(h), c) for h, c in rides_conn.execute("SELECT hippodrome, course FROM rides_races WHERE date=?", (day,))}
    return tracks, have


def collect_day(conn, rides_conn, day, get, deadline=None):
    """Lit les courses terminées d'un jour que le PMU n'a pas. Retourne (courses lues, jour complet ?)."""
    from .collect import zeturf as Z
    tracks, have = _pmu_known(rides_conn, day)
    html = get(f"/fr/resultats-et-rapports-du-jour/{day}")
    meetings = Z.parse_reunions(html, day)
    if not meetings:
        meetings = Z.parse_reunions(get(f"/fr/programmes-et-pronostics-du-jour?date={day}"), day)
    if not meetings:
        return 0, False                                  # page vide ou changée : on réessaiera, jamais « jour fait » à tort
    n, ok = 0, True
    for r, slug in sorted(meetings.items()):
        if db.hippo_key(slug) not in tracks:
            continue
        if deadline and time.time() > deadline:
            return n, False
        try:
            links = Z.parse_course_links(get(f"/fr/reunion-du-jour/{day}/R{r}-{slug}"), day, r)
        except Exception as e:
            log.warning("%s R%s : %s", day, r, e); ok = False
            continue
        for course, path in sorted(links.items()):
            if (db.hippo_key(slug), course) in have:
                continue
            try:
                parsed = Z.parse_race(get(path), day, r, course)
            except Exception as e:
                log.warning("%s R%sC%s : %s", day, r, course, e); ok = False
                continue
            if not parsed or not parsed[2]:              # sans arrivée officielle : rien à compter
                continue
            meta, runners, arrival = parsed
            pos = {num: i + 1 for i, num in enumerate(arrival)}
            conn.executemany("INSERT OR REPLACE INTO zrides VALUES(?,?,?,?,?,?,?,?,?,?)",
                             [(day, db.hippo_key(slug), r, course, meta["discipline"], meta["distance"], x["horse_key"], x["jockey"],
                               pos.get(x["num"]), x["shoes"]) for x in runners])
            n += 1
        conn.commit()
    return n, ok


def run(conn, rides_conn, minutes, end=None, get=None):
    """Part d'hier et remonte le temps dans la limite de `minutes`. Retourne {courses, jours_restants}."""
    if get is None:
        import requests
        from .collect import zeturf as Z
        s = requests.Session(); s.headers["User-Agent"] = Z.UA
        get = lambda p: Z._get(s, p)
    end = end or (dt.date.today() - dt.timedelta(days=1))
    state = {d: (done, att) for d, done, att in conn.execute("SELECT date, done, attempts FROM zdays")}
    pending = [d for d in ((end - dt.timedelta(days=i)).isoformat() for i in range(DEPTH))
               if not state.get(d, (0, 0))[0] and state.get(d, (0, 0))[1] < MAX_ATTEMPTS]
    deadline, races, read, errors = time.time() + minutes * 60, 0, 0, 0
    for d in pending:
        if time.time() > deadline or errors >= 5:        # 5 jours en erreur d'affilée : la source ne répond plus, on s'arrête
            break
        try:
            n, ok = collect_day(conn, rides_conn, d, get, deadline)
        except Exception as e:
            log.warning("%s : %s", d, e); n, ok = 0, False
        races += n
        interrupted = not ok and time.time() > deadline
        if not interrupted:
            conn.execute("INSERT OR REPLACE INTO zdays VALUES(?,?,?)", (d, int(ok), state.get(d, (0, 0))[1] + 1))
            conn.commit()
        errors = 0 if ok else errors + 1
        read += ok
    return {"courses": races, "jours_lus": read, "jours_restants": len(pending) - read}
