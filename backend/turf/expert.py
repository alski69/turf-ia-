"""Méthode experte (bloc séparé, lecture seule) : ne modifie ni nos probabilités, ni notre classement, ni les rôles.

Pour chaque course :
 1. Base        : les 3 favoris du marché (3 cotes les plus basses). Un favori sans AUCUNE référence comparable
                  (même discipline, distance à ±300 m, même type de piste quand il est connu ; le terrain n'est pas un critère)
                  est « exclu du top » : il dispute le tournoi mais ne peut pas finir dans les 3 premiers de la méthode.
 2. Cohérence   : a-t-il déjà couru sur le même hippodrome (ou une piste équivalente : même discipline, même type de piste)
                  à ±300 m ? Avec quels résultats ?
 3. Facteur humain : tandem cheval/jockey, cheval/entraîneur, duo jockey/entraîneur (12 mois), forme du jockey (90 j).
 4. Lignes      : confrontations directes (avantage recalculé pour aujourd'hui) puis indirectes (A > B > X) face aux autres partants.
 5. Tournoi     : les 3 favoris ET tous les chevaux qui ont battu le 1er favori (en ligne directe ou indirecte) affrontent chacun
                  tous les autres partants en duel. Probabilité de duel :
                  lignes directes si elles existent, sinon ligne indirecte, sinon notre modèle (rapport des probabilités),
                  ajustée par le facteur humain et la cohérence des deux chevaux. Classement final par un modèle de Bradley-Terry
                  (forces ajustées sur les seuls duels disputés, avec un léger rappel vers notre modèle pour rester stable).
Les réglages (échelles, bonus) sont fixés à la main : la méthode est mesurée par backtest avant d'être crue.
"""
from __future__ import annotations
import math
from datetime import date, timedelta

from . import db
from .features import _history, _shrunk
from .lines import HALF_LIFE_DAYS

DIST_TOL = 300
SCALE = {"L": 1.5, "s": 1.0}            # avantage (longueurs / secondes) qui donne ~73 % de chances au duel
IND_P = 0.60                            # une ligne indirecte favorable vaut 60 % au duel
W_LINES = 0.65                          # poids des lignes face au modèle quand elles existent
PRIOR = 0.15                            # rappel vers notre modèle dans Bradley-Terry
CAP_L = 6.0                             # écart affiché plafonné à 6 longueurs (comme l'application principale)
S_PER_L = 0.18                          # trot : une longueur ≈ 0,18 s (2,4 m à ~1'13 au km)
COH_BONUS = {"ok": 0.05, "vincennes": 0.03, "équivalent": 0.0, "aucune": -0.05}


