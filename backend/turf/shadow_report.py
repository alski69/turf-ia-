"""Rapport de validation du mode parallèle : version actuelle vs version « ombre », sur EXACTEMENT les mêmes courses et les mêmes partants.
Lecture seule : ne modifie ni la base de production ni la base « ombre ». Un rapport distinct par discipline (plat, attelé) ; aucune extrapolation.

Critère de validation (fixé AVANT les mesures) : au moins 300 courses évaluables dans la discipline ET, sur les probabilités PUBLIÉES (p_pub),
  gain de log-loss du gagnant dont la borne basse de l'IC à 95 % est > 0 ET aucune dégradation significative du podium (log-loss podium) ni de la calibration (ECE).
Sinon : « non confirmé » (ou « en cours » sous 300 courses). Aucune activation n'est décidée ici : elle reste soumise à l'accord de l'utilisateur."""
from __future__ import annotations
import datetime as dt, json, math, pathlib, sqlite3
import numpy as np
from . import shadow

THRESHOLD = 300
BOOT = 2000


def _fetch(prod, sc):
    """-> liste de courses évaluables : {rid, date, disc, nums, pos, p arrays..., flags}. Mêmes partants pour les deux versions."""
    fit_through = max(shadow.load_coefs()[d]["fit_through"] for d in shadow.DISCS)
    out, skipped = [], {"non_reglee": 0, "avant_fin_ajustement": 0, "pas_de_gagnant_unique": 0, "moins_de_5_partants": 0, "depart_deja_donne": 0}
    for r in sc.execute("SELECT * FROM shadow_races ORDER BY date, race_id"):
        pr = prod.execute("SELECT status, source, start_ts FROM races WHERE race_id=?", (r["race_id"],)).fetchone()
        if not pr or pr["status"] != "SETTLED":
            skipped["non_reglee"] += 1; continue
        if r["date"] <= shadow.load_coefs()[r["discipline"]]["fit_through"]:
            skipped["avant_fin_ajustement"] += 1; continue
        fin = {x["num"]: (x["finish_pos"], x["status"]) for x in prod.execute("SELECT num, finish_pos, status FROM runners WHERE race_id=?", (r["race_id"],))}
        rows = [x for x in sc.execute("SELECT * FROM shadow_runners WHERE race_id=? ORDER BY num", (r["race_id"],)) if fin.get(x["num"], (None, "NP"))[1] == "PARTANT"]
        if len(rows) < 5:
            skipped["moins_de_5_partants"] += 1; continue
        pos = [fin[x["num"]][0] for x in rows]
        if sum(1 for p in pos if p == 1) != 1:
            skipped["pas_de_gagnant_unique"] += 1; continue
        if r["start_ts"] and r["calc_ts"]:
            ct = dt.datetime.fromisoformat(r["calc_ts"]).timestamp() * 1000
            if ct >= r["start_ts"]:
                skipped["depart_deja_donne"] += 1; continue
        out.append({"rid": r["race_id"], "date": r["date"], "disc": r["discipline"], "row": r, "rows": rows, "pos": pos})
    return out, skipped, fit_through


def _norm(v):
    v = np.clip(np.array(v, float), 1e-9, None)
    return v / v.sum()


def _race_metrics(p, pos):
    w = pos.index(1); p = _norm(p)
    ll = -math.log(p[w])
    pod = [i for i, _ in sorted(((i, q) for i, q in enumerate(pos) if q and q <= 3), key=lambda t: t[1])]
    rem = np.ones(len(p), bool); s = 0.0
    for i in pod:
        s += -math.log(max(p[i] / p[rem].sum(), 1e-6)); rem[i] = False
    top = np.argsort(-p)
    y = np.zeros(len(p)); y[w] = 1
    return {"ll": ll, "pl": s / max(len(pod), 1), "h1": float(top[0] == w), "w3": float(w in set(top[:3])),
            "h3": len(set(top[:3]) & set(pod)) / 3, "br": float(((p - y) ** 2).sum())}


def _ece(ps, ys, nb=10):
    p = np.concatenate(ps); y = np.concatenate(ys); o = np.argsort(p); n = len(p); e = 0.0
    for b in np.array_split(o, nb):
        e += len(b) / n * abs(p[b].mean() - y[b].mean())
    return e


def _paired(a, b, seed=7):
    d = np.asarray(a, float) - np.asarray(b, float); rng = np.random.default_rng(seed)
    bs = [d[rng.integers(0, len(d), len(d))].mean() for _ in range(BOOT)]
    return float(d.mean()), float(np.percentile(bs, 2.5)), float(np.percentile(bs, 97.5))


