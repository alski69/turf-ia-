"""Entraînement du Gradient Boosting (par discipline) sur les courses réglées + blend adaptatif."""
from __future__ import annotations
import gzip, pickle, math
import numpy as np
from sklearn.ensemble import HistGradientBoostingClassifier
from . import config
from . import db
from .engine import MODEL_DIR, feature_names, get_weights, get_T, gbm_matrix, softmax, _cache
from .features import build_raw, standardize, race_inputs

MIN_RACES = 150


def dataset(conn, disc, limit=6000):
    ids = [r["race_id"] for r in db.rows(conn, """SELECT race_id FROM races WHERE discipline=? AND status='SETTLED'
        ORDER BY date DESC LIMIT ?""", (disc, limit))][::-1]
    names, X, y, grp, Z = feature_names(disc), [], [], [], []
    for rid in ids:
        race, runners = race_inputs(conn, rid)
        if len(runners) < 5 or not any(r["finish_pos"] == 1 for r in runners):
            continue
        for r in runners:
            r["odds"] = None          # modèle « sportif » : mêmes conditions que les pronostics de la veille
        raw, _ = build_raw(conn, race, runners)
        z, _q = standardize(raw, names)
        nums = [r["num"] for r in runners]
        X.append(gbm_matrix(disc, race, z, nums))
        y.append(np.array([1 if r["finish_pos"] == 1 else 0 for r in runners]))
        Z.append(np.array([[z[n][f] for f in names] for n in nums]))
    return X, y, Z


def _winner_ll(P, Y):
    return float(np.mean([-math.log(max(p[yy == 1][0], 1e-4)) for p, yy in zip(P, Y)]))


def train(conn, disc):
    if not config.APPRENTISSAGE_AUTO:
        return {"discipline": disc, "trained": False, "reason": "réglages figés"}
    X, y, Z = dataset(conn, disc)
    n = len(X)
    if n < MIN_RACES:
        return {"discipline": disc, "trained": False, "reason": f"{n} courses < {MIN_RACES}"}
    cut = int(n * 0.75)
    mk = lambda: HistGradientBoostingClassifier(max_depth=3, learning_rate=0.06, max_iter=220,
                                                l2_regularization=1.0, min_samples_leaf=30, random_state=7)
    m = mk().fit(np.vstack(X[:cut]), np.concatenate(y[:cut]))
    P_g = []
    for x in X[cut:]:
        p = m.predict_proba(x)[:, 1]; P_g.append(p / p.sum())
    W, T = get_weights(conn, disc), get_T(conn, disc)
    P_h = [softmax(z @ np.array([W[k] for k in feature_names(disc)]), T) for z in Z[cut:]]
    ll_g, ll_h = _winner_ll(P_g, y[cut:]), _winner_ll(P_h, y[cut:])
    gain = ll_h - ll_g
    target = 0.0 if gain <= 0 else min(0.75, 0.25 + 2 * gain) * min(1.0, n / 400)
    # garde-fou : gain de log-loss > 0,01 ET borne basse de l'IC bootstrap 95 % > 0 ; variation limitée à 0,10 par ré-entraînement
    d = np.array([-math.log(max(ph[yy == 1][0], 1e-4)) + math.log(max(pg[yy == 1][0], 1e-4)) for ph, pg, yy in zip(P_h, P_g, y[cut:])])
    rng = np.random.default_rng(5)
    low = float(np.percentile([d[rng.integers(0, len(d), len(d))].mean() for _ in range(400)], 2.5)) if len(d) >= 10 else -1.0
    if not (gain > 0.01 and low > 0):
        target = 0.0
    prev = db.get_state(conn, disc, "gbm_alpha", 0.0)
    alpha = round(min(max(target, prev - 0.10), prev + 0.10), 3)
    final = mk().fit(np.vstack(X), np.concatenate(y))
    MODEL_DIR.mkdir(parents=True, exist_ok=True)
    with gzip.open(MODEL_DIR / f"{disc}.pkl.gz", "wb") as f:
        pickle.dump(final, f)
    _cache.pop(disc, None)
    db.set_state(conn, disc, "gbm_alpha", alpha)
    conn.commit()
    return {"discipline": disc, "trained": True, "races": n, "val_logloss_gbm": ll_g, "val_logloss_heur": ll_h,
            "alpha": alpha}
