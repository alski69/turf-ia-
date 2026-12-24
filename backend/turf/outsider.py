"""Bloc « Outsiders » : bloc ISOLÉ, en lecture seule. Ne modifie ni probabilités, ni classement, ni rôles.

Idée : un outsider (cote 8 à 25) n'est retenu que s'il réunit PLUSIEURS signaux indépendants, vus par des « experts » différents :
  valeur (handicapeur), vitesse (chrono), régularité (placé), aptitude distance/piste, entourage (entraîneur/jockey/ferrure),
  marché (cote qui baisse), et il est écarté s'il présente un risque (disqualification, inédit, données trop pauvres).
Les lignes (a battu le favori) sont affichées en « bonus » mais n'entrent pas dans le score (on ne peut pas les rejouer sur le passé).

HONNÊTETÉ : aucun outsider n'est « sûr ». La probabilité affichée n'est PAS promise, elle est MESURÉE : on rejoue exactement la même
règle sur nos courses RÉELLES déjà terminées (pronostic publié avant le départ) et on montre le taux observé (placé / gagnant),
avec son intervalle à 95 % et le nombre de cas. Tant que l'échantillon est trop petit, c'est écrit."""
from __future__ import annotations
import json, math
from . import db

ODDS_MIN = 8.0                       # aucun plafond : on cherche aussi à 40, 60, 80 contre 1 (le marché ne décide pas seul)
BANDS = [("8-25", 8, 25), ("25-50", 25, 50), ("50+", 50, 10 ** 6), ("sans cote", None, None)]
MIN_SIGNALS = 4                      # nombre minimal de signaux pour être proposé
MIN_N = 30                           # en dessous, la mesure est jugée insuffisante

# (clé, libellé, test(d, z)) — d : cheval exporté (rank, p_win, odds, odds_trend…), z : variables du modèle (écarts-types)
SIGNALS = [
    ("rang", "bien classé par notre modèle (≤ 6ᵉ)", lambda d, z: (d.get("rank") or 99) <= 6),
    ("valeur", "plus de chances que ne le dit la cote (valeur ≥ 1,3)", lambda d, z: d.get("odds") and d["p_win"] * d["odds"] >= 1.3),
    ("vitesse", "bon chrono (meilleure réduction km / à cette distance)", lambda d, z: max(z.get("rk_best", 0), z.get("rk_dist", 0)) > 0.5),
    ("regularite", "souvent placé", lambda d, z: z.get("place_rate", 0) > 0.5),
    ("aptitude", "adapté à la distance / la piste", lambda d, z: z.get("dist_apt", 0) > 0.5 or z.get("track_apt", 0) > 0.3),
    ("entourage", "entourage en forme (entraîneur / jockey / ferrure)", lambda d, z: z.get("trainer_rate", 0) > 0.5 or z.get("jockey_rate", 0) > 0.5 or z.get("shoe_d4", 0) > 0.3),
    ("marche", "cote en baisse (l'argent arrive)", lambda d, z: d.get("odds_trend") == "down"),
]
KEYS = [k for k, _, _ in SIGNALS]


def band(d):
    """Tranche de cote du cheval, ou None s'il n'est pas un outsider potentiel (favoris et cotes basses exclus)."""
    o = d.get("odds")
    if not o:
        return "sans cote" if (d.get("rank") or 0) >= 4 else None      # sans cote : on part de notre classement (4ᵉ et au-delà)
    return next((b for b, lo, hi in BANDS if lo is not None and lo <= o < hi), None)


def _veto(d, z, x):
    """Raison d'écarter le cheval, ou None."""
    if z.get("dq_rate", 0) < -0.5:
        return "risque de disqualification (fautes d'allure fréquentes)"
    if x and (x.get("unraced") or (x.get("nb_races") or 0) == 0):
        return "inédit : aucune référence"
    return None


def score(d, z):
    hit = [k for k, _, f in SIGNALS if f(d, z)]
    return hit


def wilson(k, n, zc=1.96):
    if n == 0:
        return (0.0, 1.0)
    p = k / n
    den = 1 + zc * zc / n
    c = (p + zc * zc / (2 * n)) / den
    h = zc * math.sqrt(p * (1 - p) / n + zc * zc / (4 * n * n)) / den
    return (max(0.0, c - h), min(1.0, c + h))


