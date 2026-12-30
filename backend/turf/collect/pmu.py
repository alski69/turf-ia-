"""Connecteur API PMU « turfinfo » (JSON non documenté officiellement, utilisé par le site/l'app PMU).
Les parseurs sont des fonctions pures, tolérantes aux champs absents : un champ qui change ne casse pas
tout le pipeline, il dégrade juste une feature. À VALIDER sur le premier run réel (voir tests/fixtures)."""
from __future__ import annotations
import datetime as dt, json, logging, re, time, unicodedata
from zoneinfo import ZoneInfo
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry
from .. import config, db, feedback
from ..config import norm_discipline, horse_key, going_score
from .surfaces import surface_code

log = logging.getLogger("turf.pmu")
SLEEP = 0.15


def _session():
    s = requests.Session()
    s.headers["User-Agent"] = "turf-ia/1.0 (open-source research)"
    s.headers["Accept"] = "application/json"
    s.mount("https://", HTTPAdapter(max_retries=Retry(total=4, backoff_factor=1.2,
            status_forcelist=(429, 500, 502, 503, 504), allowed_methods=("GET",))))
    return s


SESSION = _session()


def get_json(path):
    r = SESSION.get(f"{config.PMU_BASE}{path}", timeout=25)
    if r.status_code == 404:
        return None
    r.raise_for_status()
    time.sleep(SLEEP)
    return r.json()


# ------------------------------------------------------------------ utilitaires de parsing
def _kg(x):
    if x in (None, ""):
        return None
    x = float(x)
    return x / 10.0 if x > 150 else x          # l'API exprime parfois en dixièmes de kg


def _rk_seconds(x):
    """réduction kilométrique : ms (ex 74500), secondes ou texte 1'14\"5 -> secondes/km."""
    if x in (None, "", 0):
        return None
    if isinstance(x, (int, float)):
        return db.sane_rk(x / 1000.0 if x > 1000 else float(x))
    m = re.match(r"\s*(\d+)'(\d+)\"?(\d*)", str(x))
    if m:
        frac = float("0." + m.group(3)) if m.group(3) else 0.0
        return db.sane_rk(int(m.group(1)) * 60 + int(m.group(2)) + frac)
    return None


_MARGIN_WORDS = {"NEZ": 0.05, "UN NEZ": 0.05, "CTE": 0.1, "CT": 0.1, "COURTE TETE": 0.1, "TETE": 0.2, "T": 0.2,
                 "CE": 0.25, "COURTE ENCOLURE": 0.25, "ENCOLURE": 0.3, "E": 0.3, "ENC": 0.3,
                 "CTE TETE": 0.1, "CTE TETE.": 0.1, "CTE ENC": 0.25, "CTE ENC.": 0.25,   # abréviations de la fiche des partants
                 "DEAD HEAT": 0.0, "DEAD HEAT ALT": 0.0, "EX AEQUO": 0.0}


def parse_margin(s):
    """Écart avec le précédent -> longueurs. Accepte le texte ('1 L 1/2', 'Tête') ET la fiche envoyée par le PMU
    ({'knownValue': 'ENCOLURE', 'rawValue': 'Encolure'}). None si inconnu (ex 'Loin', distancé)."""
    if s is None:
        return None
    if isinstance(s, dict):                                  # format réel du PMU : on lit le texte brut (sinon la valeur connue)
        s = s.get("rawValue") or s.get("knownValue")
        if s is None:
            return None
    if isinstance(s, (int, float)):
        return float(s)
    t = unicodedata.normalize("NFKD", str(s)).encode("ascii", "ignore").decode().upper()
    t = re.sub(r"[^A-Z0-9/ .,]", " ", t.replace("-", " ").replace("_", " ")).strip()
    t = re.sub(r"\s+", " ", t)
    if t in _MARGIN_WORDS:
        return _MARGIN_WORDS[t]
    tot, ok = 0.0, False
    for tok in re.findall(r"\d+/\d+|\d+[.,]?\d*", t):
        if "/" in tok:
            a, b = tok.split("/"); tot += int(a) / int(b)
        else:
            tot += float(tok.replace(",", "."))
        ok = True
    return tot if ok else None


DEFAULT_GAP_L = 1.5   # écart ESTIMÉ par place quand le texte est illisible (« ALL », vide, distancé…) ou qu'un classé manque


def _ex_aequo(rows, place):
    """Nombre de chevaux à cette place : après un ex æquo à deux au 1er rang, le suivant est 3e sans qu'il manque personne."""
    return max(1, sum(1 for p, _ in rows if p == place))


