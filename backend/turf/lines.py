"""Analyse des « lignes » : qui a battu qui, avec quels écarts, ramené aux conditions du jour.

Deux niveaux complémentaires :
 1. CONFRONTATIONS DIRECTES : pour chaque paire (A,B) du lot du jour ayant déjà couru ensemble,
    on recalcule l'écart attendu AUJOURD'HUI :
      - plat/obstacle (en longueurs) :
            edge = (mB - mA) + [(wA_p - wB_p) - (wA_t - wB_t)] / kg_par_longueur(distance_passée)
        mX = longueurs derrière le vainqueur, wX_p = poids porté alors, wX_t = poids aujourd'hui.
      - trot (en secondes) : on compare des réductions kilométriques corrigées du rendement
        de distance (+YIELD s/km par 100 m de plus) et du recul :
            edge = [rkB'(D+eB) - rkA'(D+eA)] / 1000       (rk' = rk + YIELD*(D_jour - D_passée)/100)
 2. NOTE DE RÉSEAU (lignes indirectes) : régression ridge « niveau cheval + effet course » sur TOUTES
    les courses où au moins un partant du jour a couru (A battu C, C battu B => A > B).
        y_ij - moyenne_j(y) = r_i - moyenne_{k in j}(r_k) + bruit     (effet course éliminé par centrage)
    avec y = -marge ajustée au poids (plat) ou -rk ajustée à la distance (trot).
    Pondération : décroissance exponentielle (demi-vie 150 j) + taille du lot.
"""
from __future__ import annotations
import math
from collections import defaultdict
from datetime import date, timedelta
import numpy as np
from . import config, db

YIELD_S_PER_KM_PER_100M = 0.12   # perte de vitesse (s/km) par 100 m de distance en plus
HALF_LIFE_DAYS = 150.0
RIDGE = 0.6
LOOKBACK_DAYS = 540
# Maillons des lignes indirectes : seuls les chevaux qui comptent vraiment dans la course servent de pont (A > B > X)
MARGIN_MAX_L = 200.0      # au-delà, ce n'est pas un écart mais une erreur de lecture
LINK_TOP_N = 5            # classé dans les 5 premiers...
LINK_MAX_MARGIN_L = 2.0   # ... ou, au plat/obstacle, à 2 longueurs au plus du vainqueur
LINK_MAX_RK_GAP = 0.4     # ... ou, au trot, à 0,4 s/km (réduction kilométrique) au plus du vainqueur


def kg_per_length(distance: float | None) -> float:
    """Barème poids/longueurs (type BHA) : ~3 lb/L à 1000 m -> 1 lb/L à 3200 m, converti en kg."""
    d = distance or 1600
    lb = 3.0 - 2.0 * min(max((d - 1000) / 2200.0, 0.0), 1.0)
    return lb * 0.4536


def _days(a: str, b: str) -> int:
    return (date.fromisoformat(a) - date.fromisoformat(b)).days


def line_hippo(race):
    """Plat : les lignes (directes ET indirectes) ne se font que sur les courses courues au MÊME hippodrome qu'aujourd'hui.
    En PSF, les hippodromes réunis (db.PSF_GROUPS) comptent comme un seul : un tuple de noms est alors renvoyé.
    Méthode experte seulement (race["expert_lines"]) : à Vincennes, attelé comme monté, uniquement les lignes de Vincennes."""
    if race.get("expert_lines") and "VINCENNES" in (race.get("hippodrome") or "").upper():
        return race["hippodrome"]
    if race.get("discipline") != "PLAT":
        return None
    return db.psf_group(race) or race.get("hippodrome")


def surface_filter(race):
    """config.LIGNES_PAR_SURFACE -> (condition SQL, paramètres, hippodromes imposés) ; condition None = aucune ligne comparable.
    Vincennes : Vincennes seul (une seule piste de trot, la surface n'a pas à être connue). Ailleurs : même surface connue,
    tous hippodromes, étrangers compris ; en PSF, Deauville et Chantilly restent entre eux (demande du 26/12)."""
    if "VINCENNES" in (race.get("hippodrome") or "").upper():
        return "", [], race["hippodrome"]
    s = race.get("surface")
    if not s or s == "INCONNUE":
        return None, [], None
    groupe = next((g for g in db.PSF_GROUPS if db.track_key(race.get("hippodrome"), "PLAT") in g), None)
    return " AND h.surface=?", [s], (groupe if s == "PSF" and race.get("discipline") == "PLAT" else None)


