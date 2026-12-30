"""Banc d'essai HORS ÉCHANTILLON (lecture seule : ne modifie ni la base, ni les poids, ni les pronostics publiés).

On n'évalue que des pronostics RÉELS, c'est-à-dire enregistrés AVANT le départ (voir export.real_race_ids), jamais réentraînés sur la
course évaluée. Le marché (cotes PMU, probabilités normalisées) sert de témoin.

Indicateurs : log-loss du gagnant, « n°1 gagne », « gagnant dans le top 3 », écart modèle - marché avec intervalle de confiance
(bootstrap sur les courses), mélange modèle x marché appris en « expanding window » (alpha choisi sur le passé, testé sur la semaine
suivante), contrôle de fuite (pronostics rejoués sur le passé vs pronostics réels) et dérive des probabilités depuis la publication.

Critère de mise en production d'une variante (voir plan) : battre la référence d'au moins 0,02 en log-loss, intervalle de confiance
exclu de zéro, sur au moins deux fenêtres consécutives, et jamais en dessous de 300 courses réelles sans mode « ombre »."""
from __future__ import annotations
import datetime as dt, math
from collections import defaultdict
import numpy as np
from . import config
from . import db

GRID = [i / 10 for i in range(11)]


def load(conn, real_only=True):
    """Courses terminées avec pronostic stocké : [{race_id, date, discipline, real, p (modèle), m (marché ou None), w (indice du gagnant), top3}]."""
    from .export import real_race_ids
    real = real_race_ids(conn)
    rows = db.rows(conn, """SELECT r.race_id, r.date, r.discipline, x.num, x.odds, x.finish_pos, p.p_win, p.p_pub FROM runners x
                            JOIN races r USING(race_id) JOIN predictions p ON p.race_id=x.race_id AND p.num=x.num
                            WHERE r.status='SETTLED' AND x.status='PARTANT' ORDER BY r.date, r.race_id, x.num""")
    by, snaps = defaultdict(list), defaultdict(list)
    for r in rows:
        by[r["race_id"]].append(r)
    for s in db.rows(conn, "SELECT race_id, num, odds FROM odds_snapshot"):
        snaps[s["race_id"]].append(s)
    out = []
    for rid, L in by.items():
        if (real_only and rid not in real) or len(L) < 4:
            continue
        win = [i for i, x in enumerate(L) if x["finish_pos"] == 1]
        if not win:
            continue
        p = np.array([max(x["p_win"] or 0.0, 1e-9) for x in L]); p = p / p.sum()
        m = None
        snap = {s["num"]: s["odds"] for s in snaps.get(rid, [])}
        if len(snap) == len(L) and all(x["num"] in snap for x in L):          # cotes photographiées ~T-30 : le marché « utile »
            inv = np.array([1.0 / snap[x["num"]] for x in L]); m = inv / inv.sum()
        elif all(x["odds"] for x in L):
            inv = np.array([1.0 / x["odds"] for x in L]); m = inv / inv.sum()
        out.append({"race_id": rid, "date": L[0]["date"], "discipline": L[0]["discipline"], "real": rid in real, "p": p, "m": m, "snap": bool(snap),
                    "pub": (lambda q: q / q.sum())(np.array([max(x["p_pub"] if x["p_pub"] else x["p_win"] or 0.0, 1e-9) for x in L])),
                    "w": win[0], "top3": {i for i, x in enumerate(L) if x["finish_pos"] and x["finish_pos"] <= 3}})
    return sorted(out, key=lambda r: (r["date"], r["race_id"]))


def _ll(P, rs):
    return float(np.mean([-math.log(max(P(r)[r["w"]], 1e-6)) for r in rs])) if rs else float("nan")


def _hits(P, rs):
    if not rs:
        return {"top1": None, "winner_in_top3": None}
    return {"top1": float(np.mean([int(np.argmax(P(r)) == r["w"]) for r in rs])),
            "winner_in_top3": float(np.mean([int(r["w"] in set(np.argsort(-P(r))[:3])) for r in rs]))}


def blend(r, a):
    """Mélange géométrique modèle x marché (a = poids du modèle ; 0 = marché pur)."""
    lp = a * np.log(r["p"] + 1e-9) + (1 - a) * np.log(r["m"] + 1e-9)
    e = np.exp(lp - lp.max())
    return e / e.sum()