def calibration(conn, real_ids):
    """Rejoue la règle sur les courses RÉELLES terminées -> taux observés par tranche de cote et nombre minimal de signaux."""
    empty = {"base": {}, "by_min": {}}
    if not real_ids:
        return empty
    rows = db.rows(conn, """SELECT x.race_id, x.odds, x.odds_ref, x.finish_pos, x.unraced, x.nb_races, p.p_win, p.rank, p.z_json
                            FROM runners x JOIN races r USING(race_id) JOIN predictions p ON p.race_id=x.race_id AND p.num=x.num
                            WHERE r.status='SETTLED' AND x.status='PARTANT'""")
    base = {b: {"n": 0, "placed": 0, "win": 0} for b, _, _ in BANDS}
    cum = {b: {k: {"n": 0, "placed": 0, "win": 0} for k in range(MIN_SIGNALS, len(SIGNALS) + 1)} for b, _, _ in BANDS}
    for r in rows:
        if r["race_id"] not in real_ids:
            continue
        ref = r["odds_ref"]
        d = {"rank": r["rank"], "p_win": r["p_win"], "odds": r["odds"],
             "odds_trend": None if not (r["odds"] and ref) else "down" if r["odds"] < ref * 0.9 else "up" if r["odds"] > ref * 1.1 else "flat"}
        bd = band(d)
        if bd is None:
            continue
        z = json.loads(r["z_json"] or "{}")
        placed = r["finish_pos"] is not None and r["finish_pos"] <= 3
        win = r["finish_pos"] == 1
        base[bd]["n"] += 1; base[bd]["placed"] += placed; base[bd]["win"] += win
        if _veto(d, z, {"unraced": r["unraced"], "nb_races": r["nb_races"]}):
            continue
        sc = len(score(d, z))
        for k in cum[bd]:
            if sc >= k:
                cum[bd][k]["n"] += 1; cum[bd][k]["placed"] += placed; cum[bd][k]["win"] += win
    rate = lambda v, f: v[f] / v["n"] if v["n"] else None
    by_min = {}
    for bd, ks in cum.items():
        for k, v in ks.items():
            lo, hi = wilson(v["placed"], v["n"])
            by_min[f"{bd}|{k}"] = {**v, "placed_rate": rate(v, "placed"), "lo": lo, "hi": hi, "win_rate": rate(v, "win")}
    return {"base": {b: {**v, "placed_rate": rate(v, "placed"), "win_rate": rate(v, "win")} for b, v in base.items()}, "by_min": by_min}


def analyse(race, runners, zmap, rrows, fav_lines, calib):
    """runners : chevaux exportés (triés par rang) ; zmap : {num: z} ; rrows : {num: ligne runners} ; calib : calibration().
    Aucune cote maximale : un cheval à 60 contre 1 est étudié comme les autres, mais comparé à SA tranche de cote."""
    by_vs = (fav_lines or {}).get("by_num") or {}
    cands = []
    for d in runners:
        bd = band(d)
        if bd is None:
            continue
        z = zmap.get(d["num"]) or {}
        veto = _veto(d, z, rrows.get(d["num"]))
        hit = score(d, z)
        if veto or len(hit) < MIN_SIGNALS:
            continue
        st = (by_vs.get(str(d["num"])) or {}).get("status")
        bonus = ["a battu le favori (ligne directe)"] if st == "BEAT_DIRECT" else ["a battu le favori (ligne indirecte)"] if st == "BEAT_INDIRECT" else []
        cal = calib.get("by_min", {}).get(f"{bd}|{len(hit)}") or {}
        cands.append({"num": d["num"], "name": d["name"], "odds": d.get("odds"), "rank": d.get("rank"), "band": bd, "score": len(hit),
                      "signals": [lab for k, lab, _ in SIGNALS if k in hit], "bonus": bonus,
                      "measured": {"n": cal.get("n", 0), "placed_rate": cal.get("placed_rate"), "lo": cal.get("lo"), "hi": cal.get("hi"),
                                   "win_rate": cal.get("win_rate"), "enough": cal.get("n", 0) >= MIN_N}})
    cands.sort(key=lambda c: (-c["score"], -len(c["bonus"]), -(c["odds"] or 0)))
    return {"status": "ok", "candidates": cands[:3], "max_score": len(SIGNALS), "min_score": MIN_SIGNALS,
            "base": {b: {"n": v.get("n", 0), "placed_rate": v.get("placed_rate"), "win_rate": v.get("win_rate")} for b, v in (calib.get("base") or {}).items()}}


# « À surveiller » (attelé) : chevaux cotés 8 à 25 que notre classement met 7e ou plus loin, mais qui réunissent au moins 3 signaux.
# Mesure sur 1 001 courses d'attelé (2026-10-21 -> 2026-12-06, non utilisées pour trouver la règle) : 24,5 % placés (364 chevaux),
# contre 29,3 % pour nos étiquettes OUTSIDER. Pas d'effet net en plat, monté, obstacle : attelé seulement. Voir CHANGELOG_MOTEUR.md.
WATCH_DISC, WATCH_ODDS, WATCH_RANK, WATCH_SIGNALS = "ATTELE", (8.0, 25.0), 7, 3


def watch(race, runners, zmap, rrows):
    """Information à part, en lecture seule : ne modifie ni probabilités, ni classement, ni rôles. None hors attelé."""
    if race.get("discipline") != WATCH_DISC:
        return None
    if not any(d.get("odds") for d in runners):
        return {"status": "no_odds", "candidates": []}
    out = []
    for d in sorted(runners, key=lambda d: d.get("rank") or 99):
        if d.get("role") in ("BASE", "OUTSIDER") or not d.get("odds") or not WATCH_ODDS[0] <= d["odds"] < WATCH_ODDS[1] or (d.get("rank") or 0) < WATCH_RANK:
            continue
        z = zmap.get(d["num"]) or {}
        hit = score(d, z)
        if len(hit) < WATCH_SIGNALS or _veto(d, z, rrows.get(d["num"])):
            continue
        out.append({"num": d["num"], "name": d["name"], "odds": d["odds"], "rank": d["rank"], "signals": [lab for k, lab, _ in SIGNALS if k in hit]})
    return {"status": "ok", "candidates": out}