def to_lengths(edge, unit):
    """Écart exprimé en longueurs (le trot est mesuré en secondes, converties)."""
    if edge is None:
        return None
    return round(edge / S_PER_L, 1) if unit == "s" else round(edge, 1)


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
    """Contrôles de cohérence (affichés, n'excluent personne) : distance à ±300 m, même surface, hippodrome comparable
    (le même ; à l'attelé, Vincennes compte comme référence ; sinon un autre hippodrome de même surface)."""
    disc, D, hip, tt = race["discipline"], race.get("distance") or 0, race.get("hippodrome"), race.get("track_type")
    dist = [h for h in hist if h.get("discipline") == disc and D and h.get("distance") and abs(h["distance"] - D) <= DIST_TOL]
    same = [h for h in dist if not tt or not h.get("track_type") or h["track_type"] == tt]
    track = [h for h in same if db.hippo_key(h.get("hippodrome")) == db.hippo_key(hip)]
    vinc = [h for h in same if disc == "ATTELE" and "VINCENNES" in (h.get("hippodrome") or "").upper() and db.hippo_key(h.get("hippodrome")) != db.hippo_key(hip)]
    equiv = [h for h in same if db.hippo_key(h.get("hippodrome")) != db.hippo_key(hip) and h not in vinc]
    ok = lambda h: h.get("code", "OK") == "OK" and h.get("place")
    summ = lambda L: {"n": len(L), "top3": sum(1 for h in L if ok(h) and h["place"] <= 3), "wins": sum(1 for h in L if ok(h) and h["place"] == 1),
                      "best": min((h["place"] for h in L if ok(h)), default=None),
                      "last": None if not L else {"date": L[0]["date"], "hippodrome": L[0]["hippodrome"], "dist": L[0]["distance"],
                                                  "place": L[0].get("place"), "code": L[0].get("code") or "OK"}}
    n = len(same)
    coherence = "ok" if track else "vincennes" if vinc else "équivalent" if equiv else "aucune"
    return {"has_reference": n > 0, "coherence": coherence,
            "checks": {"distance": bool(dist), "surface": None if not tt else bool(same), "hippodrome": coherence},
            "same_track": summ(track), "vincennes": summ(vinc), "equivalent": summ(equiv), "distance_runs": summ(dist),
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
        ea = p.get("edge_a")
        ev.append({"type": "directe", "date": p["date"], "hippodrome": p["hippodrome"], "dist": p["dist"],
                   "winner": p["a"], "edge": ea, "unit": p.get("unit"),
                   "edge_L": to_lengths(None if ea is None else (ea if p["a"] == a else -ea), p.get("unit"))})   # vu du favori
    if den:
        ev.sort(key=lambda e: e["date"], reverse=True)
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


def beaters(ref, line_data, nums):
    """Partants qui ont battu `ref`, comme la case « À retenir » : {num: "directe" | "indirecte"} (la ligne directe prime)."""
    out = {c["a"]: "indirecte" for c in line_data.get("chains", []) if c["x"] == ref and c["a"] in nums}
    out.update({p["a"]: "directe" for p in line_data.get("pairs", []) if p["b"] == ref and p["a"] in nums})
    return out


def _line_summary(a, rec):
    """Lignes d'un cheval face aux autres partants. ahead : True devant, False derrière, None partagé (autant dans chaque sens)."""
    sense = lambda up, down: True if up > down else False if down > up else None
    direct, indirect = [], []
    for d in rec:
        if d["source"] == "directe":                              # écart moyen, en longueurs
            gaps = [e["edge_L"] for e in d["evidence"] if e.get("edge_L") is not None]
            up = sum(1 for e in d["evidence"] if e["winner"] == a)
            g = round(sum(gaps) / len(gaps), 1) if gaps else None
            direct.append({"vs": d["vs"], "vs_name": d["vs_name"],
                           "gap_L": None if g is None else max(-CAP_L, min(CAP_L, g)), "capped": g is not None and abs(g) > CAP_L,
                           "ahead": (g > 0) if g else sense(up, len(d["evidence"]) - up), "n": len(d["evidence"]), "last": d["evidence"][0]})
        elif d["source"] == "indirecte":                          # le SENS DES LIGNES, jamais la probabilité du duel (qui mêle notre modèle)
            indirect.append({"vs": d["vs"], "vs_name": d["vs_name"], "ahead": sense(d["line_p"], 0.5), "via": d["evidence"][0].get("via")})
    both = direct + indirect
    return {"direct": direct, "indirect": indirect,
            "beat": sum(1 for x in both if x["ahead"] is True), "lost": sum(1 for x in both if x["ahead"] is False)}


def group_tournament(conn, race, by, model, line_data, nums):
    """Tournoi limité aux chevaux de `nums`, entre eux (mêmes règles de duel que le tournoi complet).
    -> {num: {"group_rank", "group_won", "group_duels"}}."""
    hist = _history(conn, [by[n]["horse_key"] for n in nums], race["date"])
    bonus = {n: human(conn, race, by[n])["score"] + COH_BONUS[references(hist.get(by[n]["horse_key"], []), race)["coherence"]] for n in nums}
    duels, won = [], {n: 0 for n in nums}
    for i, a in enumerate(nums):
        for b in nums[i + 1:]:
            pm = model[a] / (model[a] + model[b])
            pl, _ = duel_lines(a, b, line_data, race["date"])
            p = pm if pl is None else W_LINES * pl + (1 - W_LINES) * pm
            p = _sig(_logit(p) + 2 * (bonus[a] - bonus[b]))
            duels.append((a, b, p))
            if p != 0.5:
                won[a if p > 0.5 else b] += 1
    bt = bradley_terry(nums, duels, model)
    return {n: {"group_rank": i + 1, "group_won": won[n], "group_duels": len(nums) - 1}
            for i, n in enumerate(sorted(nums, key=lambda n: -bt[n]))}


def analyse(conn, race, rrows, out_runners, line_data, better=(), crossed=None):
    by = {r["num"]: r for r in rrows}
    if len(by) < 2:
        return None
    priced = sorted((d["odds"], d["num"]) for d in out_runners if d.get("odds") and d["num"] in by)
    odds = {n: o for o, n in priced}
    model = {d["num"]: d["p_win"] for d in out_runners}
    nums = sorted(by)
    # favoris : les cotes les plus basses (1, 2 ou 3 selon ce qui est coté) ; sans aucune cote, nos 3 premiers
    if priced:
        source, favs = "market", [n for _, n in priced[:3]]
    else:
        source, favs = "model", [d["num"] for d in sorted(out_runners, key=lambda d: d["rank"]) if d["num"] in by][:3]
    won = beaters(favs[0], line_data, set(nums))                  # ceux qui ont battu le 1er favori disputent le tournoi au même titre que lui
    heads = favs + sorted(n for n in won if n not in favs)
    # résultat croisé : favoris + tous ceux qui ont battu L'UN des favoris (direct ou indirect) + ceux jugés meilleurs
    # qu'eux face aux adversaires communs (`crossed`) ; chacun affronte tous les partants, le podium sort de ce groupe
    if crossed is not None:
        extra_heads = set(crossed) | {n for f in favs for n in beaters(f, line_data, set(nums))}
        heads += sorted(n for n in extra_heads if n in by and n in model and n not in heads)
    hist = _history(conn, [by[n]["horse_key"] for n in heads], race["date"])
    refs = {n: references(hist.get(by[n]["horse_key"], []), race) for n in heads}
    hums = {n: human(conn, race, by[n]) for n in heads}
    bonus = {n: hums[n]["score"] + COH_BONUS[refs[n]["coherence"]] for n in heads}
    duels, detail, played = [], {}, set()
    for a in heads:
        rec = []
        for b in nums:
            if b == a:
                continue
            pm = model[a] / (model[a] + model[b])
            pl, ev = duel_lines(a, b, line_data, race["date"])
            p = pm if pl is None else W_LINES * pl + (1 - W_LINES) * pm
            p = _sig(_logit(p) + 2 * (bonus[a] - bonus.get(b, 0.0)))
            if frozenset((a, b)) not in played:                   # le classement ne compte chaque duel qu'une fois
                played.add(frozenset((a, b)))
                duels.append((a, b, p))
            rec.append({"vs": b, "vs_name": by[b]["name"], "p": round(p, 3), "source": "modèle" if pl is None else ev[0]["type"],
                        "line_p": None if pl is None else round(pl, 3), "evidence": ev})
        detail[str(a)] = rec
    bt = bradley_terry(nums, duels, model)
    order = sorted(nums, key=lambda n: -bt[n])
    pos = {n: i + 1 for i, n in enumerate(order)}
    score = lambda a: {"duels_won": sum(1 for d in detail[str(a)] if d["p"] > 0.5), "duels": len(detail[str(a)])}
    fav_info = []
    for rank, n in enumerate(favs, 1):
        rec, h = detail[str(n)], hums[n]["score"]
        fav_info.append({"num": n, "name": by[n]["name"], "odds": odds.get(n), "fav_rank": rank,
                         "excluded": False, "warning": None if refs[n]["has_reference"] else "aucune référence comparable",
                         "reference": refs[n], "human": hums[n], **score(n),
                         "lines": {"direct": sum(1 for d in rec if d["source"] == "directe"), "indirect": sum(1 for d in rec if d["source"] == "indirecte")},
                         "line_summary": _line_summary(n, rec), "human_level": 1 if h > 0.03 else -1 if h < -0.03 else 0})
    # tous ceux qui ont battu le 1er favori, dans l'ordre du tournoi : toujours affichés, quel que soit leur rang
    challengers = [{"num": n, "name": by[n]["name"], "odds": odds.get(n), "line": won[n], "fav": n in favs, "rank": pos[n], "p": round(bt[n], 4), **score(n),
                    **{k: v for k, v in _line_summary(n, detail[str(n)]).items() if k in ("beat", "lost")}} for n in order if n in won]
    # liste du bas : on ajoute ceux qui font mieux que le 1er favori face aux adversaires communs, puis tournoi ENTRE EUX
    # (n'entre pas dans le tournoi complet : podium, synthèse et classement ne changent pas)
    extra = [n for n in better if n in by and n not in won and n != favs[0]]
    challengers += [{"num": n, "name": by[n]["name"], "odds": odds.get(n), "line": "communs", "fav": n in favs, "rank": pos[n], "p": round(bt[n], 4), **score(n)} for n in extra]
    group = group_tournament(conn, race, by, model, line_data, [c["num"] for c in challengers])
    challengers = sorted(({**c, **group[c["num"]]} for c in challengers), key=lambda c: c["group_rank"])
    top = [n for n in order if crossed is None or n in heads][:3]
    ranking = [{"num": n, "name": by[n]["name"], "p": round(bt[n], 4), "fav": n in favs, "excluded": False} for n in order]
    # case de synthèse : un résumé par favori + le podium du tournoi
    synth = {"favorites": [{"num": f["num"], "name": f["name"], "fav_rank": f["fav_rank"], "odds": f["odds"],
                            "distance": f["reference"]["checks"]["distance"], "surface": f["reference"]["checks"]["surface"],
                            "hippodrome": f["reference"]["coherence"], "human": f["human_level"],
                            "beat": f["line_summary"]["beat"], "lost": f["line_summary"]["lost"],
                            "duels_won": f["duels_won"], "duels": f["duels"], "tournament_rank": pos[f["num"]],
                            "p": round(bt[f["num"]], 4)} for f in fav_info],
             "podium": [{"num": n, "name": by[n]["name"], "p": round(bt[n], 4), "fav": n in favs} for n in top]}
    return {"source": source, "favorites": fav_info, "challengers": challengers, "ranking": ranking, "top3": top, "duels": detail, "synthesis": synth}


# ------------------------------------------------------------ favoris choisis à la main (courses étrangères)
def choice_data(conn, race, rrows, out_runners, line_data):
    """Tout ce qu'il faut pour que l'application rejoue le tournoi sur TROIS favoris saisis sur le téléphone.
    Lecture seule : ne modifie ni probabilités, ni classement, ni la méthode experte existante."""
    by = {r["num"]: r for r in rrows}
    model = {d["num"]: d["p_win"] for d in out_runners if d["num"] in by}
    nums = sorted(model)
    if len(nums) < 2:
        return None
    hist = _history(conn, [by[n]["horse_key"] for n in nums], race["date"])
    horses = {}
    for n in nums:
        r = by[n]
        ref = references(hist.get(r["horse_key"], []), race)
        hum = human(conn, race, r)
        horses[str(n)] = {"name": r["name"], "model": model[n], "reference": ref, "human": hum,
                          "bonus": hum["score"] + COH_BONUS[ref["coherence"]]}
    pairs = {}
    for i, a in enumerate(nums):
        for b in nums[i + 1:]:
            pm = model[a] / (model[a] + model[b])
            pl, ev = duel_lines(a, b, line_data, race["date"])
            pairs[f"{a}-{b}"] = {"p": pm if pl is None else W_LINES * pl + (1 - W_LINES) * pm,
                                 "source": "modèle" if pl is None else ev[0]["type"], "line_p": pl, "evidence": ev}
    won = {str(n): {str(k): v for k, v in beaters(n, line_data, set(nums)).items()} for n in nums}      # qui a battu qui : le 1er favori saisi peut être n'importe lequel
    return {"horses": horses, "pairs": pairs, "beaten_by": won, "prior": PRIOR, "cap": CAP_L}
