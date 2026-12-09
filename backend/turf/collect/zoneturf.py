"""Historique complémentaire pour les lignes directes / indirectes : fiches « performances détaillées » de Zone-Turf.

Pourquoi : les performances du PMU ne listent, pour chaque course passée, que les 5 premiers + le cheval concerné, et seulement
ses dernières sorties. Deux chevaux qui se sont croisés plus bas dans le classement (ex. 6e et 8e) n'apparaissaient donc pas
ensemble chez nous (« Aucune ligne »). La fiche Zone-Turf donne l'arrivée COMPLÈTE de chaque course passée du cheval.

Respect du site : pages publiques /programmes/… et /cheval/… uniquement (jamais /navi/, /async/, /abonnes/, interdits par leur
robots.txt), une page toutes les ~10,5 s (Crawl-delay: 10), identifiés, budget de temps par exécution, chaque cheval relu au plus
tous les 3 jours. Lecture seule : ces données ne servent qu'aux lignes ; les pronostics déjà publiés ne sont pas recalculés."""
from __future__ import annotations
import datetime as dt, logging, re, time
from zoneinfo import ZoneInfo
import requests
from bs4 import BeautifulSoup
from .. import db
from ..config import horse_key
from . import pmu

log = logging.getLogger("turf.zoneturf")
BASE = "https://www.zone-turf.fr"
UA = "turf-ia/1.0 (outil personnel non commercial)"
PAUSE = 10.5
RECHECK_DAYS = 3

_DISC = [("plat", "PLAT"), ("haies", "OBSTACLE"), ("steeple", "OBSTACLE"), ("cross", "OBSTACLE"),
         ("mont", "MONTE"), ("attel", "ATTELE")]


def _disc(txt):
    t = (txt or "").lower()
    for k, v in _DISC:
        if re.search(rf"\b{k}", t):
            return v
    return None


def _ensure(conn):
    conn.execute("CREATE TABLE IF NOT EXISTS zt_horses(horse_key TEXT PRIMARY KEY, url TEXT, fetched_at TEXT)")


def _get(session, path):
    r = session.get(BASE + path, timeout=40)
    r.raise_for_status()
    time.sleep(PAUSE)
    return r.content.decode("utf-8", errors="replace")


def parse_reunion_links(html):
    return sorted({m.group(1) for m in re.finditer(r'href="(/programmes/r\d+-[a-z0-9-]+-\d+\.html)', html or "")})


def parse_horse_links(html):
    """{horse_key: '/cheval/slug-id/'} d'après les liens de la page de réunion."""
    out = {}
    for m in re.finditer(r'<a[^>]+href="(/cheval/[a-z0-9-]+/)"[^>]*\btitle="([^"]{2,40})"', html or ""):
        out.setdefault(horse_key(BeautifulSoup(m.group(2), "html.parser").get_text()), m.group(1))
    return out


def _dist(txt):
    m = re.search(r"(\d[\d\s  ]*)\s*m\b", txt or "")
    return int(re.sub(r"\D", "", m.group(1))) if m else None


def parse_horse(html, before=None):
    """Page cheval -> [(hist_race, [hist_results])] pour les courses PASSÉES avec arrivée complète."""
    soup = BeautifulSoup(html or "", "html.parser")
    out = []
    for blk in soup.select("div.course"):
        title = blk.select_one("div.title strong")
        pres = blk.select_one("p.visible-smallDevice")
        tab = blk.find("table")
        if not (title and pres and tab):
            continue
        m = re.search(r"(\d{2})/(\d{2})/(\d{4})", title.get_text())
        if not m:
            continue
        date_iso = f"{m.group(3)}-{m.group(2)}-{m.group(1)}"
        if before and date_iso >= before:
            continue
        hippo = re.sub(r"\s*\d{2}/\d{2}/\d{4}.*", "", title.get_text()).strip().upper()
        txt = pres.get_text(" ", strip=True).replace(" ", " ")
        parts = [p.strip() for p in txt.split(" - ")]
        disc = next((d for d in (_disc(p) for p in parts) if d), None)
        name = next((p for p in parts if re.match(r"(?i)(prix|grand|critérium|criterium|course|trophée|trophee|coupe|handicap)", p)), None)
        if not name:                                   # repli : le segment juste avant la discipline
            i = next((k for k, p in enumerate(parts) if _disc(p)), None)
            name = parts[i - 1] if i else None
        head = blk.select_one("div.title")
        distance = _dist(head.get_text(" ", strip=True)) if head else None
        nb = re.search(r"(\d+)\s+partants", txt)
        hdr = [th.get_text(" ", strip=True).lower() for th in tab.find_all("tr")[0].find_all("th")]
        ix = lambda *keys: next((i for i, h in enumerate(hdr) if any(k in h for k in keys)), None)
        i_name, i_rk, i_w, i_gap = ix("cheval"), ix("red.km"), ix("poids", "pds"), ix("écart", "ecart")
        rows, gaps = [], []
        for tr in tab.find_all("tr")[1:]:
            tds = tr.find_all("td")
            if len(tds) <= (i_name or 1) or "non-partant" in (tr.get("class") or []):
                continue
            a = tds[i_name].find("a")
            nm = (a.get_text(strip=True) if a else tds[i_name].get_text(strip=True))
            if not nm:
                continue
            rk_txt = tds[i_rk].get_text(strip=True) if i_rk is not None and i_rk < len(tds) else ""
            w_txt = tds[i_w].get_text(strip=True).replace(",", ".") if i_w is not None and i_w < len(tds) else ""
            gap_txt = tds[i_gap].get_text(strip=True) if i_gap is not None and i_gap < len(tds) else ""
            rank = tds[0].get_text(strip=True)
            if rank.isdigit():
                place, code, margin = int(rank), "OK", None          # marge calculée après lecture du tableau complet
            else:
                place, margin = None, None
                u = rank.upper()
                code = "TOMBE" if u.startswith("T") else "ARRET" if u.startswith("ARR") else "DQ"
            try:
                weight = float(w_txt) if w_txt else None
            except ValueError:
                weight = None
            rows.append({"horse_key": horse_key(nm), "name": nm, "place": place, "code": code,
                         "weight": weight, "rk": pmu._rk_seconds(rk_txt), "margin": margin})
            if place is not None:
                gaps.append((place, gap_txt, rows[-1]))
        gaps.sort(key=lambda g: g[0])
        for (_, _, row), m in zip(gaps, pmu.accumulate_margins([(pl, gt) for pl, gt, _ in gaps])):
            row["margin"] = m                                        # écart illisible = estimé, plus de chaîne coupée
        if len(rows) < 2 or not name:
            continue
        hid = f"{date_iso}|{hippo}|{distance}|{name.upper()}"
        out.append(({"hist_id": hid, "date": date_iso, "hippodrome": hippo, "name": name.upper(), "discipline": disc,
                     "distance": distance, "going": None, "track_type": None,
                     "field_size": int(nb.group(1)) if nb else len(rows), "prize": None}, rows))
    return out