def compare(races, kind):
    """kind : 'p_pub' ou 'p_win'. Retourne métriques des deux versions + gains (positif = la version ombre est meilleure) avec IC 95 %."""
    cur, new, ps_c, ps_n, ys = [], [], [], [], []
    for r in races:
        pc = _norm([x[f"{kind}_cur"] for x in r["rows"]]); pn = _norm([x[f"{kind}_new"] for x in r["rows"]])
        cur.append(_race_metrics(pc, r["pos"])); new.append(_race_metrics(pn, r["pos"]))
        y = np.zeros(len(pc)); y[r["pos"].index(1)] = 1
        ps_c.append(pc); ps_n.append(pn); ys.append(y)
    n = len(races)
    col = lambda L, k: np.array([m[k] for m in L])
    res = {"n_courses": n, "metrics": {}}
    for k, lab, better_low in (("ll", "log-loss gagnant", True), ("pl", "log-loss podium", True), ("br", "Brier", True),
                               ("h1", "gagnant classé 1er (Top 1)", False), ("w3", "gagnant dans le Top 3", False), ("h3", "podium retrouvé dans le Top 3", False)):
        a, b = col(cur, k), col(new, k)
        g = _paired(a, b) if better_low else _paired(b, a)
        res["metrics"][k] = {"label": lab, "actuel": float(a.mean()), "ombre": float(b.mean()), "gain": g[0], "ic95": [g[1], g[2]]}
    rng = np.random.default_rng(11); idx = [rng.integers(0, n, n) for _ in range(400)]
    e_c, e_n = _ece(ps_c, ys), _ece(ps_n, ys)
    d = [_ece([ps_c[i] for i in ix], [ys[i] for i in ix]) - _ece([ps_n[i] for i in ix], [ys[i] for i in ix]) for ix in idx]
    res["metrics"]["ece"] = {"label": "calibration (ECE, 10 tranches)", "actuel": e_c, "ombre": e_n, "gain": e_c - e_n,
                             "ic95": [float(np.percentile(d, 2.5)), float(np.percentile(d, 97.5))]}
    return res


def verdict(cmp_pub, n):
    if n < THRESHOLD:
        return f"EN COURS : {n}/{THRESHOLD} courses évaluables — aucune conclusion avant le seuil"
    m = cmp_pub["metrics"]
    ok_ll = m["ll"]["ic95"][0] > 0
    bad = [k for k in ("pl", "ece") if m[k]["ic95"][1] < 0]
    if ok_ll and not bad:
        return "AMÉLIORATION CONFIRMÉE hors échantillon (à soumettre à l'utilisateur ; aucune activation automatique)"
    if bad:
        return "NON CONFIRMÉE : dégradation significative de " + ", ".join(m[k]["label"] for k in bad)
    return "NON CONFIRMÉE : le gain du log-loss gagnant n'est pas significatif (borne basse de l'IC ≤ 0)"


def checks(races, sc, prod, rides_path=None):
    """Contrôles : fuite temporelle, homonymes, statistiques insuffisamment documentées, vérification indépendante des cumuls."""
    out = {}
    leak_stats = sum(1 for r in races if not (r["row"]["stats_as_of"] < r["date"]))
    out["fuite_temporelle"] = {"courses_avec_statistiques_non_anterieures": leak_stats,
                               "courses_calculees_apres_le_depart": 0,           # déjà écartées dans _fetch (comptées dans « skipped »)
                               "retard_moyen_des_statistiques_jours": float(np.mean([r["row"]["stats_lag_days"] for r in races])) if races else None,
                               "retard_max_jours": int(max([r["row"]["stats_lag_days"] for r in races], default=0))}
    allr = [x for r in races for x in r["rows"]]
    nrun = max(len(allr), 1)
    out["homonymes"] = {"partants_jockey_cle_ambigue_%": 100 * sum(1 for x in allr if x["j_ambiguous"]) / nrun,
                        "partants_entraineur_cle_ambigue_%": 100 * sum(1 for x in allr if x["t_ambiguous"]) / nrun,
                        "note": "ambigu = au moins 2 prénoms complets différents partageant nom de famille + initiale ; les noms abrégés (« A. NOM ») ne permettent pas de distinguer deux homonymes, risque résiduel."}
    out["documentation"] = {"partants_jockey_sans_historique_%": 100 * sum(1 for x in allr if not x["j_n"]) / nrun,
                            "partants_entraineur_sans_historique_%": 100 * sum(1 for x in allr if not x["t_n"]) / nrun,
                            f"partants_jockey_moins_de_{shadow.MIN_DOC}_courses_%": 100 * sum(1 for x in allr if x["j_n"] < shadow.MIN_DOC) / nrun,
                            f"partants_entraineur_moins_de_{shadow.MIN_DOC}_courses_%": 100 * sum(1 for x in allr if x["t_n"] < shadow.MIN_DOC) / nrun,
                            "mediane_courses_jockey": float(np.median([x["j_n"] for x in allr])) if allr else None,
                            "mediane_courses_entraineur": float(np.median([x["t_n"] for x in allr])) if allr else None,
                            "incidents_exclus_jockey_%": 100 * sum(x["j_n_inc"] for x in allr) / max(sum(x["j_n_all"] for x in allr), 1),
                            "incidents_exclus_entraineur_%": 100 * sum(x["t_n_inc"] for x in allr) / max(sum(x["t_n_all"] for x in allr), 1)}
    if rides_path and pathlib.Path(rides_path).exists() and races:
        out["verification_independante"] = _verify(races, rides_path)
    return out


