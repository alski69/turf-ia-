"""Méthode experte (bloc séparé, lecture seule) : ne modifie ni nos probabilités, ni notre classement, ni les rôles.

Pour chaque course :
 1. Base        : les 3 favoris du marché (3 cotes les plus basses). Un favori sans AUCUNE référence comparable
                  (même discipline, distance à ±300 m, même type de piste quand il est connu ; le terrain n'est pas un critère)
                  est « exclu du top » : il dispute le tournoi mais ne peut pas finir dans les 3 premiers de la méthode.
 2. Cohérence   : a-t-il déjà couru sur le même hippodrome (ou une piste équivalente : même discipline, même type de piste)
                  à ±300 m ? Avec quels résultats ?
 3. Facteur humain : tandem cheval/jockey, cheval/entraîneur, duo jockey/entraîneur (12 mois), forme du jockey (90 j).
 4. Lignes      : confrontations directes (avantage recalculé pour aujourd'hui) puis indirectes (A > B > X) face aux autres partants.
 5. Tournoi     : chaque favori affronte chaque autre partant (et les autres favoris) en duel. Probabilité de duel :
                  lignes directes si elles existent, sinon ligne indirecte, sinon notre modèle (rapport des probabilités),
                  ajustée par le facteur humain et la cohérence. Classement final par un modèle de Bradley-Terry
                  (forces ajustées sur les seuls duels disputés, avec un léger rappel vers notre modèle pour rester stable).
Les réglages (échelles, bonus) sont fixés à la main : la méthode est mesurée par backtest avant d'être crue.
"""
from __future__ import annotations
import math
from datetime import date, timedelta

from .features import _history, _shrunk
from .lines import HALF_LIFE_DAYS

DIST_TOL = 300
SCALE = {"L": 1.5, "s": 1.0}            # avantage (longueurs / secondes) qui donne ~73 % de chances au duel
IND_P = 0.60                            # une ligne indirecte favorable vaut 60 % au duel
W_LINES = 0.65                          # poids des lignes face au modèle quand elles existent
PRIOR = 0.15                            # rappel vers notre modèle dans Bradley-Terry


def _days(a, b):
    return abs((date.fromisoformat(a) - date.fromisoformat(b)).days)


def _logit(p):
    p = min(max(p, 1e-4), 1 - 1e-4)
    return math.log(p / (1 - p))


def _sig(x):
    return 1 / (1 + math.exp(-x))


def _rate(conn, where, args):
    q = conn.execute(f"""SELECT COUNT(*) n, COALESCE(SUM(finish_pos<=3),0) p, COALESCE(SUM(finish_pos=1),0) w
        FROM runners JOIN races USING(race_id) WHERE {where} AND finish_pos IS NOT NULL AND runners.status='PARTANT'""", args).fetchone()
    return {"n": q["n"], "top3": q["p"], "wins": q["w"]}


# ------------------------------------------------------------ 1 + 2 : références et cohérence
def references(hist, race):
    disc, D, hip, tt = race["discipline"], race.get("distance") or 0, race.get("hippodrome"), race.get("track_type")
    same = [h for h in hist if h.get("discipline") == disc and D and h.get("distance") and abs(h["distance"] - D) <= DIST_TOL
            and (not tt or not h.get("track_type") or h["track_type"] == tt)]
    track = [h for h in same if h.get("hippodrome") == hip]
    equiv = [h for h in same if h.get("hippodrome") != hip]
    ok = lambda h: h.get("code", "OK") == "OK" and h.get("place")
    summ = lambda L: {"n": len(L), "top3": sum(1 for h in L if ok(h) and h["place"] <= 3), "wins": sum(1 for h in L if ok(h) and h["place"] == 1),
                      "best": min((h["place"] for h in L if ok(h)), default=None),
                      "last": None if not L else {"date": L[0]["date"], "hippodrome": L[0]["hippodrome"], "dist": L[0]["distance"],
                                                  "place": L[0].get("place"), "code": L[0].get("code") or "OK"}}
    n = len(same)
    coherence = "ok" if track else "équivalent" if equiv else "aucune"
    return {"has_reference": n > 0, "coherence": coherence, "same_track": summ(track), "equivalent": summ(equiv),
            "rate": None if not n else round(_shrunk(sum(1 for h in same if ok(h) and h["place"] <= 3), n, 0.3, 3), 3)}


