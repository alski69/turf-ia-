"""Moteur prédictif : heuristique experte (poids auto-ajustés) + Gradient Boosting, mélange géométrique."""
from __future__ import annotations
import gzip, json, math, pickle, zlib, datetime as dt
import numpy as np
from . import alertes
from . import config, db
from .disciplines import SPECS, LABELS, NEG_LABELS
from .features import build_raw, standardize, race_inputs, long_absent

DEFAULT_T = 5.0
MODEL_DIR = config.DB_PATH.parent / "models"
_cache = {}


def feature_names(disc):
    return sorted(SPECS[disc]["weights"])


def get_weights(conn, disc):
    w = dict(SPECS[disc]["weights"])
    # poids appris : seulement ceux des variables encore utilisées (un poids appris d'une variable retirée est ignoré)
    w.update({k: v for k, v in db.get_state(conn, disc, "weights", {}).items() if k in w})
    return w


def get_T(conn, disc):
    return db.get_state(conn, disc, "temperature", DEFAULT_T)


def softmax(scores, T):
    a = np.array(scores, float) / T
    a -= a.max()
    e = np.exp(a)
    return e / e.sum()


GBM_SKIP = {"jockey90", "duo_rate", "hv_diff", "hv_delta"}      # variables ajoutées après l'entraînement des modèles GBM existants : hors GBM (compatibilité)


def gbm_names(disc):
    skip = GBM_SKIP | ({"shoe_new", "shoe_d4"} if disc == "MONTE" else set())      # ferrure du monté : ajoutée après l'entraînement du GBM
    return [f for f in feature_names(disc) if f not in skip]


def gbm_matrix(disc, race, z, nums):
    names = gbm_names(disc)
    n = len(nums)
    ctx = [n, (race.get("distance") or 0) / 1000.0, race.get("going_score") if race.get("going_score") is not None else 0.3]
    return np.array([[z[k][f] for f in names] + ctx for k in nums], float)


def load_gbm(disc):
    path = MODEL_DIR / f"{disc}.pkl.gz"
    if not path.exists():
        return None
    m = path.stat().st_mtime
    if disc not in _cache or _cache[disc][0] != m:
        with gzip.open(path, "rb") as f:
            _cache[disc] = (m, pickle.load(f))
    model = _cache[disc][1]
    # un GBM entraîné avec une autre liste de variables (ex. sans la cote) est ignoré jusqu'au prochain
    # entraînement : sinon il lirait les colonnes de travers. Le pronostic repose alors sur l'heuristique seule.
    if getattr(model, "n_features_in_", None) not in (None, len(gbm_names(disc)) + 3):
        alertes.signaler("engine.load_gbm", ValueError(f"modèle {disc} incompatible, ignoré"))
        return None
    return model


def _shoe_lab(k, r):
    """Libellé de ferrure fidèle à ce que porte le cheval (plaqué n'est pas déferré)."""
    sh = r.get("shoes") or "FERRE"
    if k == "shoe_d4":
        return {"D4": "déferré 4 pieds", "P4": "plaqué des 4", "DA_PP": "déferré antérieurs + plaqué postérieurs",
                "DP_PA": "déferré postérieurs + plaqué antérieurs"}.get(sh)
    if k == "shoe_new":
        return ("déferrage inédit" if sh in ("D4", "DA", "DP", "DA_PP", "DP_PA") else
                "plaquage inédit" if sh in ("P4", "PA", "PP") else None)
    return None


def top3_probs(p, seed, sims=6000):
    """Probabilité d'arriver dans les 3 premiers sous Plackett-Luce (astuce de Gumbel)."""
    rng = np.random.default_rng(zlib.crc32(seed.encode()))
    g = -np.log(-np.log(rng.random((sims, len(p)))))
    order = np.argsort(-(np.log(p + 1e-12) + g), axis=1)[:, :3]
    return np.bincount(order.ravel(), minlength=len(p)) / sims


