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

ODDS_MIN, ODDS_MAX = 8.0, 25.0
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


def _eligible(d):
    return bool(d.get("odds")) and ODDS_MIN <= d["odds"] <= ODDS_MAX


def _veto(d, z, x):
    """Raison d'écarter le cheval, ou None."""
    if z.get("dq_rate", 0) < -0.5:
        return "risque de disqualification (fautes d'allure fréquentes)"
    if x and (x.get("unraced") or (x.get("nb_races") or 0) == 0):
        return "inédit : aucune référence"
    if d.get("odds_trend") == "up" and d.get("odds", 0) > 18:
        return "cote qui s'envole (le marché l'abandonne)"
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
    """Rejoue la règle sur les courses RÉELLES terminées -> taux observés par nombre minimal de signaux."""
    if not real_ids:
        return {"base": {"n": 0}, "by_min": {}}
    rows = db.rows(conn, """SELECT x.race_id, x.odds, x.odds_ref, x.finish_pos, x.unraced, x.nb_races, p.p_win, p.rank, p.z_json
                            FROM runners x JOIN races r USING(race_id) JOIN predictions p ON p.race_id=x.race_id AND p.num=x.num
                            WHERE r.status='SETTLED' AND x.status='PARTANT' AND x.odds IS NOT NULL AND x.odds BETWEEN ? AND ?""",
                   (ODDS_MIN, ODDS_MAX))
    base = {"n": 0, "placed": 0, "win": 0}
    cum = {k: {"n": 0, "placed": 0, "win": 0} for k in range(MIN_SIGNALS, len(SIGNALS) + 1)}
    for r in rows:
        if r["race_id"] not in real_ids:
            continue
        z = json.loads(r["z_json"] or "{}")
        ref = r["odds_ref"]
        d = {"rank": r["rank"], "p_win": r["p_win"], "odds": r["odds"],              "odds_trend": None if not ref else "down" if r["odds"] < ref * 0.9 else "up" if r["odds"] > ref * 1.1 else "flat"}
        placed = r["finish_pos"] is not None and r["finish_pos"] <= 3
        win = r["finish_pos"] == 1
        base["n"] += 1; base["placed"] += placed; base["win"] += win
        if _veto(d, z, {"unraced": r["unraced"], "nb_races": r["nb_races"]}):
            continue
        s = len(score(d, z))
        for k in cum:
            if s >= k:
                cum[k]["n"] += 1; cum[k]["placed"] += placed; cum[k]["win"] += win
    out = {}
    for k, v in cum.items():
        lo, hi = wilson(v["placed"], v["n"])
        out[k] = {**v, "placed_rate": v["placed"] / v["n"] if v["n"] else None, "lo": lo, "hi": hi,
                  "win_rate": v["win"] / v["n"] if v["n"] else None}
    return {"base": {**base, "placed_rate": base["placed"] / base["n"] if base["n"] else None,
                     "win_rate": base["win"] / base["n"] if base["n"] else None}, "by_min": out}


def analyse(race, runners, zmap, rrows, fav_lines, calib):
    """runners : chevaux exportés (triés par rang) ; zmap : {num: z} ; rrows : {num: ligne runners} ; calib : calibration()."""
    priced = [d for d in runners if d.get("odds")]
    if len(priced) < max(3, int(0.8 * len(runners))):
        return {"status": "no_odds", "note": "Cotes pas assez complètes : le bloc apparaît dès qu'elles sont publiées."}
    by_vs = (fav_lines or {}).get("by_num") or {}
    cands = []
    for d in runners:
        if not _eligible(d):
            continue
        z = zmap.get(d["num"]) or {}
        veto = _veto(d, z, rrows.get(d["num"]))
        hit = score(d, z)
        if veto or len(hit) < MIN_SIGNALS:
            continue
        st = (by_vs.get(str(d["num"])) or {}).get("status")
        bonus = ["a battu le favori (ligne directe)"] if st == "BEAT_DIRECT" else ["a battu le favori (ligne indirecte)"] if st == "BEAT_INDIRECT" else []
        cal = calib.get("by_min", {}).get(len(hit)) or {}
        cands.append({"num": d["num"], "name": d["name"], "odds": d["odds"], "rank": d.get("rank"), "score": len(hit),
                      "signals": [lab for k, lab, _ in SIGNALS if k in hit], "bonus": bonus,
                      "measured": {"n": cal.get("n", 0), "placed_rate": cal.get("placed_rate"), "lo": cal.get("lo"), "hi": cal.get("hi"),
                                   "win_rate": cal.get("win_rate"), "enough": cal.get("n", 0) >= MIN_N}})
    cands.sort(key=lambda c: (-c["score"], -len(c["bonus"]), c["odds"]))
    b = calib.get("base", {})
    return {"status": "ok", "candidates": cands[:3], "max_score": len(SIGNALS), "min_score": MIN_SIGNALS,
            "base": {"n": b.get("n", 0), "placed_rate": b.get("placed_rate"), "win_rate": b.get("win_rate")}}
