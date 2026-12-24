"""Cotes ZEturf des courses hors PMU, relevées sur les pages publiques « Évolution des cotes » de Canalturf.

AFFICHAGE SEUL : ces cotes vont dans une table à part (`ze_odds`), jamais dans `runners.odds`. Le moteur ne les voit donc pas et aucun
pronostic, classement ou étiquette n'en dépend. Chaque relevé est gardé avec son heure, pour mesurer plus tard ce qu'elles vaudraient.

Pourquoi pas ZEturf : leurs cotes passent par /api/, interdit aux robots par leur robots.txt. Canalturf (robots.txt sans interdiction pour nous)
les affiche, mises à jour environ toutes les 15 minutes avant le départ. Lecture légère : la page du jour, puis uniquement les courses hors PMU
qui partent bientôt, avec pauses ; on s'arrête net au premier refus du site. La source est citée dans l'application."""
from __future__ import annotations
import datetime as dt, html, json, logging, re, time, unicodedata
from zoneinfo import ZoneInfo
import requests
from .. import db

log = logging.getLogger("turf.canalturf")
BASE = "https://www.canalturf.com/"
UA = "turf-ia/1.0 (outil personnel non commercial)"
PAUSE, MAX_PAGES = 2.0, 25
AHEAD_H, AHEAD_EVENING_H = 3, 8                  # courses partant dans les 3 h ; dès 20 h (derniers relevés du jour) : toute la nuit
MIN_MARKET = 0.9                                 # somme des 1/cote : ~1,2 pour un vrai marché ; ~0 quand tout est à 300 (aucune mise)
PARIS = ZoneInfo("Europe/Paris")


def _norm(s):
    return re.sub(r"[^A-Z0-9]", "", unicodedata.normalize("NFD", (s or "").upper()))


def ensure(conn):
    conn.execute("CREATE TABLE IF NOT EXISTS ze_odds (race_id TEXT, taken_at TEXT, odds_json TEXT, PRIMARY KEY (race_id, taken_at))")


def parse_day(page, date_iso):
    """{(réunion, course): chemin de la page des cotes} d'après la liste des courses du jour."""
    out = {}
    for part in re.split(r"(?=Réunion \d+ - )", page or "")[1:]:
        r = int(re.match(r"Réunion (\d+) - ", part).group(1))
        for path, c in re.findall(rf'href="[^"]*?/pronostics-PMU/({date_iso}/[^"/]+/\d+_[^"]+?\.html)"[^>]*>.{{0,120}}?badge-primary">(\d+)<', part, re.S):
            out[(r, int(c))] = "cotes/" + path
    return out


def parse_odds(page):
    """{numéro: (nom, cote ZEturf)}"""
    out = {}
    for num, name, body in re.findall(r'badge-primary">(\d+)</span><strong>([^<]*)</strong></p><p>(.*?)</p>', page or "", re.S):
        m = re.search(r"ZEturf\s*:\s*(\d+(?:\.\d+)?)", re.sub(r"<[^>]+>", " ", body))
        if m and float(m.group(1)) >= 1:
            out[int(num)] = (html.unescape(name).strip(), float(m.group(1)))
    return out


def match(odds, names):
    """Cotes gardées seulement si numéro ET nom concordent avec nos partants (80 % au moins) et si le marché est ouvert. Sinon {}."""
    ok = {n: o for n, (nm, o) in odds.items() if n in names and _norm(nm) == _norm(names[n])}
    if len(names) < 2 or len(ok) < 0.8 * len(names) or sum(1 / o for o in ok.values()) < MIN_MARKET:
        return {}
    return ok


def refresh(conn, now=None, session=None, pause=PAUSE):
    """Relève les cotes des courses hors PMU (et des courses PMU sans aucune cote PMU) du jour qui partent bientôt."""
    now = now or dt.datetime.now(dt.timezone.utc)
    ensure(conn)
    paris = now.astimezone(PARIS)
    t0 = int(now.timestamp() * 1000)
    t1 = t0 + (AHEAD_EVENING_H if paris.hour >= 20 else AHEAD_H) * 3600 * 1000
    day = paris.date().isoformat()
    todo = db.rows(conn, """SELECT race_id, reunion, course FROM races r WHERE date=? AND start_ts>? AND start_ts<=?
                   AND (source='ZETURF' OR NOT EXISTS(SELECT 1 FROM runners x WHERE x.race_id=r.race_id AND x.odds>1)) ORDER BY start_ts""",
                   (day, t0, t1))
    if not todo:
        return {"ze_odds": 0, "wanted": 0}
    s = session or requests.Session()
    s.headers["User-Agent"] = UA

    def get(path):
        r = s.get(BASE + path, timeout=25)
        r.raise_for_status()                     # refus du site (403, 429…) : l'exception arrête tout le relevé
        time.sleep(pause)
        return r.text
    links = parse_day(get("courses_liste_pronostics.php"), day)
    done = closed = 0
    for x in todo[:MAX_PAGES]:
        path = links.get((x["reunion"], x["course"]))
        if not path:
            continue
        names = {r["num"]: r["name"] for r in db.rows(conn, "SELECT num, name FROM runners WHERE race_id=? AND status='PARTANT'", (x["race_id"],))}
        ok = match(parse_odds(get(path)), names)
        if not ok:
            closed += 1
            continue
        conn.execute("INSERT OR REPLACE INTO ze_odds VALUES (?,?,?)",
                     (x["race_id"], now.isoformat(timespec="seconds"), json.dumps({str(n): o for n, o in sorted(ok.items())})))
        conn.commit()
        done += 1
    return {"ze_odds": done, "wanted": len(todo), "no_market": closed}


def latest(conn, race_id):
    """Dernier relevé d'une course, ou None : {"at": heure UTC, "odds": {numéro: cote}}."""
    try:
        r = conn.execute("SELECT taken_at, odds_json FROM ze_odds WHERE race_id=? ORDER BY taken_at DESC LIMIT 1", (race_id,)).fetchone()
    except Exception:                            # table pas encore créée
        return None
    return {"at": r[0], "odds": json.loads(r[1])} if r else None