def accumulate_margins(rows, estimer=None):
    """rows = [(place, texte_écart_avec_le_précédent)] des CLASSÉS, triés par place (le 1er = vainqueur).
    -> [longueurs derrière le vainqueur], une valeur par ligne.
    Avant : un seul écart illisible mettait tout le reste à None, et les chevaux suivants perdaient leur avantage en longueurs.
    Maintenant : un écart illisible est estimé (1,5 L par place) et l'addition continue ; une place sautée (classé absent
    de la liste) ajoute aussi 1,5 L par place manquante ; deux chevaux à égalité de place gardent la même marge.
    estimer=False (config.MARGES_SANS_ESTIMATION) : rien n'est inventé ; dès qu'un écart manque, la marge de ce cheval et de tous
    les suivants vaut None."""
    if estimer is None:
        estimer = not config.MARGES_SANS_ESTIMATION
    out, cum, prev, fiable = [], 0.0, None, True
    for i, (place, gap) in enumerate(rows):
        if i > 0:
            if place is not None and prev is not None and place == prev:
                g = 0.0                                          # dead-heat
            else:
                step = max(1, (place - prev) if (place is not None and prev is not None) else 1)
                g = parse_margin(gap)
                if not estimer and (g is None or step > _ex_aequo(rows, prev)):
                    fiable = False
                g = (DEFAULT_GAP_L * step if g is None else g + DEFAULT_GAP_L * (step - 1)) if estimer else (g or 0.0)
            cum += g
        if i == 0 and not estimer and place not in (None, 1):
            fiable = False                                       # le vainqueur manque : aucune longueur n'est sûre
        out.append(round(cum, 2) if estimer or fiable else None)
        prev = place
    return out


def _incident_code(txt):
    t = str(txt or "").upper()
    if not t:
        return "OK"
    if "TOMB" in t or "DESARCON" in t:
        return "TOMBE"
    if "ARRET" in t or "REFUS" in t:
        return "ARRET"
    return "DQ"


_SHOES = {"DEFERRE_ANTERIEURS_POSTERIEURS": "D4", "DEFERRE_ANTERIEURS": "DA", "DEFERRE_POSTERIEURS": "DP",
          "DEFERRE_4": "D4"}


def parse_shoes(s):
    """Ferrure PMU -> code de turf.shoes (FERRE, D4, DA, DP, P4, PA, PP, DA_PP, DP_PA).
    « PROTEGE » (= plaqué) est lu comme tel : avant décembre 2026 il était confondu avec « ferré »."""
    from ..shoes import from_sides
    s = str(s or "").upper()
    if s in _SHOES:
        return _SHOES[s]
    ant = post = None
    state = None
    for tok in s.replace("-", "_").split("_"):
        if tok.startswith("DEFER") or tok.startswith("PROTEG") or tok.startswith("PLAQU"):    # le PMU écrit parfois « DEFERRRE » (3 R)
            state = "D" if tok.startswith("DEFER") else "P"
        elif tok.startswith("ANTERIEUR"):
            ant = state
        elif tok.startswith("POSTERIEUR"):
            post = state
    return from_sides(ant, post)


_PARIS = ZoneInfo("Europe/Paris")


def _date_iso(ms):
    """Date LOCALE (Paris) du timestamp PMU. En UTC, ~1/3 des courses étaient datées la veille, ce qui les faisait
    apparaître dans leur propre historique (fuite de données)."""
    return dt.datetime.fromtimestamp(ms / 1000, _PARIS).date().isoformat() if ms else None