def metrics(rs):
    """Modèle vs marché sur les MÊMES courses (celles où tout le lot est coté)."""
    mk = [r for r in rs if r["m"] is not None]
    return {"races": len(rs), "priced_races": len(mk),
            "model": {"logloss": _ll(lambda r: r["p"], mk), **_hits(lambda r: r["p"], mk)},
            "published": {"logloss": _ll(lambda r: r["pub"], mk), **_hits(lambda r: r["pub"], mk)},
            "market": {"logloss": _ll(lambda r: r["m"], mk), **_hits(lambda r: r["m"], mk)}}


def bootstrap_gap(rs, n=1000, seed=7):
    """Écart de log-loss modèle - marché (positif = le modèle fait PIRE) et son intervalle à 95 %."""
    mk = [r for r in rs if r["m"] is not None]
    if len(mk) < 20:
        return None
    d = np.array([-math.log(max(r["p"][r["w"]], 1e-6)) + math.log(max(r["m"][r["w"]], 1e-6)) for r in mk])
    rng = np.random.default_rng(seed)
    bs = [d[rng.integers(0, len(d), len(d))].mean() for _ in range(n)]
    return {"gap": float(d.mean()), "ci95": [float(np.percentile(bs, 2.5)), float(np.percentile(bs, 97.5))], "n": len(d)}


def windows(rs, window_days=30, step_days=7):
    if not rs:
        return []
    d0, d1 = dt.date.fromisoformat(rs[0]["date"]), dt.date.fromisoformat(rs[-1]["date"])
    out, s = [], d0
    while s <= d1:
        e = s + dt.timedelta(days=window_days)
        sub = [r for r in rs if s.isoformat() <= r["date"] < e.isoformat()]
        if sub:
            out.append({"from": s.isoformat(), "to": (e - dt.timedelta(days=1)).isoformat(), **metrics(sub)})
        s += dt.timedelta(days=step_days)
    return out


def blend_expanding(rs, block_days=7, min_train=40):
    """Alpha choisi sur le PASSÉ seulement (grille 0..1), appliqué à la semaine suivante : estimation hors échantillon du mélange."""
    mk = [r for r in rs if r["m"] is not None]
    if len(mk) < min_train + 10:
        return {"enough": False, "priced_races": len(mk)}
    dates = sorted({r["date"] for r in mk})
    ll_b, ll_m, ll_o, ev, alphas = [], [], [], [], []
    d = dt.date.fromisoformat(dates[0])
    last = dt.date.fromisoformat(dates[-1])
    while d <= last:
        e = d + dt.timedelta(days=block_days)
        train = [r for r in mk if r["date"] < d.isoformat()]
        test = [r for r in mk if d.isoformat() <= r["date"] < e.isoformat()]
        if len(train) >= min_train and test:
            a = min(GRID, key=lambda x: _ll(lambda r: blend(r, x), train))
            alphas.append(a)
            for r in test:
                ev.append(r)
                ll_b.append(-math.log(max(blend(r, a)[r["w"]], 1e-6)))
                ll_m.append(-math.log(max(r["m"][r["w"]], 1e-6)))
                ll_o.append(-math.log(max(r["p"][r["w"]], 1e-6)))
        d = e
    if not ev:
        return {"enough": False, "priced_races": len(mk)}
    h = lambda f: _hits(f, ev)
    return {"enough": True, "tested_races": len(ev), "alphas": alphas, "logloss": {"blend": float(np.mean(ll_b)), "market": float(np.mean(ll_m)), "model": float(np.mean(ll_o))},
            "blend_hits": h(lambda r: blend(r, alphas[-1])), "market_hits": h(lambda r: r["m"]), "model_hits": h(lambda r: r["p"])}


def leak_check(conn):
    """Pronostics rejoués (simulation sur le passé) vs pronostics réels : si le rejoué est NETTEMENT meilleur, il y a fuite ou sur-apprentissage."""
    allr = load(conn, real_only=False)
    real = [r for r in allr if r["real"]]
    sim = [r for r in allr if not r["real"]]
    f = lambda rs: {"races": len(rs), "logloss": _ll(lambda r: r["p"], rs), **_hits(lambda r: r["p"], rs)}
    return {"real": f(real), "simulated": f(sim), "reading": "simulé < réel de plus de 0,15 en log-loss = suspect (fuite ou ajustement sur les mêmes courses)"}