def _verify(races, rides_path, sample=30):
    """Recalcule, directement depuis la base rides, les cumuls enregistrés (courses strictement antérieures à la course ET ≤ stats_as_of)."""
    import random
    rc = sqlite3.connect(f"file:{rides_path}?mode=ro", uri=True)
    rng = random.Random(3)
    picks = [(r, x) for r in races for x in r["rows"]]
    picks = rng.sample(picks, min(sample, len(picks)))
    bad, checked = [], 0
    for r, x in picks:
        disc = r["disc"]; hi = min(r["date"], (dt.date.fromisoformat(r["row"]["stats_as_of"]) + dt.timedelta(days=1)).isoformat())   # strictement avant `hi`
        lo = (dt.date.fromisoformat(r["row"]["stats_as_of"]) - dt.timedelta(days=shadow.WINDOW_DAYS - 1)).isoformat()
        for who, col, key in (("j", "jockey", x["j_key"]), ("t", "trainer", x["t_key"])):
            if not key:
                continue
            n_all = n_inc = n = w = pod = 0
            for place, code, nn, name in rc.execute(f"SELECT place, code, n_partants, {col} FROM rides WHERE discipline=? AND status='PARTANT' AND n_partants>=3 AND date>=? AND date<?", (disc, lo, hi)):
                if shadow.nkey(name) != key:
                    continue
                n_all += 1
                if place is None and (code or "OK") != "OK":
                    n_inc += 1; continue
                n += 1; w += 1 if place == 1 else 0; pod += 1 if (place and place <= 3) else 0
            checked += 1
            if (n_all, n_inc, n, w, pod) != (x[f"{who}_n_all"], x[f"{who}_n_inc"], x[f"{who}_n"], x[f"{who}_wins"], x[f"{who}_podiums"]):
                bad.append({"race": r["rid"], "num": x["num"], "who": who, "recalcule": [n_all, n_inc, n, w, pod],
                            "enregistre": [x[f"{who}_n_all"], x[f"{who}_n_inc"], x[f"{who}_n"], x[f"{who}_wins"], x[f"{who}_podiums"]]})
    return {"verifies": checked, "ecarts": len(bad), "exemples": bad[:5]}


def strata(races):
    """Gain (log-loss gagnant, p_pub) selon la qualité de la documentation et les homonymes. Même courses, sous-ensembles."""
    def sub(f):
        sel = [r for r in races if f(r)]
        if len(sel) < 30:
            return {"n_courses": len(sel), "gain": None}
        a = np.array([_race_metrics([x["p_pub_cur"] for x in r["rows"]], r["pos"])["ll"] for r in sel])
        b = np.array([_race_metrics([x["p_pub_new"] for x in r["rows"]], r["pos"])["ll"] for r in sel])
        g = _paired(a, b)
        return {"n_courses": len(sel), "gain": g[0], "ic95": [g[1], g[2]]}
    return {
        "tous les partants avec ≥10 courses (jockey ET entraîneur)": sub(lambda r: all(x["j_n"] >= shadow.MIN_DOC and x["t_n"] >= shadow.MIN_DOC for x in r["rows"])),
        "au moins un partant sous 10 courses": sub(lambda r: any(x["j_n"] < shadow.MIN_DOC or x["t_n"] < shadow.MIN_DOC for x in r["rows"])),
        "aucun nom ambigu": sub(lambda r: not any(x["j_ambiguous"] or x["t_ambiguous"] for x in r["rows"])),
        "au moins un nom ambigu": sub(lambda r: any(x["j_ambiguous"] or x["t_ambiguous"] for x in r["rows"])),
        "toutes les cotes connues": sub(lambda r: r["row"]["all_priced"] == 1),
        "cotes incomplètes (p_pub = modèle seul)": sub(lambda r: r["row"]["all_priced"] == 0)}