# ------------------------------------------------------------------ parseurs purs
def parse_programme(js, date_iso):
    out = []
    reunions = ((js or {}).get("programme") or {}).get("reunions") or []
    for ru in reunions:
        rnum = ru.get("numOfficiel") or ru.get("numExterne")
        hip = (ru.get("hippodrome") or {})
        hippo = (hip.get("libelleCourt") or hip.get("libelleLong") or "").upper()
        meteo = ru.get("meteo") or {}
        pays = ru.get("pays") or hip.get("pays") or ru.get("codePays")
        country = (pays.get("code") if isinstance(pays, dict) else pays)
        country = str(country).upper() if country else None
        for c in ru.get("courses") or []:
            disc = norm_discipline(c.get("discipline") or c.get("specialite"))
            if not disc:
                continue
            txt = " ".join(str(c.get(k) or "") for k in ("conditions", "libelle", "parcours")).upper()
            going = (c.get("penetrometre") or {}).get("intitule") or c.get("etatTerrain") or ""
            corde = str(c.get("corde") or "")
            out.append({
                "race_id": f"{date_iso.replace('-', '')}_R{rnum}_C{c.get('numOrdre') or c.get('numExterne')}",
                "date": date_iso, "reunion": rnum, "course": c.get("numOrdre") or c.get("numExterne"),
                "hippodrome": hippo, "country": country, "name": c.get("libelle"), "discipline": disc, "distance": c.get("distance"),
                "track_type": c.get("typePiste"), "surface": surface_code(going, c.get("typePiste"), disc), "going": going, "going_score": going_score(going or c.get("typePiste")),
                "corde": "GAUCHE" if "GAUCHE" in corde.upper() else "DROITE" if "DROITE" in corde.upper() else None,
                "start_mode": ("AUTOSTART" if "AUTOSTART" in txt else "VOLTE") if disc == "ATTELE" else "NA",
                "prize": c.get("montantPrix"), "nb_runners": c.get("nombreDeclaresPartants"),
                "start_ts": c.get("heureDepart"), "weather_json": json.dumps(meteo) if meteo else None,
                "conditions": (c.get("conditions") or "")[:500],
                "_arrival": c.get("ordreArrivee") or [], "_statut": c.get("categorieStatut") or c.get("statut")})
    return out


def parse_participants(js, race):
    rows = []
    for p in (js or {}).get("participants") or []:
        nom = p.get("nom")
        if not nom or p.get("numPmu") is None:
            continue
        disc = race["discipline"]
        w = p.get("poidsConditionMonte") if disc == "MONTE" else p.get("handicapPoids")
        odds = ((p.get("dernierRapportDirect") or {}).get("rapport")
                or (p.get("dernierRapportReference") or {}).get("rapport"))
        code = _incident_code(p.get("incident")) if p.get("incident") else "OK"
        pos = p.get("ordreArrivee")
        rows.append({
            "race_id": race["race_id"], "num": int(p["numPmu"]), "horse_key": horse_key(nom), "name": nom,
            "age": p.get("age"), "sex": p.get("sexe"), "jockey": p.get("driver") or p.get("jockey"),
            "trainer": p.get("entraineur"), "music": p.get("musique"),
            "nb_races": p.get("nombreCourses"), "nb_wins": p.get("nombreVictoires"), "nb_places": p.get("nombrePlaces"),
            "earnings": ((p.get("gainsParticipant") or {}).get("gainsCarriere") or 0) / 100.0 or None,
            "handicap_value": p.get("handicapValeur"), "weight": _kg(w), "draw": p.get("placeCorde"),
            "extra_dist": p.get("handicapDistance") or 0,
            "shoes": parse_shoes(p.get("deferre")), "shoes_raw": str(p.get("deferre") or "FERRE"),
            "blinkers": 0 if str(p.get("oeilleres") or "SANS_OEILLERES").startswith("SANS") else 1,
            "unraced": 1 if p.get("indicateurInedit") else 0, "odds": odds,
            "odds_ref": (p.get("dernierRapportReference") or {}).get("rapport"),
            "status": "NON_PARTANT" if p.get("statut") == "NON_PARTANT" else "PARTANT",
            "finish_pos": int(pos) if pos else None, "finish_code": code if not pos else "OK",
            "rk_ms": p.get("reductionKilometrique") or None,
            "comment": (p.get("commentaireApresCourse") or {}).get("texte")})
    return rows


