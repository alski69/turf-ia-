"""Réunions absentes du PMU (courses étrangères « EXCLU » : Wolverhampton, Chile, Zia Park, Nagoya…).

Source : pages publiques de programme de ZEturf (HTML). Respect strict de leur robots.txt : on ne lit QUE
/fr/programmes-et-pronostics-du-jour, /fr/reunion-du-jour/… et /fr/course-du-jour/… (jamais /api/, qui est interdit aux robots,
donc aucune cote n'est lue ici : les cotes restent celles du PMU). Appels espacés, identifiés, et au plus une fois le matin et une fois le soir.

Ces courses n'ont pas d'historique de chevaux chez nous : le pronostic est « indicatif » (musique, poids, corde, âge…) et
aucune ligne directe/indirecte n'existe. Elles sont marquées source='ZETURF' pour que l'interface le dise clairement."""
from __future__ import annotations
import datetime as dt, logging, re, time
import requests
from bs4 import BeautifulSoup
from .. import db
from ..config import horse_key, going_score
from .surfaces import surface_code

log = logging.getLogger("turf.zeturf")
BASE = "https://www.zeturf.fr"
UA = "turf-ia/1.0 (outil personnel non commercial)"
PAUSE = 0.8                                      # secondes entre deux pages : politesse
MAX_PAGES = 160                                  # garde-fou par exécution


def _get(session, path):
    r = session.get(BASE + path, timeout=30)
    r.raise_for_status()
    time.sleep(PAUSE)
    return r.text


def zdiscipline(label):
    s = (label or "").strip().lower()
    if s.startswith("plat"):
        return "PLAT"
    if any(k in s for k in ("haies", "steeple", "cross", "obstacle")):
        return "OBSTACLE"
    if "mont" in s:
        return "MONTE"
    if "attel" in s or s.startswith("trot"):
        return "ATTELE"
    return None


def parse_reunions(html, date_iso):
    """{numéro: slug} des réunions listées pour la date."""
    return {int(n): slug for n, slug in re.findall(rf"/fr/reunion-du-jour/{date_iso}/R(\d+)-([a-z0-9-]+)", html or "")}


def parse_course_links(html, date_iso, reunion):
    """{numéro de course: chemin} des courses d'une réunion (sans /infos ni paramètres)."""
    out = {}
    for c, slug in re.findall(rf"/fr/course-du-jour/{date_iso}/R{reunion}C(\d+)-([a-z0-9-]+)(?=[\"'?/#\s])", html or ""):
        out[int(c)] = f"/fr/course-du-jour/{date_iso}/R{reunion}C{c}-{slug}"
    return out


def _txt(el):
    return re.sub(r"\s+", " ", el.get_text(" ", strip=True)) if el else ""


# icône de ferrure ZEturf : <span class="deferres generic-<forme>[_first]"> (+ infobulle « Déferré des 4 fers », « Plaqué des 4 »…).
# « plaqué » est gardé tel quel (codes P4/PA/PP et mixtes, voir turf/shoes.py) : jamais confondu avec « ferré ».
_ZT_SHOES = {"quatre": "D4", "avant": "DA", "arriere": "DP", "avant-plaque-arriere": "DA_PP", "arriere-plaque-avant": "DP_PA",
             "plaque-quatre": "P4", "plaque-avant": "PA", "plaque-arriere": "PP"}


def parse_shoes_zt(tr, trot):
    """Ferrure d'une ligne de partant ZEturf -> code turf.shoes, ou None.
    Au trot, l'absence d'icône = ferré (ZEturf n'affiche que les cas particuliers) ; au galop la ferrure n'est pas suivie (None).
    Une icône inconnue donne None (inconnu), jamais « ferré » par défaut."""
    sp = tr.select_one("span.deferres")
    if sp is None:
        return "FERRE" if trot else None
    for c in sp.get("class") or []:
        if c.startswith("generic-"):
            return _ZT_SHOES.get(c[len("generic-"):].removesuffix("_first"))
    return None