def build(prod_path, shadow_path, rides_path=None):
    prod = sqlite3.connect(f"file:{prod_path}?mode=ro", uri=True); prod.row_factory = sqlite3.Row
    sc = sqlite3.connect(f"file:{shadow_path}?mode=ro", uri=True); sc.row_factory = sqlite3.Row
    races, skipped, fit_through = _fetch(prod, sc)
    rep = {"generated": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"), "shadow_version": shadow.SHADOW_VERSION,
           "coefficients": {d: shadow.load_coefs()[d] for d in shadow.DISCS}, "seuil_courses": THRESHOLD, "ecartees": skipped,
           "total_courses_enregistrees": sc.execute("SELECT COUNT(*) FROM shadow_races").fetchone()[0], "disciplines": {}}
    for disc in shadow.DISCS:
        rs = [r for r in races if r["disc"] == disc]
        d = {"n_evaluables": len(rs), "premiere_course": rs[0]["date"] if rs else None, "derniere_course": rs[-1]["date"] if rs else None}
        if len(rs) >= 20:
            d["p_pub"] = compare(rs, "p_pub"); d["p_win"] = compare(rs, "p_win")
            d["verdict"] = verdict(d["p_pub"], len(rs))
            d["strates"] = strata(rs); d["controles"] = checks(rs, sc, prod, rides_path)
            pr = [r for r in rs if r["row"]["all_priced"] == 1]
            if len(pr) >= 20:
                d["p_pub_courses_cotees"] = compare(pr, "p_pub")
        else:
            d["verdict"] = f"EN COURS : {len(rs)}/{THRESHOLD} courses évaluables — trop peu pour mesurer"
        rep["disciplines"][disc] = d
    return rep


def render(rep, disc):
    d = rep["disciplines"][disc]
    L = [f"# Mode parallèle — {disc} (version {rep['shadow_version']}, généré le {rep['generated']})", "",
         "Statistiques historiques 3 ans du jockey/driver et de l'entraîneur, **sans effet sur les pronostics affichés**.",
         f"Coefficients figés : jockey {rep['coefficients'][disc]['a_jockey']:.4f}, entraîneur {rep['coefficients'][disc]['a_trainer']:.4f} "
         f"(ajustés sur les courses jusqu'au {rep['coefficients'][disc]['fit_through']}).", "",
         f"**Courses évaluables : {d['n_evaluables']} / {rep['seuil_courses']}**" + (f" (du {d['premiere_course']} au {d['derniere_course']})" if d.get("premiere_course") else ""),
         f"**Verdict : {d['verdict']}**", ""]
    for kind, title in (("p_pub", "Probabilités PUBLIÉES (mélange modèle × marché) — critère de validation"), ("p_win", "Probabilités du MODÈLE seul (information)"),
                        ("p_pub_courses_cotees", "Probabilités publiées, courses entièrement cotées")):
        c = d.get(kind)
        if not c:
            continue
        L += [f"## {title}", f"{c['n_courses']} courses, mêmes partants pour les deux versions. Gain > 0 = la version « ombre » est meilleure.", "",
              "| Mesure | Actuel | Ombre | Gain | IC 95 % |", "|---|---|---|---|---|"]
        for k in ("ll", "pl", "h1", "w3", "h3", "br", "ece"):
            m = c["metrics"][k]
            pct = k in ("h1", "w3", "h3")
            f = (lambda v: f"{100 * v:.1f} %") if pct else (lambda v: f"{v:.4f}")
            g = (lambda v: f"{100 * v:+.2f} pt") if pct else (lambda v: f"{v:+.4f}")
            L.append(f"| {m['label']} | {f(m['actuel'])} | {f(m['ombre'])} | {g(m['gain'])} | [{g(m['ic95'][0])} ; {g(m['ic95'][1])}] |")
        L.append("")
    if d.get("strates"):
        L += ["## Sous-ensembles (log-loss gagnant, probabilités publiées)", "", "| Sous-ensemble | Courses | Gain | IC 95 % |", "|---|---|---|---|"]
        for k, v in d["strates"].items():
            L.append(f"| {k} | {v['n_courses']} | " + (f"{v['gain']:+.4f} | [{v['ic95'][0]:+.4f} ; {v['ic95'][1]:+.4f}] |" if v.get("gain") is not None else "— | trop peu de courses |"))
        L.append("")
    if d.get("controles"):
        L += ["## Contrôles", "```", json.dumps(d["controles"], ensure_ascii=False, indent=1), "```", ""]
    L += ["## Courses écartées (tous disciplines)", "```", json.dumps(rep["ecartees"], ensure_ascii=False), "```", "",
          "Règle : aucune activation sans 300 courses évaluables, gain du log-loss gagnant (probabilités publiées) à borne basse d'IC 95 % > 0, "
          "et aucune dégradation significative du podium ni de la calibration. Non extrapolable à l'obstacle ni au monté."]
    return "\n".join(L)