# ------------------------------------------------------------ 3 : facteur humain
def human(conn, race, r):
    d0, disc = race["date"], race["discipline"]
    y1 = (date.fromisoformat(d0) - timedelta(days=365)).isoformat()
    d90 = (date.fromisoformat(d0) - timedelta(days=90)).isoformat()
    k, j, t = r["horse_key"], r.get("jockey"), r.get("trainer")
    out = {"jockey": j, "trainer": t,
           "tandem": _rate(conn, "horse_key=? AND jockey=? AND date<?", (k, j, d0)) if j else None,
           "horse_trainer": _rate(conn, "horse_key=? AND trainer=? AND date<?", (k, t, d0)) if t else None,
           "jockey_trainer": _rate(conn, "jockey=? AND trainer=? AND date<? AND date>=?", (j, t, d0, y1)) if j and t else None,
           "jockey90": _rate(conn, "jockey=? AND discipline=? AND date<? AND date>=?", (j, disc, d0, d90)) if j else None}
    # habitude : part des courses de l'entraîneur (12 mois) montées par ce jockey
    if j and t:
        tot = _rate(conn, "trainer=? AND date<? AND date>=?", (t, d0, y1))["n"]
        out["habit"] = None if not tot else round(out["jockey_trainer"]["n"] / tot, 3)
    # indice humain : écarts lissés à la moyenne (0,27 dans les 3), bornés
    s = 0.0
    if out["tandem"]:
        s += 0.5 * (_shrunk(out["tandem"]["top3"], out["tandem"]["n"], 0.27, 3) - 0.27)
    if out["jockey_trainer"]:
        s += 0.3 * (_shrunk(out["jockey_trainer"]["top3"], out["jockey_trainer"]["n"], 0.27, 8) - 0.27)
    if out["jockey90"]:
        s += 0.2 * (_shrunk(out["jockey90"]["top3"], out["jockey90"]["n"], 0.27, 20) - 0.27)
    out["score"] = round(max(-0.15, min(0.15, s)), 3)
    return out


# ------------------------------------------------------------ 4 : lignes d'un couple
def duel_lines(a, b, line_data, today):
    """-> (probabilité que a batte b d'après les lignes, preuves) ; (None, preuves) sans ligne."""
    ev, num, den = [], 0.0, 0.0
    for p in line_data.get("pairs", []):
        if {p["a"], p["b"]} != {a, b}:
            continue
        w = 0.5 ** (_days(today, p["date"]) / HALF_LIFE_DAYS)
        e = p.get("edge_a")
        e = (e if p["a"] == a else -e) if e is not None else (1.0 if p["a"] == a else -1.0) * SCALE.get(p.get("unit") or "L", 1.5)
        num += w * e / SCALE.get(p.get("unit") or "L", 1.5); den += w
        ev.append({"type": "directe", "date": p["date"], "hippodrome": p["hippodrome"], "dist": p["dist"],
                   "winner": p["a"], "edge": p.get("edge_a"), "unit": p.get("unit")})
    if den:
        return _sig(num / den), ev[:3]
    up = [c for c in line_data.get("chains", []) if c["a"] == a and c["x"] == b]
    down = [c for c in line_data.get("chains", []) if c["a"] == b and c["x"] == a]
    if up or down:
        p = IND_P if len(up) > len(down) else 1 - IND_P if len(down) > len(up) else 0.5
        ev = [{"type": "indirecte", "via": c["via"], "d1": c["d1"], "d2": c["d2"], "winner": c["a"]} for c in (up + down)[:2]]
        return p, ev
    return None, []


