"""Détection d'opportunités : bloc ISOLÉ, en lecture seule (expérimental).

Ne modifie JAMAIS les probabilités, le classement, les rôles (Base/Outsider/Tocard) ni les poids appris.
Il lit la base et le pronostic déjà calculé, et ajoute une analyse à côté, en 4 axes :

  1. cross_compare  : comparaison croisée des poursuivants du favori via leurs ADVERSAIRES COMMUNS,
                      sur tout l'historique connu (540 j, pas seulement les 2 dernières courses).
                      Pour un adversaire O battu/battant les deux : delta = rel(C, O) - rel(F, O)
                        galop : rel = (marge_O - marge_h) + (poids_h - poids_O) / kg_par_longueur   (en longueurs, à poids égaux)
                                puis correction des poids du jour : - (poids_C - poids_F) / kg_par_longueur(distance du jour)
                        trot  : rel = rk_O - rk_h (s/km, positif = h plus rapide), puis correction du recul du jour.
                      Pondération par l'ancienneté (demi-vie 150 j, la plus ancienne des deux courses compte).
  2. triggers       : déclencheurs dynamiques (changement de ferrure, de jockey/driver), pondérés par la réussite
                      passée du cheval DANS LA MÊME CONFIGURATION (même ferrure, même tandem…), lissée vers la moyenne.
  3. race_profile   : niveau de risque de la course (lot, handicap, obstacle, terrain, départ volté…) et
                      adéquation de chaque partant au profil (distance, hippodrome/configuration, terrain).
                      Sert à corriger la « valeur » (rapport proba modèle / proba marché) : value_adj.
  4. vulnerability  : indice 0-100 de vulnérabilité du favori, et liste d'opportunités (poursuivants à forte valeur).

Les cotes ne servent ici qu'à désigner le favori et à mesurer la valeur ; nos probabilités restent calculées sans elles.
Les seuils et pondérations sont fixés à la main (non calibrés) : affiché « expérimental » dans l'application.
"""
from __future__ import annotations
from collections import defaultdict
from datetime import date, timedelta

from . import db, shoes, lines as L
from . import music as mu
from .config import going_score
from .db import rows
from .disciplines import MUSIC_DISCS
from .features import _shrunk, _history, _apt

TROT = ("ATTELE", "MONTE")
THR = {"trot": 0.3, "galop": 1.0}                 # seuil « nettement supérieur » : 0,3 s/km ou 1 longueur
CAP = {"trot": 1.5, "galop": 6.0}                # écart plafonné par comparaison (une course ratée ne doit pas tout écraser)
RK_REF = 75.0                                     # s/km de référence pour convertir un recul en temps
VULN_W = {"market": 0.25, "form": 0.15, "rivals": 0.25, "triggers": 0.15, "profile": 0.10, "risk": 0.10}


def _clip(x, a=0.0, b=1.0):
    return max(a, min(b, x))


def _days(a, b):
    return abs((date.fromisoformat(a) - date.fromisoformat(b)).days)


# ---------------------------------------------------------------- axe 1 : comparaison croisée
def _rel_table(results, races, keys, trot):
    """rel[h][o] = [(valeur, poids_temps_date, hid, estimé?)] : performance de h face à o dans une même course passée."""
    rel = defaultdict(lambda: defaultdict(list))
    for hid, rs in results.items():
        hr = races[hid]
        kgl = L.kg_per_length(hr.get("distance"))
        for h in rs:
            if h["horse_key"] not in keys or (h.get("code") or "OK") != "OK":
                continue
            for o in rs:
                if o is h or (o.get("code") or "OK") != "OK":
                    continue
                v, est = None, False
                if trot and h.get("rk") and o.get("rk"):
                    v = o["rk"] - h["rk"]
                elif not trot and h.get("margin") is not None and o.get("margin") is not None:
                    v = o["margin"] - h["margin"]
                    if h.get("weight") and o.get("weight"):
                        v += (h["weight"] - o["weight"]) / kgl
                else:
                    a = L._ahead(h, o, trot)
                    if a is not None:
                        v, est = (1 if a else -1) * (THR["trot"] if trot else THR["galop"]), True
                if v is not None:
                    rel[h["horse_key"]][o["horse_key"]].append((v, hr["date"], hid, est))
    return rel