def places_payees(inscrits):
    """Nombre de places payées au Simple Placé : 2 sous 8 chevaux INSCRITS au programme, 3 à partir de 8.
    Règlement PMU, art. 31 : ce sont les inscrits qui comptent, un non-partant ne change pas le nombre de places."""
    return 2 if inscrits < 8 else 3


def top2_probs(p):
    """Probabilité exacte d'arriver dans les 2 premiers (même modèle de Plackett-Luce que top3_probs)."""
    p = np.asarray(p, float)
    p = p / p.sum()
    autres = p / np.maximum(1 - p, 1e-12)
    return p + p * (autres.sum() - autres)


def place_probs(p, places, a, b):
    """Chance d'être placé, les 2e et 3e positions étant rendues plus incertaines que la 1re : le vainqueur suit p,
    le 2e p^a et le 3e p^b parmi les chevaux restants. a = b = 1 redonne le calcul de Plackett-Luce. La somme vaut `places`."""
    p = np.asarray(p, float)
    p = p / p.sum()
    q = p ** a
    reste = q.sum() - q                                # poids total des autres quand i a gagné
    deux = np.outer(p / reste, q)                      # [i, j] = i 1er et j 2e
    np.fill_diagonal(deux, 0)
    total = p + deux.sum(0)
    if places == 3:
        s = p ** b
        base = deux / np.maximum(s.sum() - s[:, None] - s[None, :], 1e-12)
        np.fill_diagonal(base, 0)
        total = total + s * (base.sum() - base.sum(0) - base.sum(1))
    return total