def parse_race(html, date_iso, reunion, course):
    """Page de course -> (meta, runners, arrivée). None si la page n'a pas la forme attendue (on ignore la course, sans planter)."""
    soup = BeautifulSoup(html or "", "html.parser")
    infos = _txt(soup.select_one("p.infos"))
    if not infos:
        return None
    parts = [p.strip() for p in infos.split(" - ")]
    disc = zdiscipline(parts[0])
    m = re.search(r"(\d[\d\s]*)\s*m\b", infos)
    dist = int(re.sub(r"\s", "", m.group(1))) if m else None
    pm = re.search(r"(\d[\d\s]*)\s*€", infos)
    prize = int(re.sub(r"\s", "", pm.group(1))) if pm else None
    if not disc:
        return None
    ts = soup.select_one(".heure-course [data-timestamp]")
    hip = soup.select_one(".nom-hippodrome-et-drapeau span")
    name = _txt(soup.select_one("a.cta_course h2.nom-course") or soup.select_one("h2.nom-course"))
    tm = re.search(r"Terrain\s*:\s*([^\n\r]+?)(?:\s{2,}|$)", soup.get_text("\n"))
    going = (tm.group(1).strip() if tm else "")[:60]
    rid = f"{date_iso.replace('-', '')}_R{reunion}_C{course}"
    runners, seen = [], set()
    for tr in soup.select("tr[data-runner]"):
        if tr.get("data-partant") not in (None, "true") or not tr.select_one("td.cheval"):
            continue                                  # lignes annexes (détails, non-partants) : ignorées
        try:
            num = int(tr["data-runner"])
        except (KeyError, ValueError):
            continue
        a = tr.select_one("a.horse-name")
        nm = re.sub(r"\s+", " ", " ".join(t for t in a.find_all(string=True, recursive=False))).strip() if a else ""
        if not nm or re.search(r"\(NP\)|non[- ]partant", nm, re.I):
            continue                                  # non-partant
        sa = _txt(tr.select_one("td.sexe-age"))
        sex, age = (sa.split("/", 1) + [""])[:2] if "/" in sa else ("", "")
        wm = re.search(r"([\d.]+)\s*kg", _txt(tr.select_one("td.weight")))
        dr = re.search(r"\d+", _txt(tr.select_one("td.corde")))
        others = [_txt(s) for s in tr.select("div.second-line > span") if "jockey" not in (s.get("class") or [])]
        row = {
            "race_id": rid, "num": num, "horse_key": horse_key(nm), "name": nm,
            "age": int(age) if age.isdigit() else None, "sex": sex or None,
            "jockey": _txt(tr.select_one("span.jockey")) or None, "trainer": (others[-1] if others else None) or None,
            "music": re.sub(r"\s+", "", _txt(tr.select_one("td.musique"))) or None,      # « 4p 7p (25) » -> « 4p7p(25) » (format PMU)
            "weight": float(wm.group(1)) if wm else None, "draw": int(dr.group()) if dr else None,
            "extra_dist": 0, "shoes": parse_shoes_zt(tr, disc in ("ATTELE", "MONTE")),
            "shoes_raw": "ZETURF" if disc in ("ATTELE", "MONTE") else None, "blinkers": 0, "unraced": 0, "odds": None, "odds_ref": None, "status": "PARTANT"}
        if num in seen:                               # une course terminée a 2 tableaux (arrivée, partants) : on garde la ligne la plus complète
            old = next(r for r in runners if r["num"] == num)
            if sum(v is not None for v in row.values()) > sum(v is not None for v in old.values()):
                old.update(row)
            continue
        seen.add(num)
        runners.append(row)
    if len(runners) < 3:
        return None
    am = re.search(r"Arriv[ée]e officielle\s*:\s*([\d\s-]+)", soup.get_text(" "))
    arrival = [int(x) for x in re.findall(r"\d+", am.group(1))] if am else []
    meta = {"race_id": rid, "date": date_iso, "reunion": reunion, "course": course,
            "hippodrome": (_txt(hip) or "").upper(), "name": name, "discipline": disc, "distance": dist,
            "track_type": None, "surface": surface_code(going, None, disc), "going": going, "going_score": going_score(going), "corde": None,
            "start_mode": "NA", "prize": prize, "nb_runners": len(runners),
            "start_ts": int(ts["data-timestamp"]) * 1000 if ts and ts.get("data-timestamp", "").isdigit() else None,
            "weather_json": None, "conditions": "", "status": "SCHEDULED", "source": "ZETURF"}
    return meta, runners, arrival


def to_history(conn, meta, runners):
    """Verse une course ZEturf terminée dans l'historique (même format que les courses PMU réglées) : classés = arrivée officielle,
    les autres partants sont « non classés » (donc derrière les classés ; deux non-classés ne sont jamais départagés)."""
    hid = f"{meta['date']}|{(meta['hippodrome'] or '').upper()}|{meta['distance']}|{meta['name']}"
    db.store_hist(conn, {"hist_id": hid, "date": meta["date"], "hippodrome": (meta["hippodrome"] or "").upper(),
                         "name": meta["name"], "discipline": meta["discipline"], "distance": meta["distance"], "going": meta["going"],
                         "track_type": None, "surface": surface_code(meta["going"], None, meta["discipline"]), "field_size": len(runners), "prize": meta["prize"]},
                  [{"horse_key": r["horse_key"], "place": r.get("finish_pos"), "code": "OK", "weight": r.get("weight"),
                    "rk": None, "margin": None, "name": r["name"]} for r in runners])