def cross_compare(conn, race, rrows, ref_num, challengers):
    disc, trot = race["discipline"], race["discipline"] in TROT
    by_num = {r["num"]: r for r in rrows}
    if ref_num not in by_num:
        return {}
    keys = {r["horse_key"] for r in rrows}
    races, results = L._load_network(conn, list(keys), disc, race["date"], L.line_hippo(race))
    rel = _rel_table(results, races, keys, trot)
    names = {}
    for rs in results.values():
        for r in rs:
            if r.get("name"):
                names.setdefault(r["horse_key"], r["name"])
    for r in rrows:
        names[r["horse_key"]] = r["name"]
    F = by_num[ref_num]
    D = race.get("distance") or 0
    unit, thr = ("s/km", THR["trot"]) if trot else ("L", THR["galop"])
    out = {}
    for c in challengers:
        C = by_num.get(c)
        if not C or c == ref_num:
            continue
        common = (set(rel[C["horse_key"]]) & set(rel[F["horse_key"]])) - {C["horse_key"], F["horse_key"]}
        items = []
        for o in common:
            for vc, dc, hc, ec in rel[C["horse_key"]][o]:
                for vf, df, hf, ef in rel[F["horse_key"]][o]:
                    w = 0.5 ** (_days(race["date"], min(dc, df)) / L.HALF_LIFE_DAYS) * (0.5 if (ec or ef) else 1.0)
                    cap = CAP["trot" if trot else "galop"]
                    items.append({"o": o, "delta": _clip(vc - vf, -cap, cap), "w": w, "dc": dc, "df": df, "hc": hc, "hf": hf, "est": ec or ef})
        if not items:
            out[str(c)] = {"num": c, "name": C["name"], "n_common": 0, "verdict": "INSUFFISANT", "unit": unit}
            continue
        sw = sum(i["w"] for i in items)
        score = sum(i["delta"] * i["w"] for i in items) / sw
        # conditions du jour
        if trot:
            if D:
                score -= ((C.get("extra_dist") or 0) - (F.get("extra_dist") or 0)) * RK_REF / D
        elif C.get("weight") and F.get("weight"):
            score -= (C["weight"] - F["weight"]) / L.kg_per_length(D)
        n_common = len(common)
        verdict = ("INSUFFISANT" if n_common < 2 else "SUPERIEUR" if score >= thr else "INFERIEUR" if score <= -thr else "EQUIVALENT")
        best = sorted(items, key=lambda i: -i["w"])[:3]
        ex = [{"opp": names.get(i["o"], i["o"]), "delta": round(i["delta"], 2), "estimated": i["est"],
               "c_race": {"date": i["dc"], "hippodrome": races[i["hc"]]["hippodrome"], "dist": races[i["hc"]]["distance"]},
               "f_race": {"date": i["df"], "hippodrome": races[i["hf"]]["hippodrome"], "dist": races[i["hf"]]["distance"]}} for i in best]
        out[str(c)] = {"num": c, "name": C["name"], "n_common": n_common, "n_comparisons": len(items),
                       "score": round(score, 2), "unit": unit, "verdict": verdict,
                       "estimated_share": round(sum(i["w"] for i in items if i["est"]) / sw, 2), "examples": ex}
    return out


# ---------------------------------------------------------------- axe 2 : déclencheurs
def _rate(conn, where, args):
    q = conn.execute(f"""SELECT COUNT(*) n, COALESCE(SUM(finish_pos<=3),0) p FROM runners JOIN races USING(race_id)
        WHERE {where} AND finish_pos IS NOT NULL AND runners.status='PARTANT'""", args).fetchone()
    return q["n"], q["p"]


def _last_run(conn, key, before):
    r = conn.execute("""SELECT shoes, shoes_raw, jockey FROM runners JOIN races USING(race_id) WHERE horse_key=? AND date<?
        AND runners.status='PARTANT' AND (COALESCE(races.source,'')<>'ZETURF' OR shoes_raw IS NOT NULL)
        ORDER BY date DESC LIMIT 1""", (key, before)).fetchone()
    return dict(r) if r else None