def stability(conn, rs, n=40):
    """Dérive : probabilités recalculées AUJOURD'HUI (sans rien stocker) vs celles enregistrées avant la course."""
    from . import engine
    diffs, same = [], []
    for r in rs[-n:]:
        try:
            res = engine.analyse_race(conn, r["race_id"], store=False)
        except Exception:
            continue
        if not res:
            continue
        nums = [x["num"] for x in db.rows(conn, "SELECT num FROM runners WHERE race_id=? AND status='PARTANT' ORDER BY num", (r["race_id"],))]
        new = {d["num"]: d["p_win"] for d in res["runners"]}
        if len(nums) != len(r["p"]):
            continue
        q = np.array([new.get(k, 0.0) for k in nums]); q = q / q.sum()
        diffs.append(float(np.abs(q - r["p"]).mean())); same.append(int(np.argmax(q) == np.argmax(r["p"])))
    return {"races": len(diffs), "mean_abs_diff_p_win": float(np.mean(diffs)) if diffs else None,
            "same_top1": float(np.mean(same)) if same else None}


def report(conn, window_days=30, stability=0):
    rs = load(conn)
    out = {"real_races": len(rs), "period": [rs[0]["date"], rs[-1]["date"]] if rs else None, "pooled": metrics(rs),
           "gap_model_minus_market": bootstrap_gap(rs), "windows": windows(rs, window_days),
           "blend_out_of_sample": blend_expanding(rs), "leak_check": leak_check(conn)}
    if stability:
        out["stability"] = globals()["stability"](conn, rs, stability)
    return out


# --- apprentissage du poids du modèle face au marché (utilisé par engine via l'état « market_alpha ») -------------------------------
MIN_DISC, MIN_GAIN, STEP = 40, 0.01, 0.10


def _floor(n):
    """Poids minimal du modèle selon le volume de courses réelles cotées de la discipline : jamais de marché pur sur un petit échantillon."""
    return 0.5 if n < 300 else 0.25 if n < 600 else 0.0


def _best_alpha(rs):
    """Meilleur alpha de la grille + gain de log-loss face au modèle seul (alpha=1) et IC bootstrap de ce gain."""
    best = min(GRID, key=lambda a: _ll(lambda r: blend(r, a), rs))
    d = np.array([-math.log(max(r["p"][r["w"]], 1e-6)) + math.log(max(blend(r, best)[r["w"]], 1e-6)) for r in rs])
    rng = np.random.default_rng(11)
    bs = [d[rng.integers(0, len(d), len(d))].mean() for _ in range(500)]
    return best, float(d.mean()), float(np.percentile(bs, 2.5))


def learn_market_alpha(conn, apply=True, today=None):
    apply = apply and config.APPRENTISSAGE_AUTO                       # figé : on mesure au plus, on n'applique rien
    """alpha = poids du modèle (1 = modèle seul, 0 = marché pur). Garde-fous :
    - discipline < 40 courses cotées : pas de mélange appris (alpha = 1), on n'emprunte pas l'ensemble ;
    - gain de log-loss > 0,01 ET borne basse de l'IC95 % > 0, sinon alpha vise 1 ;
    - plancher selon le volume (0,5 sous 300 courses, 0,25 sous 600) ;
    - au plus UNE mise à jour par jour, de 0,10 maximum."""
    today = today or __import__("datetime").date.today().isoformat()
    rs = [r for r in load(conn) if r["m"] is not None]
    out = {"priced_races": len(rs)}
    for disc in ("ATTELE", "MONTE", "PLAT", "OBSTACLE"):
        sub = [r for r in rs if r["discipline"] == disc]
        cur = db.get_state(conn, disc, "market_alpha", 1.0)
        fl = _floor(len(sub))
        cur = min(max(cur, fl), 1.0)                                   # un état antérieur sous le plancher est ramené au plancher
        if len(sub) < MIN_DISC:
            if apply:
                db.set_state(conn, disc, "market_alpha", 1.0)
            out[disc] = {"alpha": 1.0, "n": len(sub), "kept": "échantillon insuffisant"}
            continue
        best, gain, low = _best_alpha(sub)
        target = best if (gain > MIN_GAIN and low > 0) else 1.0
        target = max(target, fl)
        last = db.get_state(conn, disc, "market_alpha_date", None)
        new = cur if last == today else round(min(max(target, cur - STEP), cur + STEP), 2)
        out[disc] = {"alpha": new, "target": target, "gain_logloss": round(gain, 3), "ci_low": round(low, 3), "n": len(sub), "floor": fl,
                     "updated": last != today}
        if apply:
            db.set_state(conn, disc, "market_alpha", new)
            if last != today:
                db.set_state(conn, disc, "market_alpha_date", today)
    return out