def parse_perf(js, fallback_disc):
    """performances-detaillees -> liste (hist_race, [hist_results]). Une entrée par course passée."""
    out = {}
    for hp in (js or {}).get("participants") or []:
        for cc in hp.get("coursesCourues") or []:
            date_iso = _date_iso(cc.get("date"))
            if not date_iso:
                continue
            hippo = (cc.get("hippodrome") or "").upper()
            hid = f"{date_iso}|{hippo}|{cc.get('distance')}|{cc.get('nomPrix')}"
            parts = cc.get("participants") or []
            # deux courses différentes peuvent porter le même libellé (« HANDICAP » à l'étranger) : on les distingue par leurs premiers
            sig = (hid, tuple(sorted(horse_key(p.get("nomCheval")) for p in parts
                                     if ((p.get("place") or {}).get("place") or 99) <= 3)))
            if sig in out:
                continue
            placed = sorted((p for p in parts if (p.get("place") or {}).get("place")),
                            key=lambda p: p["place"]["place"])
            margins = dict(zip(map(id, placed), accumulate_margins(
                [(p["place"]["place"], p.get("distanceAvecPrecedent")) for p in placed])))
            res = []
            for p in parts:
                pl = (p.get("place") or {}).get("place") or None      # 0 = non classé : pas une place
                res.append({"hist_id": hid, "horse_key": horse_key(p.get("nomCheval")), "name": p.get("nomCheval"), "place": pl,
                            "code": "OK" if pl else _incident_code((p.get("place") or {}).get("statusArrivee") or "DQ"),
                            "weight": _kg(p.get("poidsJockey")), "rk": _rk_seconds(p.get("reductionKilometrique")),
                            "margin": margins.get(id(p))})
            out[sig] = ({"hist_id": hid, "date": date_iso, "hippodrome": hippo, "name": cc.get("nomPrix"),
                         "discipline": norm_discipline(cc.get("discipline")) or fallback_disc,
                         "distance": cc.get("distance"), "going": cc.get("etat") or cc.get("typePiste"),
                         "track_type": cc.get("typePiste"),
                         "surface": surface_code(cc.get("etat"), cc.get("typePiste"), norm_discipline(cc.get("discipline")) or fallback_disc),
                         "field_size": len(parts) or None,
                         "prize": cc.get("allocation")}, res)
    return list(out.values())


# ------------------------------------------------------------------ orchestration
def _ddmmyyyy(date_iso):
    y, m, d = date_iso.split("-")
    return f"{d}{m}{y}"