def backfill(conn, days=21):
    """Rattrapage de l'historique des réunions hors PMU sur les `days` derniers jours (arrivées + noms complets)."""
    first = conn.execute("SELECT MIN(date) FROM races WHERE COALESCE(source,'PMU')<>'ZETURF'").fetchone()[0]
    out = []
    today = dt.date.today()
    for i in range(days, 0, -1):
        d = (today - dt.timedelta(days=i)).isoformat()
        if first and d < first:                      # avant notre première collecte PMU on ne sait pas distinguer les réunions PMU
            continue
        try:
            out.append((d, collect_day(conn, d, history=False, store=False)))
        except Exception as e:
            out.append((d, {"error": str(e)}))
    return out


def collect_day(conn, date_iso, history=True, store=True, wanted=None):
    """Ajoute les réunions du jour que le PMU n'a pas. Ne touche jamais aux réunions/courses déjà fournies par le PMU."""
    s = requests.Session()
    s.headers["User-Agent"] = UA
    have = {r[0] for r in conn.execute("SELECT DISTINCT reunion FROM races WHERE date=? AND COALESCE(source,'PMU')<>'ZETURF'", (date_iso,))}
    # page « résultats » datée : fonctionne pour aujourd'hui, demain et les jours passés
    html = _get(s, f"/fr/resultats-et-rapports-du-jour/{date_iso}")
    if not parse_reunions(html, date_iso):
        html = _get(s, f"/fr/programmes-et-pronostics-du-jour?date={date_iso}")
    extra = {n: slug for n, slug in parse_reunions(html, date_iso).items() if n not in have}
    if wanted is not None:                                   # mode « arrivées » : uniquement les réunions/courses demandées
        wr = {int(w.split("_R")[1].split("_C")[0]) for w in wanted}
        extra = {n: sl for n, sl in extra.items() if n in wr}
    pages = races = skipped = 0
    for n, slug in sorted(extra.items()):
        try:
            links = parse_course_links(_get(s, f"/fr/reunion-du-jour/{date_iso}/R{n}-{slug}"), date_iso, n)
        except Exception as e:
            log.warning("réunion R%s ignorée: %s", n, e)
            continue
        for c, path in sorted(links.items()):
            if wanted is not None and f"{date_iso.replace('-', '')}_R{n}_C{c}" not in wanted:
                continue
            if pages >= MAX_PAGES:
                break
            pages += 1
            try:
                parsed = parse_race(_get(s, path), date_iso, n, c)
            except Exception as e:
                log.warning("course R%sC%s ignorée: %s", n, c, e)
                skipped += 1
                continue
            if not parsed:
                skipped += 1
                continue
            meta, runners, arrival = parsed
            pos = {num: i + 1 for i, num in enumerate(arrival)}
            for row in runners:
                row["finish_pos"] = pos.get(row["num"])
            if store:                                   # courses à afficher / pronostiquer (jour courant)
                db.upsert(conn, "races", meta)
                conn.execute("DELETE FROM runners WHERE race_id=?", (meta["race_id"],))
                for row in runners:
                    db.upsert(conn, "runners", row)
            if arrival:                                 # course terminée : alimente l'historique propre aux courses hors PMU (lignes)
                to_history(conn, meta, runners)
            races += 1
        conn.commit()
    return {"zeturf_reunions": len(extra), "zeturf_races": races, "skipped": skipped}


def refresh_shoes(conn, date_iso):
    """Relit les courses de trot hors PMU du jour pas encore courues : ferrure exacte (plaqué compris)."""
    wanted = {r[0] for r in conn.execute(
        """SELECT race_id FROM races WHERE date=? AND source='ZETURF' AND discipline IN ('ATTELE','MONTE') AND status<>'SETTLED'
           AND NOT EXISTS (SELECT 1 FROM runners x WHERE x.race_id=races.race_id AND x.finish_pos IS NOT NULL)""", (date_iso,))}
    if not wanted:
        return {"zeturf_shoes": 0}
    return collect_day(conn, date_iso, history=False, store=True, wanted=wanted)


def refresh_arrivals(conn, date_iso):
    """Courses hors PMU déjà parties (depuis > 25 min) dont l'arrivée n'est pas encore connue : on relit uniquement celles-là."""
    limit = int((time.time() - 25 * 60) * 1000)
    wanted = {r[0] for r in conn.execute(
        """SELECT race_id FROM races WHERE date=? AND source='ZETURF' AND start_ts IS NOT NULL AND start_ts<?
           AND NOT EXISTS (SELECT 1 FROM runners x WHERE x.race_id=races.race_id AND x.finish_pos IS NOT NULL)""", (date_iso, limit))}
    if not wanted:
        return {"zeturf_arrivals": 0}
    return collect_day(conn, date_iso, history=False, store=True, wanted=wanted)