def triggers(conn, race, rrows):
    d0, disc = race["date"], race["discipline"]
    since = (date.fromisoformat(d0) - timedelta(days=90)).isoformat()
    who = "driver" if disc == "ATTELE" else "jockey"
    out = {}
    for r in rrows:
        k, tr = r["horse_key"], []
        last = _last_run(conn, k, d0)
        if last:
            # ferrure
            s_now, s_old = r.get("shoes"), last.get("shoes")
            ch = shoes.change(s_old, last.get("shoes_raw") is not None, s_now)   # plaqué compris ; ligne ancienne : partie « déferré » seule
            if ch:
                n_all, _ = _rate(conn, "horse_key=? AND date<?", (k, d0))
                n_d, _ = _rate(conn, "horse_key=? AND date<? AND shoes LIKE 'D%'", (k, d0))
                kind = ("PREMIER_DEFERRE" if s_now.startswith("D") and n_d == 0 and n_all > 0 else
                        "DEFERRE" if ch["kind"] == "DEFERRE" else "REFERRE" if ch["kind"] == "REFERRE" else "FERRURE_MODIFIEE")
                pn, pp = _rate(conn, "shoes=? AND discipline=? AND date<?", (s_now, disc, d0))
                prior = _shrunk(pp, pn, 0.27, 50)                          # réussite générale de cette ferrure dans la discipline
                n1, p1 = _rate(conn, "horse_key=? AND shoes=? AND date<?", (k, s_now, d0))
                n2, p2 = _rate(conn, "horse_key=? AND IFNULL(shoes,'FERRE')<>? AND date<?", (k, s_now, d0))
                same, other = _shrunk(p1, n1, prior, 3), _shrunk(p2, n2, 0.27, 3)
                st = _clip(same - other, -0.5, 0.5)
                tr.append({"type": "FERRURE", "kind": kind, "from": s_old, "to": s_now, "strength": round(st, 3),
                           "sign": (st > 0.03) - (st < -0.03), "n_same": n1, "top3_same": p1, "n_other": n2, "top3_other": p2,
                           "rate_same": round(same, 3), "rate_other": round(other, 3)})
            # jockey / driver
            j_now, j_old = r.get("jockey"), last.get("jockey")
            if j_now and j_old and j_now != j_old:
                nt, pt = _rate(conn, "horse_key=? AND jockey=? AND date<?", (k, j_now, d0))
                no, po = _rate(conn, "horse_key=? AND jockey=? AND date<?", (k, j_old, d0))
                nj, pj = _rate(conn, "jockey=? AND discipline=? AND date<? AND date>=?", (j_now, disc, d0, since))
                nk, pk = _rate(conn, "jockey=? AND discipline=? AND date<? AND date>=?", (j_old, disc, d0, since))
                nh, ph = _rate(conn, "jockey=? AND hippodrome=? AND discipline=? AND date<?", (j_now, race.get("hippodrome"), disc, d0))
                form_new, form_old = _shrunk(pj, nj, 0.27, 25), _shrunk(pk, nk, 0.27, 25)
                tandem_new, tandem_old = _shrunk(pt, nt, form_new, 3), _shrunk(po, no, form_old, 3)
                track_new = _shrunk(ph, nh, form_new, 10)
                st = _clip(0.5 * (tandem_new - tandem_old) + 0.3 * (form_new - form_old) + 0.2 * (track_new - form_new), -0.5, 0.5)
                tr.append({"type": "JOCKEY", "who": who, "from": j_old, "to": j_now, "strength": round(st, 3),
                           "sign": (st > 0.03) - (st < -0.03),
                           "tandem": {"n": nt, "top3": pt}, "tandem_old": {"n": no, "top3": po},
                           "form90": {"n": nj, "top3": pj}, "form90_old": {"n": nk, "top3": pk}, "track": {"n": nh, "top3": ph}})
        out[str(r["num"])] = tr
    return out