def sane_margins(rows):
    """config.MARGES_SANS_ESTIMATION : écarts impossibles (vainqueur à plus de 0, plus de 200 longueurs) rendus inconnus."""
    faux = any(r.get("place") == 1 and (r.get("margin") or 0) > 0 for r in rows)
    for r in rows:
        if faux or (r.get("margin") or 0) > MARGIN_MAX_L:
            r["margin"] = None
    return rows


def _load_network(conn, keys, disc, before, hippo=None, cond="", cond_args=()):
    since = (date.fromisoformat(before) - timedelta(days=LOOKBACK_DAYS)).isoformat()
    ph = ",".join("?" * len(keys))
    group = isinstance(hippo, tuple)
    hv = sorted({v for h in (hippo if group else (hippo,)) for v in db.hippo_variants(conn, h, disc)}) if hippo else []
    sand = cond if cond else (" AND UPPER(h.going) LIKE 'PSF%'" if group else "")
    ids = [r[0] for r in conn.execute(
        f"""SELECT DISTINCT r.hist_id FROM hist_results r JOIN hist_races h USING(hist_id)
            WHERE r.horse_key IN ({ph}) AND h.date<? AND h.date>=? AND h.discipline=? AND COALESCE(h.mixed,0)=0""" + (f" AND h.hippodrome IN ({','.join('?' * len(hv))})" if hippo else "") + sand,
        [*keys, before, since, disc] + (hv if hippo else []) + list(cond_args))]
    races, results = {}, defaultdict(list)
    for i in range(0, len(ids), 400):
        chunk = ids[i:i + 400]
        qs = ",".join("?" * len(chunk))
        for r in conn.execute(f"SELECT * FROM hist_races WHERE hist_id IN ({qs})", chunk):
            races[r["hist_id"]] = dict(r)
        for r in conn.execute(f"SELECT * FROM hist_results WHERE hist_id IN ({qs})", chunk):
            d = dict(r); d["rk"] = db.sane_rk(d.get("rk")); results[r["hist_id"]].append(d)
    if config.MARGES_SANS_ESTIMATION:
        for rs in results.values():
            sane_margins(rs)
    return races, results


def _perf(row, hrace, today, trot):
    """Valeur de performance 'à conditions du jour' (plus grand = meilleur) ou None."""
    if row.get("code", "OK") != "OK":
        return None
    t = today.get(row["horse_key"])
    if trot:
        if not row.get("rk"):
            return None
        rk = row["rk"]
        if t and hrace.get("distance") and today["_dist"]:
            rk += YIELD_S_PER_KM_PER_100M * (today["_dist"] - hrace["distance"]) / 100.0
        return -rk
    if row.get("margin") is None:
        return None
    y = -row["margin"]
    if t and t.get("weight") and row.get("weight"):
        y += (row["weight"] - t["weight"]) / kg_per_length(hrace.get("distance"))
    return y