def collect_day(conn, date_iso, history=True):
    """Programme + partants + cotes + historique détaillé de chaque course du jour."""
    base = f"/programme/{_ddmmyyyy(date_iso)}"
    races = parse_programme(get_json(base), date_iso)
    n_ok = 0
    for r in races:
        try:
            meta = {k: v for k, v in r.items() if not k.startswith("_")}
            ex = conn.execute("SELECT status FROM races WHERE race_id=?", (r["race_id"],)).fetchone()
            if ex and ex["status"] == "SETTLED":
                continue
            meta["status"] = "SCHEDULED"
            db.upsert(conn, "races", meta)
            path = f"{base}/R{r['reunion']}/C{r['course']}"
            runners = parse_participants(get_json(f"{path}/participants"), r)
            for row in runners:
                db.upsert(conn, "runners", row)
            conn.execute("UPDATE races SET nb_runners=? WHERE race_id=?",
                         (sum(1 for x in runners if x["status"] == "PARTANT"), r["race_id"]))
            if any(x.get("odds") for x in runners):          # heure du relevé des cotes (affichée : « cotes de 11:44 »)
                conn.execute("UPDATE races SET odds_at=? WHERE race_id=?",
                             (dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"), r["race_id"]))
            if history and runners:
                for hr, res in parse_perf(get_json(f"{path}/performances-detaillees/pretty"), r["discipline"]):
                    db.store_hist(conn, hr, res)             # même course déjà connue (mêmes chevaux) : complétée ; jamais mélangée
            conn.commit(); n_ok += 1
        except Exception as e:                      # une course en échec ne bloque pas les autres
            log.warning("course %s ignorée: %s", r["race_id"], e)
    return {"date": date_iso, "races": len(races), "ok": n_ok}


def reread_shoes(conn, race_ids, pause=0.05):
    """Relit au PMU la ferrure EXACTE (plaqué compris) des partants des courses données et met à jour shoes / shoes_raw.
    Ne touche à rien d'autre (statut, arrivée, cotes restent tels quels)."""
    done = fixed = 0
    for rid in race_ids:
        try:
            d, rr, cc = rid.split("_")
            js = get_json(f"/programme/{d[6:8]}{d[4:6]}{d[0:4]}/{rr}/{cc}/participants") or {}
            for p in js.get("participants") or []:
                num = int(p["numPmu"])
                cur = conn.execute("SELECT shoes FROM runners WHERE race_id=? AND num=?", (rid, num)).fetchone()
                if cur is None:
                    continue
                new = parse_shoes(p.get("deferre"))
                fixed += new != cur["shoes"]
                conn.execute("UPDATE runners SET shoes=?, shoes_raw=? WHERE race_id=? AND num=?", (new, str(p.get("deferre") or "FERRE"), rid, num))
            done += 1
            if done % 50 == 0:
                conn.commit()
            if pause:
                time.sleep(pause)
        except Exception as e:                      # une course illisible ne bloque pas les autres
            log.warning("ferrure de %s non relue: %s", rid, e)
    conn.commit()
    return done, fixed


def refresh_shoes(conn, date_iso, max_races=150):
    """Relit au PMU la ferrure EXACTE (plaqué compris) de la DERNIÈRE course de chaque partant au trot du jour, quand cette course
    a été lue avant la prise en compte du plaqué (shoes_raw vide). Sert à comparer la ferrure du jour à la précédente sans erreur."""
    keys = [r[0] for r in conn.execute("""SELECT DISTINCT x.horse_key FROM runners x JOIN races r USING(race_id)
        WHERE r.date=? AND r.discipline IN ('ATTELE','MONTE') AND x.status='PARTANT'""", (date_iso,))]
    todo = []
    for k in keys:
        q = conn.execute("""SELECT x.race_id, x.shoes_raw FROM runners x JOIN races r USING(race_id)
            WHERE x.horse_key=? AND r.date<? AND x.status='PARTANT' AND x.shoes IS NOT NULL AND COALESCE(r.source,'')<>'ZETURF'
            ORDER BY r.date DESC LIMIT 1""", (k, date_iso)).fetchone()
        if q and q["shoes_raw"] is None and q["race_id"] not in todo:
            todo.append(q["race_id"])
    done, fixed = reread_shoes(conn, todo[:max_races], pause=0)
    return {"shoes_reread_races": done, "shoes_corrected": fixed, "pending": max(0, len(todo) - max_races)}


def backfill_shoes(conn, before_iso, limit=2500):
    """Toutes les courses de trot PMU passées encore lues « à l'ancienne » (plaqué confondu avec ferré), les plus récentes d'abord."""
    ids = [r[0] for r in conn.execute("""SELECT DISTINCT r.race_id FROM races r JOIN runners x USING(race_id)
        WHERE r.discipline IN ('ATTELE','MONTE') AND COALESCE(r.source,'')<>'ZETURF' AND r.date<? AND x.shoes_raw IS NULL
        ORDER BY r.date DESC""", (before_iso,))]
    done, fixed = reread_shoes(conn, ids[:limit])
    return {"backfill_races": done, "shoes_corrected": fixed, "remaining": max(0, len(ids) - limit)}


def refresh_arrivals(conn, date_iso):
    """Dans la journée : affiche les arrivées dès qu'elles sont connues (finish_pos des partants), SANS régler la course :
    le règlement et l'apprentissage restent faits par la passe du soir (collect_results)."""
    base = f"/programme/{_ddmmyyyy(date_iso)}"
    n = 0
    for r in parse_programme(get_json(base), date_iso):
        if not r["_arrival"]:
            continue
        ex = conn.execute("SELECT status FROM races WHERE race_id=?", (r["race_id"],)).fetchone()
        if not ex or ex["status"] == "SETTLED":
            continue
        try:
            for row in parse_participants(get_json(f"{base}/R{r['reunion']}/C{r['course']}/participants"), r):
                db.upsert(conn, "runners", row)
            conn.execute("UPDATE races SET arrival_json=? WHERE race_id=?", (json.dumps(r["_arrival"]), r["race_id"]))
            n += 1
        except Exception as e:
            log.warning("arrivée %s ignorée: %s", r["race_id"], e)
    conn.commit()
    return {"arrivals_refreshed": n}


def collect_results(conn, date_iso):
    """Récupère l'arrivée officielle, met à jour les partants puis déclenche la boucle de rétroaction."""
    base = f"/programme/{_ddmmyyyy(date_iso)}"
    races = parse_programme(get_json(base), date_iso)
    settled = []
    for r in races:
        if not r["_arrival"]:
            continue
        ex = conn.execute("SELECT status FROM races WHERE race_id=?", (r["race_id"],)).fetchone()
        if ex and ex["status"] == "SETTLED":
            continue
        try:
            if not ex:   # course jamais collectée (ex: collecte du matin ratée) : on la crée pour l'historique/l'entraînement
                db.upsert(conn, "races", {**{k: v for k, v in r.items() if not k.startswith("_")}, "status": "SCHEDULED"})
            path = f"{base}/R{r['reunion']}/C{r['course']}/participants"
            for row in parse_participants(get_json(path), r):
                db.upsert(conn, "runners", row)
            conn.execute("UPDATE races SET arrival_json=? WHERE race_id=?", (json.dumps(r["_arrival"]), r["race_id"]))
            conn.commit()
            s = feedback.settle_race(conn, r["race_id"])
            if s:
                settled.append(s)
        except Exception as e:
            log.warning("résultat %s ignoré: %s", r["race_id"], e)
    return settled