def analyse_race(conn, race_id, store=True, use_gbm=True, mask_odds=False):
    """mask_odds : ignore les cotes (rejeu d'apprentissage et pronostics de la veille, où elles n'existent pas)."""
    race, runners = race_inputs(conn, race_id)
    if mask_odds:
        for r in runners:
            r["odds"] = None
    disc = race["discipline"]
    if len(runners) < 3:
        return None
    absent = long_absent(conn, race, runners)            # information seulement : plus aucune exclusion (voir CHANGELOG_MOTEUR.md)
    raw, lines = build_raw(conn, race, runners)
    names = feature_names(disc)
    z, quality = standardize(raw, names)
    nums = [r["num"] for r in runners]
    W, T = get_weights(conn, disc), get_T(conn, disc)
    heur = np.array([sum(W[k] * z[n][k] for k in names) for n in nums])
    p_h = softmax(heur, T)
    p, p_g, alpha = p_h, None, 0.0
    model = load_gbm(disc) if use_gbm else None
    if model is not None:
        alpha = db.get_state(conn, disc, "gbm_alpha", 0.0)
        raw_g = model.predict_proba(gbm_matrix(disc, race, z, nums))[:, 1]
        p_g = raw_g / raw_g.sum()
        if alpha > 0:
            lp = alpha * np.log(p_g + 1e-9) + (1 - alpha) * np.log(p_h + 1e-9)
            p = np.exp(lp - lp.max()); p /= p.sum()
    p_model = p                                    # probabilité du MODÈLE seul : sert à la valeur, aux opportunités et à l'apprentissage
    nrun = len(runners)
    inv0 = {r["num"]: 1 / r["odds"] for r in runners if r.get("odds")}
    m_alpha = db.get_state(conn, disc, "market_alpha", 1.0)
    if len(inv0) == nrun and m_alpha < 1.0:        # mélange modèle x marché (appris hors échantillon, voir backtest.learn_market_alpha)
        s0 = sum(inv0.values())
        pm = np.array([inv0[n] / s0 for n in nums])
        lp = m_alpha * np.log(p + 1e-9) + (1 - m_alpha) * np.log(pm + 1e-9)
        p = np.exp(lp - lp.max()); p /= p.sum()
    t3 = top3_probs(p, race_id)
    inscrits = conn.execute("SELECT COUNT(*) FROM runners WHERE race_id=?", (race_id,)).fetchone()[0]
    places = places_payees(inscrits)
    exp = SPECS[disc].get("place_exp")                    # trot : pourcentages de placé ramenés vers le réel
    if exp:
        t_place = place_probs(p, places, *exp)
    else:
        t_place = top2_probs(p) if places == 2 else t3    # chance d'être « placé » au sens des places payées
    order = np.argsort(-p)
    rank = {nums[i]: r + 1 for r, i in enumerate(order)}
    nrun = len(nums)
    mkt = {}
    inv = {r["num"]: 1 / r["odds"] for r in runners if r.get("odds")}
    if len(inv) == nrun:
        s = sum(inv.values()); mkt = {k: v / s for k, v in inv.items()}
    out, bases = [], 0
    for i, r in enumerate(runners):
        n = r["num"]
        qn = min(1.0, quality[n] / 0.8)
        conf = min(95.0, 100 * t_place[i] * (0.55 + 0.45 * qn))
        value = p_model[i] / mkt[n] if n in mkt else None
        role = None
        if rank[n] <= 2 and p[i] >= 1.5 / nrun and bases < 2:
            role, bases = "BASE", bases + 1
        elif rank[n] <= 6 and (p[i] >= 0.8 / nrun) and ((value or 0) >= 1.1 or (r.get("odds") or 0) >= 8):
            role = "OUTSIDER"
        elif ((r.get("odds") or 0) >= 20 or (not r.get("odds") and rank[n] > nrun / 2)) and t3[i] >= 0.85 * 3 / nrun:
            role = "TOCARD"
        contrib = sorted(((W[k] * z[n][k], k) for k in names), reverse=True)
        pos = [_shoe_lab(k, r) or LABELS.get(k, k) for c, k in contrib[:3] if c > 0.15]
        neg = [NEG_LABELS.get(k) or LABELS.get(k, k) for c, k in contrib[::-1][:2] if c < -0.25]
        out.append({"num": n, "name": r["name"], "jockey": r.get("jockey"), "odds": r.get("odds"),
                    "p_win": float(p_model[i]), "p_pub": float(p[i]), "p_top3": float(t3[i]), "p_place": float(t_place[i]), "places": places, "confidence": float(conf), "rank": rank[n],
                    "role": role, "value": value, "heur": float(heur[i]),
                    "gbm_p": float(p_g[i]) if p_g is not None else None,
                    "pros": pos, "cons": neg, "z": z[n], "quality": quality[n]})
    out.sort(key=lambda d: d["rank"])
    version = f"{dt.date.today().isoformat()}-a{alpha:.2f}-m{m_alpha:.2f}"
    if store:
        now = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
        for d in out:
            db.upsert(conn, "predictions", {
                "race_id": race_id, "num": d["num"], "model_version": version, "p_win": d["p_win"],
                "p_pub": d["p_pub"], "p_top3": d["p_top3"], "p_place": d["p_place"], "places": d["places"], "confidence": d["confidence"], "rank": d["rank"], "role": d["role"],
                "heur_score": d["heur"], "gbm_p": d["gbm_p"], "z_json": json.dumps(d["z"]),
                "reasons_json": json.dumps({"pros": d["pros"], "cons": d["cons"]}), "created_at": now})
        keep = [d["num"] for d in out]                       # devenu non-partant depuis le dernier calcul : retiré du pronostic gardé
        conn.execute(f"DELETE FROM predictions WHERE race_id=? AND num NOT IN ({','.join('?' * len(keep))})", [race_id, *keep])
        conn.commit()
    return {"race": race, "runners": out, "lines": lines["direct"][:40], "line_data": lines, "long_absent": absent, "model": {"version": version, "mode": "heuristique + GBM" if alpha > 0 else "heuristique seule", "gbm_alpha": alpha, "market_alpha": m_alpha,
            "temperature": T, "place_exp": list(exp) if exp else None}}