def compute_lines(conn, race: dict, runners: list[dict]) -> dict:
    """-> {'ratings': {num: {'rating','evidence'}}, 'direct': [...], 'h2h': {num: net}}"""
    disc = race["discipline"]
    trot = disc in ("ATTELE", "MONTE")
    today = {r["horse_key"]: {"num": r["num"], "weight": r.get("weight"),
                              "extra": r.get("extra_dist") or 0, "name": r["name"]} for r in runners}
    today["_dist"] = race.get("distance")
    keys = [r["horse_key"] for r in runners]
    empty = {"ratings": {r["num"]: {"rating": 0.0, "evidence": 0.0} for r in runners},
             "direct": [], "h2h": {r["num"]: 0.0 for r in runners}, "pairs": [], "chains": [],
             "meetings": [], "with_history": []}
    if len(keys) < 2:
        return empty
    if config.LIGNES_PAR_SURFACE:
        cond, args, hippo = surface_filter(race)
        races, results = ({}, {}) if cond is None else _load_network(conn, keys, disc, race["date"], hippo, cond, args)
    else:
        races, results = _load_network(conn, keys, disc, race["date"], line_hippo(race))
    if not races:
        return empty

    # ---------- 2. réseau ridge ----------
    idx, obs = {}, []     # obs: (race_id, horse_key, y, w)
    for hid, rows in results.items():
        hr = races[hid]
        vals = [(r["horse_key"], _perf(r, hr, today, trot)) for r in rows]
        vals = [(k, y) for k, y in vals if y is not None]
        if len(vals) < 2:
            continue
        w = 0.5 ** (_days(race["date"], hr["date"]) / HALF_LIFE_DAYS) * min(1.0, 4.0 / math.sqrt(len(vals)) + 0.3)
        for k, y in vals:
            idx.setdefault(k, len(idx))
        obs.append((hid, vals, w))
    ratings = {r["num"]: {"rating": 0.0, "evidence": 0.0} for r in runners}
    if obs:
        H = len(idx)
        rows_A, ys, ws = [], [], []
        evidence = defaultdict(float)
        for hid, vals, w in obs:
            n = len(vals)
            ybar = sum(y for _, y in vals) / n
            for k, y in vals:
                a = np.zeros(H)
                for k2, _ in vals:
                    a[idx[k2]] -= 1.0 / n
                a[idx[k]] += 1.0
                rows_A.append(a); ys.append(y - ybar); ws.append(w)
                evidence[k] += w
        A, y, w = np.array(rows_A), np.array(ys), np.sqrt(np.array(ws))
        Aw, yw = A * w[:, None], y * w
        r = np.linalg.solve(Aw.T @ Aw + RIDGE * np.eye(H), Aw.T @ yw)
        for rr in runners:
            k = rr["horse_key"]
            if k in idx:
                ratings[rr["num"]] = {"rating": float(r[idx[k]]), "evidence": float(evidence[k])}

    # ---------- 1. confrontations directes ----------
    direct, pairs, h2h_sum, h2h_n = [], [], defaultdict(float), defaultdict(float)
    D = race.get("distance") or 0
    for hid, rows in results.items():
        hr = races[hid]
        by = {r["horse_key"]: r for r in rows if r["horse_key"] in today and r.get("code", "OK") == "OK"}
        ks = list(by)
        for i in range(len(ks)):
            for j in range(i + 1, len(ks)):
                a, b = by[ks[i]], by[ks[j]]
                edge = _pair_edge(a, b, hr, today, trot, D)
                ahead = _ahead(a, b, trot)                    # qui a réellement fini devant (course passée)
                if ahead is not None:
                    w, l = (a, b) if ahead else (b, a)
                    e_w = None if edge is None else (edge if ahead else -edge)   # avantage RECALCULÉ d'aujourd'hui pour w
                    pairs.append({"hid": hid, "a": today[w["horse_key"]]["num"], "b": today[l["horse_key"]]["num"],
                                  "a_name": today[w["horse_key"]]["name"], "b_name": today[l["horse_key"]]["name"],
                                  "date": hr["date"], "hippodrome": hr["hippodrome"], "dist": hr["distance"],
                                  "place_a": w.get("place"), "place_b": l.get("place"),
                                  "edge_a": None if e_w is None else round(e_w, 2), "unit": "s" if trot else "L"})
                if edge is None:
                    continue
                if edge < 0:
                    a, b, edge = b, a, -edge
                A, B = today[a["horse_key"]], today[b["horse_key"]]
                unit = "s" if trot else "L"
                sig = min(1.0, edge / (0.6 if trot else 1.5))   # écart « significatif »
                rec = 0.5 ** (_days(race["date"], hr["date"]) / HALF_LIFE_DAYS)
                h2h_sum[A["num"]] += sig * rec; h2h_sum[B["num"]] -= sig * rec
                h2h_n[A["num"]] += rec; h2h_n[B["num"]] += rec
                direct.append({
                    "a": A["num"], "b": B["num"], "a_name": A["name"], "b_name": B["name"],
                    "date": hr["date"], "hippodrome": hr["hippodrome"], "dist": hr["distance"],
                    "place_a": a.get("place"), "place_b": b.get("place"),
                    "edge_today": round(edge, 2), "unit": unit,
                    "text": (f"{A['name']} ({a.get('place')}e) devant {B['name']} ({b.get('place')}e) le "
                             f"{hr['date']} à {hr['hippodrome']} ({hr['distance']} m) ; "
                             f"avantage recalculé pour aujourd'hui : {edge:.2f}{unit}")})
    direct.sort(key=lambda d: (d["date"]), reverse=True)
    pairs.sort(key=lambda p: p["date"], reverse=True)
    h2h = {r["num"]: (h2h_sum[r["num"]] / h2h_n[r["num"]] if h2h_n[r["num"]] else 0.0) for r in runners}
    meetings, with_history = _meetings(results, races, today, pairs)
    chains = _chains(results, races, today, runners, pairs, trot)
    missing = sorted({c["via_key"] for c in chains if c["via"] == c["via_key"]})
    if missing:                                    # nom absent de l'historique : on le retrouve parmi nos partants connus
        ph = ",".join("?" * len(missing))
        known = {r["horse_key"]: r["name"] for r in conn.execute(
            f"SELECT horse_key, MAX(name) name FROM runners WHERE horse_key IN ({ph}) AND name IS NOT NULL GROUP BY horse_key", missing)}
        for c in chains:
            c["via"] = known.get(c["via_key"], c["via"])
    return {"ratings": ratings, "direct": direct, "h2h": h2h, "pairs": pairs, "chains": chains,
            "meetings": meetings, "with_history": with_history}