# ------------------------------------------------------------ 5 : tournoi + Bradley-Terry
def bradley_terry(nums, duels, prior, iters=200):
    """duels : [(i, j, p_i_bat_j)] ; prior : {num: p_modèle}. -> {num: proba de victoire}."""
    pi = {n: max(prior.get(n, 1e-3), 1e-3) for n in nums}
    for _ in range(iters):
        new = {}
        for n in nums:
            wins = PRIOR * prior.get(n, 1e-3) * len(nums)
            den = PRIOR * len(nums)
            for i, j, p in duels:
                if n == i:
                    wins += p; den += 1 / (pi[i] + pi[j])
                elif n == j:
                    wins += 1 - p; den += 1 / (pi[i] + pi[j])
            new[n] = max(wins / den, 1e-6)
        s = sum(new.values())
        pi = {n: v / s for n, v in new.items()}
    return pi


def analyse(conn, race, rrows, out_runners, line_data):
    by = {r["num"]: r for r in rrows}
    if len(by) < 2:
        return None
    priced = sorted((d["odds"], d["num"]) for d in out_runners if d.get("odds") and d["num"] in by)
    model = {d["num"]: d["p_win"] for d in out_runners}
    # favoris : les cotes les plus basses (1, 2 ou 3 selon ce qui est coté) ; sans aucune cote, nos 3 premiers
    if priced:
        source, favs = "market", [n for _, n in priced[:3]]
    else:
        source, favs = "model", [d["num"] for d in sorted(out_runners, key=lambda d: d["rank"]) if d["num"] in by][:3]
    hist = _history(conn, [by[n]["horse_key"] for n in favs if n in by], race["date"])
    fav_info = []
    for rank, n in enumerate(favs, 1):
        r = by.get(n)
        if not r:
            continue
        ref = references(hist.get(r["horse_key"], []), race)
        hum = human(conn, race, r)
        fav_info.append({"num": n, "name": r["name"], "odds": dict((b, a) for a, b in priced).get(n), "fav_rank": rank,
                         "excluded": not ref["has_reference"], "reference": ref, "human": hum})
    # tournoi : chaque favori contre tous les autres partants (et les autres favoris)
    duels, detail, played = [], {}, set()
    for f in fav_info:
        a = f["num"]
        bonus = f["human"]["score"] + {"ok": 0.05, "équivalent": 0.0, "aucune": -0.10}[f["reference"]["coherence"]]
        rec = []
        for b in sorted(by):
            if b == a or frozenset((a, b)) in played:
                continue                                         # chaque duel entre favoris n'est joué qu'une fois
            played.add(frozenset((a, b)))
            pm = model[a] / (model[a] + model[b])
            pl, ev = duel_lines(a, b, line_data, race["date"])
            p = pm if pl is None else W_LINES * pl + (1 - W_LINES) * pm
            p = _sig(_logit(p) + 2 * bonus)
            duels.append((a, b, p))
            rec.append({"vs": b, "vs_name": by[b]["name"], "p": round(p, 3), "source": "modèle" if pl is None else ev[0]["type"],
                        "evidence": ev})
        detail[str(a)] = rec
        f["duels_won"] = round(sum(1 for d in rec if d["p"] > 0.5), 1)
        f["duels"] = len(rec)
        f["lines"] = {"direct": sum(1 for d in rec if d["source"] == "directe"), "indirect": sum(1 for d in rec if d["source"] == "indirecte")}
    nums = sorted(by)
    bt = bradley_terry(nums, duels, model)
    excluded = {f["num"] for f in fav_info if f["excluded"]}
    order = sorted(nums, key=lambda n: -bt[n])
    top = [n for n in order if n not in excluded][:3]
    ranking = [{"num": n, "name": by[n]["name"], "p": round(bt[n], 4), "fav": n in favs, "excluded": n in excluded} for n in order]
    return {"source": source, "favorites": fav_info, "ranking": ranking, "top3": top, "duels": detail}