# ---------------------------------------------------------------- axe 3 : profil de course
def race_profile(conn, race, rrows):
    disc, D = race["discipline"], race.get("distance") or 0
    n = len(rrows)
    gs = race.get("going_score")
    hist = _history(conn, [r["horse_key"] for r in rrows], race["date"])
    cond = (race.get("conditions") or "").upper()
    parts = {
        "lot": _clip((n - 8) / 10) * 0.25,
        "handicap": 0.2 if ("HANDICAP" in cond or (disc not in TROT and any(r.get("handicap_value") for r in rrows))) else 0.0,
        "obstacle": 0.2 if disc == "OBSTACLE" else 0.0,
        "terrain_lourd": 0.15 if (disc not in TROT and gs is not None and gs >= 0.75) else 0.0,
        "depart_volte": 0.1 if (disc in TROT and race.get("start_mode") == "VOLTE") else 0.0,
        "sprint": 0.1 if (disc == "PLAT" and D and D <= 1300) else 0.0,
        "inconnus": 0.2 * sum(1 for r in rrows if not hist.get(r["horse_key"])) / max(1, n),
    }
    risk = _clip(sum(parts.values()))
    level = "faible" if risk < 0.35 else "moyen" if risk < 0.6 else "élevé"
    fits = {}
    for r in rrows:
        h = [x for x in hist.get(r["horse_key"], []) if x.get("discipline") == disc]
        dfit = _apt(h, lambda x: D and x.get("distance") and abs(x["distance"] - D) <= 200)
        tfit = _apt(h, lambda x: db.hippo_key(x.get("hippodrome")) == db.hippo_key(race.get("hippodrome")))
        gfit = None
        if disc not in TROT and gs is not None:
            gfit = _apt(h, lambda x: going_score(x.get("going")) is not None and abs(going_score(x.get("going")) - gs) <= 0.25)
        same = [x for x in h if db.hippo_key(x.get("hippodrome")) == db.hippo_key(race.get("hippodrome")) and D and x.get("distance") and abs(x["distance"] - D) <= 100]
        vals = [v for v in (dfit, tfit, gfit) if v is not None]
        fit = sum(vals) / len(vals) if vals else None
        fits[str(r["num"])] = {"fit": None if fit is None else round(fit, 3),
                               "dist": None if dfit is None else round(dfit, 3), "track": None if tfit is None else round(tfit, 3),
                               "going": None if gfit is None else round(gfit, 3),
                               "same_config": {"n": len(same), "top3": sum(1 for x in same if x.get("code") == "OK" and x.get("place") and x["place"] <= 3)},
                               "mult": round(_clip(1 + 0.5 * (fit or 0.0), 0.75, 1.25), 3)}
    return {"risk": round(risk, 3), "level": level, "parts": {k: round(v, 3) for k, v in parts.items() if v}, "fit": fits}


def value_adj(value, risk, mult):
    """Valeur corrigée : on rapproche la valeur de 1 quand la course est risquée, puis on applique l'adéquation au profil."""
    if value is None:
        return None
    return round((1 + (value - 1) * (1 - 0.5 * risk)) * mult, 3)


# ---------------------------------------------------------------- axe 4 : vulnérabilité du favori
def _market_component(ref, out_runners, priced):
    by = {d["num"]: d for d in out_runners}
    f = by.get(ref)
    if not f:
        return 0.0, None
    inv = {d["num"]: 1 / d["odds"] for d in out_runners if d.get("odds")}
    if priced and len(inv) >= max(2, 0.8 * len(out_runners)):     # proba marché fiable seulement si (presque) tout le lot est coté
        s = sum(inv.values())
        pm = inv.get(ref, 0) / s if s else 0
        gap = _clip((pm - f["p_win"]) / pm) if pm else 0.0
        c = _clip(gap + (0.3 if f["rank"] >= 3 else 0.15 if f["rank"] == 2 else 0.0))
        return c, {"p_market": round(pm, 3), "p_model": round(f["p_win"], 3), "model_rank": f["rank"]}
    ps = sorted((d["p_win"] for d in out_runners), reverse=True)
    if len(ps) < 2 or not ps[1]:
        return 0.0, None
    return _clip(1 - (ps[0] / ps[1] - 1)), {"p_model": round(ps[0], 3), "p_second": round(ps[1], 3)}