def _meetings(results, races, today, pairs):
    """Rencontres SANS ordre exploitable entre deux partants du jour (deux non-classés, incident DQ/arrêté/tombé…).
    Elles ne font pas une ligne (on ne sait pas qui a fini devant), mais elles prouvent que les deux chevaux se sont croisés :
    « Aucune ligne » ne doit donc pas s'afficher pour eux. Retourne aussi les partants qui ont au moins une course connue."""
    known = {(frozenset((p["a"], p["b"])), p["hid"]) for p in pairs}
    out, seen = [], set()
    for hid, rows in results.items():
        here = [r for r in rows if r["horse_key"] in today]
        seen.update(today[r["horse_key"]]["num"] for r in here)
        hr = races[hid]
        for i in range(len(here)):
            for j in range(i + 1, len(here)):
                a, b = here[i], here[j]
                na, nb = today[a["horse_key"]]["num"], today[b["horse_key"]]["num"]
                if (frozenset((na, nb)), hid) in known:
                    continue
                out.append({"a": na, "b": nb, "a_name": today[a["horse_key"]]["name"], "b_name": today[b["horse_key"]]["name"],
                            "date": hr["date"], "hippodrome": hr["hippodrome"], "dist": hr["distance"],
                            "place_a": a.get("place"), "place_b": b.get("place"),
                            "code_a": a.get("code") or "OK", "code_b": b.get("code") or "OK"})
    out.sort(key=lambda m: m["date"], reverse=True)
    return out, sorted(seen)


def _ahead(a, b, trot):
    """True si a a fini devant b dans cette course passée, False si derrière, None si indéterminable."""
    pa, pb = a.get("place"), b.get("place")
    if pa and pb and pa != pb:
        return pa < pb
    if pa and not pb:
        return True
    if pb and not pa:
        return False
    ka, kb = ((a.get("rk"), b.get("rk")) if trot else (a.get("margin"), b.get("margin")))
    if ka is None or kb is None or ka == kb:
        return None
    return ka < kb


def _contenders(ok, trot):
    """Chevaux « dans le coup » d'une course passée : Top 5, ou très proches du vainqueur (écart en longueurs au plat/obstacle,
    en s/km de réduction kilométrique au trot). Les accessits lointains ne servent pas de maillon."""
    out = set()
    if trot:
        rks = [r["rk"] for r in ok if r.get("rk")]
        best = min(rks) if rks else None
    for r in ok:
        pl = r.get("place")
        if pl and pl <= LINK_TOP_N:
            out.add(r["horse_key"])
        elif trot and best is not None and r.get("rk") and r["rk"] - best <= LINK_MAX_RK_GAP:
            out.add(r["horse_key"])
        elif not trot and r.get("margin") is not None and r["margin"] <= LINK_MAX_MARGIN_L:
            out.add(r["horse_key"])
    return out