def store(conn, hr, rows):
    """Insère la course ; si elle existe déjà (PMU, éventuellement datée de la veille), on COMPLÈTE ses partants manquants."""
    hid = hr["hist_id"]
    d = dt.date.fromisoformat(hr["date"])
    eq = db.find_equivalent_hist(conn, hr["date"], hr["distance"], hr["name"]) \
        or db.find_equivalent_hist(conn, (d - dt.timedelta(days=1)).isoformat(), hr["distance"], hr["name"])
    if eq:
        hid = eq
    else:
        if not hr["discipline"]:
            return 0
        db.upsert(conn, "hist_races", hr, replace=False)
    n = 0
    for x in rows:
        cur = conn.execute("INSERT OR IGNORE INTO hist_results(hist_id,horse_key,place,code,weight,rk,margin,name) VALUES(?,?,?,?,?,?,?,?)",
                           (hid, x["horse_key"], x["place"], x["code"], x["weight"], x["rk"], x["margin"], x["name"]))
        n += cur.rowcount
        conn.execute("UPDATE hist_results SET name=COALESCE(name,?), place=COALESCE(place,?), rk=COALESCE(rk,?), weight=COALESCE(weight,?), "
                     "margin=COALESCE(margin,?) WHERE hist_id=? AND horse_key=?",   # complète aussi les écarts restés vides
                     (x["name"], x["place"], x["rk"], x["weight"], x["margin"], hid, x["horse_key"]))
    return n


def collect_lines(conn, date_iso, minutes=40):
    """Pour les partants du jour (plus proches départs d'abord, favori en tête), lit la fiche Zone-Turf et complète l'historique."""
    _ensure(conn)
    paris = dt.datetime.now(ZoneInfo("Europe/Paris")).date()
    d = dt.date.fromisoformat(date_iso)
    page = {0: "/programmes/aujourdhui/", 1: "/programmes/demain/"}.get((d - paris).days)
    if not page:
        return {"date": date_iso, "skipped": "jour non listé par Zone-Turf"}
    t_end = time.time() + minutes * 60
    s = requests.Session(); s.headers["User-Agent"] = UA
    want = db.rows(conn, """SELECT x.horse_key, x.odds FROM runners x JOIN races r USING(race_id)
                            WHERE r.date=? AND x.status='PARTANT' ORDER BY r.start_ts, COALESCE(x.odds, 999)""", (date_iso,))
    if not want:
        return {"date": date_iso, "skipped": "aucun partant"}
    urls, fails = {}, 0
    try:
        for rp in parse_reunion_links(_get(s, page)):
            if time.time() > t_end:
                break
            urls.update(parse_horse_links(_get(s, rp)))
    except Exception as e:
        log.warning("programme Zone-Turf indisponible: %s", e)
    cutoff = (dt.datetime.utcnow() - dt.timedelta(days=RECHECK_DAYS)).isoformat()
    seen, fetched, added, races = set(), 0, 0, 0
    for w in want:
        k = w["horse_key"]
        if k in seen or k not in urls:
            continue
        seen.add(k)
        done = conn.execute("SELECT fetched_at FROM zt_horses WHERE horse_key=?", (k,)).fetchone()
        if done and done["fetched_at"] > cutoff:
            continue
        if time.time() > t_end or fails >= 4:
            break
        try:
            for hr, rows in parse_horse(_get(s, urls[k]), before=date_iso):
                added += store(conn, hr, rows); races += 1
            conn.execute("INSERT OR REPLACE INTO zt_horses VALUES(?,?,?)", (k, urls[k], dt.datetime.utcnow().isoformat()))
            conn.commit(); fetched += 1; fails = 0
        except Exception as e:
            fails += 1
            log.warning("fiche %s illisible: %s", urls[k], e)
    todo = len({w["horse_key"] for w in want if w["horse_key"] in urls}) - fetched
    return {"date": date_iso, "chevaux_lus": fetched, "courses_vues": races, "resultats_ajoutes": added, "restants_ou_deja_a_jour": todo}