def analyse(conn, race, rrows, out_runners, fav_lines):
    """Point d'entrée appelé par l'export. Ne renvoie qu'un dict d'affichage ; ne touche à rien d'autre."""
    if not rrows or not fav_lines or fav_lines.get("ref_num") is None:
        return None
    ref = fav_lines["ref_num"]
    priced = fav_lines.get("ref_kind") == "market"
    by = {d["num"]: d for d in out_runners}
    disc = race["discipline"]
    # poursuivants : notre top 5 (hors favori) + 2e et 3e du marché, 6 au maximum
    chal = [d["num"] for d in sorted(out_runners, key=lambda d: d["rank"]) if d["num"] != ref][:5]
    chal += [d["num"] for d in sorted(out_runners, key=lambda d: d.get("fav_rank") or 99)
             if d.get("fav_rank") in (2, 3) and d["num"] not in chal and d["num"] != ref]
    chal = chal[:6]
    cross = cross_compare(conn, race, rrows, ref, chal)
    trig = triggers(conn, race, rrows)
    prof = race_profile(conn, race, rrows)
    risk = prof["risk"]

    # composantes de vulnérabilité (0 = solide, 1 = fragile)
    comp, why = {}, []
    comp["market"], mk = _market_component(ref, out_runners, priced)
    if mk and mk.get("p_market") and mk["p_model"] < mk["p_market"] * 0.8:
        why.append(f"notre modèle lui donne {round(100 * mk['p_model'])}% de chances contre {round(100 * mk['p_market'])}% pour le marché")
    rr = next((r for r in rrows if r["num"] == ref), {})
    items = mu.parse(rr.get("music"))
    f = mu.form(items, discs=MUSIC_DISCS.get(disc))
    fr = mu.fault_rate(items, discs=MUSIC_DISCS.get(disc)) or 0.0
    comp["form"] = 0.5 if f is None else _clip(max((0.6 - f) / 0.6, fr * 1.5))
    if f is not None and f < 0.3:
        why.append("forme récente moyenne")
    if fr >= 0.2:
        why.append(f"fautes fréquentes ({round(100 * fr)}% des dernières sorties)")
    fl_by = fav_lines.get("by_num") or {}
    riv = 0.0
    for n_, v in fl_by.items():
        riv += {"BEAT_DIRECT": 1.0, "BEAT_INDIRECT": 0.5}.get(v.get("status"), 0.0)
    sup = [c for c in cross.values() if c["verdict"] == "SUPERIEUR"]
    riv += sum(0.7 * min(1.0, c["n_common"] / 3) for c in sup)
    comp["rivals"] = _clip(riv / 2)
    if sup:
        why.append(f"{len(sup)} poursuivant(s) meilleur(s) face aux adversaires communs")
    neg = sum(t["strength"] for t in trig.get(str(ref), []) if t["strength"] < 0)
    comp["triggers"] = _clip(-neg * 3)
    for t in trig.get(str(ref), []):
        if t["sign"] < 0:
            why.append("changement de ferrure défavorable" if t["type"] == "FERRURE" else f"changement de {t['who']} défavorable")
    ff = prof["fit"].get(str(ref), {}).get("fit")
    comp["profile"] = 0.3 if ff is None else _clip(-ff * 4)
    if ff is not None and ff < -0.1:
        why.append("profil de course peu favorable (distance/piste/terrain)")
    comp["risk"] = risk
    if prof["level"] == "élevé":
        why.append("course à risque élevé")
    index = round(100 * sum(VULN_W[k] * comp[k] for k in VULN_W))
    level = "solide" if index < 35 else "à surveiller" if index <= 55 else "vulnérable"

    # opportunités : poursuivants dont les signaux + la valeur corrigée justifient un pari
    opps = []
    for n in {d["num"] for d in out_runners} - {ref}:
        d = by[n]
        c = cross.get(str(n))
        fit = prof["fit"].get(str(n), {})
        sig, reasons = 0.0, []
        if c and c["verdict"] == "SUPERIEUR":
            sig += 0.4 * min(1.0, c["n_common"] / 3); reasons.append(f"meilleur que le favori face à {c['n_common']} adversaires communs")
        st = (fl_by.get(str(n)) or {}).get("status")
        if st == "BEAT_DIRECT":
            sig += 0.35; reasons.append("a déjà battu le favori")
        elif st == "BEAT_INDIRECT":
            sig += 0.15; reasons.append("a battu le favori en ligne indirecte")
        for t in trig.get(str(n), []):
            if t["sign"] > 0:
                sig += min(0.25, t["strength"]); reasons.append(
                    ("déferré : réussit mieux ainsi" if t["kind"] in ("DEFERRE", "PREMIER_DEFERRE") else "changement de ferrure favorable")
                    if t["type"] == "FERRURE" else f"nouveau {t['who']} favorable")
        if (fit.get("fit") or 0) > 0.1:
            sig += 0.15; reasons.append("bonne adéquation au profil de la course")
        va = value_adj(d.get("value"), risk, fit.get("mult", 1.0))
        if index < 35 or sig < 0.2:
            continue
        if va is not None and va < 1.15:
            continue
        opps.append({"num": n, "name": d["name"], "odds": d.get("odds"), "value": None if d.get("value") is None else round(d["value"], 3),
                     "value_adj": va, "signal": round(sig, 3), "reasons": reasons})
    opps.sort(key=lambda o: -(o["signal"] * (o["value_adj"] or 1.0)))
    return {"experimental": True, "ref": {"num": ref, "name": fav_lines.get("ref_name"), "kind": fav_lines.get("ref_kind")},
            "vulnerability": {"index": index, "level": level, "components": {k: round(v, 3) for k, v in comp.items()},
                              "market": mk, "reasons": why},
            "profile": prof, "cross": cross, "triggers": {k: v for k, v in trig.items() if v},
            "value_adj": {str(d["num"]): value_adj(d.get("value"), risk, prof["fit"].get(str(d["num"]), {}).get("mult", 1.0))
                          for d in out_runners},
            "opportunities": opps[:3]}