def _chains(results, races, today, runners, direct_pairs, trot, per_horse=6):
    """Lignes indirectes A > B > X : A a battu B (course 1), B a battu X (course 2), A et X étant des partants du jour.
    B peut être un cheval qui ne court pas aujourd'hui. Les paires ayant une confrontation directe sont écartées."""
    nums = {k: v["num"] for k, v in today.items() if k != "_dist"}
    beat, lost = defaultdict(list), defaultdict(dict)       # beat[w] = [(l, hid)] ; lost[l][w] = (hid)
    names = {}
    for hid, rows in results.items():
        ok = [r for r in rows if r.get("code", "OK") == "OK"]
        for r in ok:
            if r.get("name"):
                names.setdefault(r["horse_key"], r["name"])
        close = _contenders(ok, trot)                       # clés des chevaux « dans le coup » dans cette course
        for i in range(len(ok)):
            for j in range(i + 1, len(ok)):
                w = _ahead(ok[i], ok[j], trot)
                if w is None:
                    continue
                win, los = (ok[i], ok[j]) if w else (ok[j], ok[i])
                kw, kl = win["horse_key"], los["horse_key"]
                # le battu sert de maillon dans A > B (course 1), le vainqueur dans B > X (course 2) : on écarte les accessits lointains
                if kl in close:
                    beat[kw].append((kl, hid))
                if kw in close:
                    lost[kl].setdefault(kw, []).append(hid)
    by_mid = defaultdict(list)                              # B -> [(X, course)] : partants du jour battus par B (index, évite la double boucle)
    for kx in nums:
        for mid, hs in lost.get(kx, {}).items():
            by_mid[mid].extend((kx, h2) for h2 in hs)
    direct = {frozenset((p["a"], p["b"])) for p in direct_pairs}
    out = defaultdict(list)
    for ka, na in nums.items():
        for mid, h1 in beat.get(ka, []):
            if mid == ka:
                continue
            for kx, h2 in by_mid.get(mid, ()):
                nx = nums[kx]
                if kx == ka or frozenset((na, nx)) in direct or h2 == h1:
                    continue
                r1, r2 = races[h1], races[h2]
                out[(na, nx)].append({
                    "a": na, "x": nx, "via_key": mid, "via_num": nums.get(mid),
                    "via": names.get(mid) or (today[mid]["name"] if mid in today else mid),
                    "d1": r1["date"], "h1": r1["hippodrome"], "dist1": r1["distance"],
                    "d2": r2["date"], "h2": r2["hippodrome"], "dist2": r2["distance"]})
    chains = []
    for lst in out.values():                      # au plus 2 chaînes par couple, les plus récentes
        lst.sort(key=lambda c: min(c["d1"], c["d2"]), reverse=True)
        chains.extend(lst[:2])
    chains.sort(key=lambda c: min(c["d1"], c["d2"]), reverse=True)
    return chains


def _pair_edge(a, b, hr, today, trot, D):
    """Avantage de a sur b aujourd'hui (positif = a favori), None si info insuffisante."""
    ta, tb = today[a["horse_key"]], today[b["horse_key"]]
    if trot:
        if not a.get("rk") or not b.get("rk"):
            return None
        dd = D - (hr.get("distance") or D)
        rka = a["rk"] + YIELD_S_PER_KM_PER_100M * dd / 100.0
        rkb = b["rk"] + YIELD_S_PER_KM_PER_100M * dd / 100.0
        return (rkb * (D + tb["extra"]) - rka * (D + ta["extra"])) / 1000.0
    if a.get("margin") is None or b.get("margin") is None:
        return None
    edge = b["margin"] - a["margin"]
    if all(x.get("weight") for x in (a, b)) and ta.get("weight") and tb.get("weight"):
        edge += ((a["weight"] - b["weight"]) - (ta["weight"] - tb["weight"])) / kg_per_length(hr.get("distance"))
    return edge
