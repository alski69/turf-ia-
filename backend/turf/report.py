"""Journal d'auto-apprentissage lisible : tendance, comparaison à la base experte, corrections appliquées, erreurs marquantes."""
from __future__ import annotations
import json
from . import db, config
from .disciplines import SPECS, LABELS
from .engine import feature_names, get_weights, DEFAULT_T


def _ll(m):
    return round(sum(x["logloss"] for x in m) / len(m), 3) if m else None


def build(conn):
    out = {"disciplines": {}, "events": db.get_state(conn, "GLOBAL", "events", [])}
    for disc in config.DISCIPLINES:
        m = db.rows(conn, "SELECT * FROM race_metrics WHERE discipline=? ORDER BY date DESC, race_id DESC LIMIT 400", (disc,))
        if not m:
            continue
        recent, prev = m[:50], m[50:100]
        trend = None
        if len(prev) >= 30 and len(recent) >= 30:
            d = _ll(prev) - _ll(recent)               # positif = l'app s'améliore
            trend = "amélioration" if d > 0.03 else "dégradation" if d < -0.03 else "stable"
        w0, w = SPECS[disc]["weights"], get_weights(conn, disc)
        drift = sorted(((w[k] - w0[k], k) for k in feature_names(disc)), key=lambda t: -abs(t[0]))[:6]
        corrections = [{"feature": LABELS.get(k, k), "from": round(w0[k], 2), "to": round(w[k], 2),
                        "text": f"{LABELS.get(k, k)} : {'renforcé' if d > 0 else 'réduit'} ({w0[k]:.2f} → {w[k]:.2f})"}
                       for d, k in drift if abs(d) >= 0.01]
        causes = db.rows(conn, """SELECT pm.tags, COUNT(*) n FROM post_mortem pm JOIN races r USING(race_id)
                                  WHERE r.discipline=? AND pm.tags<>'' GROUP BY pm.tags ORDER BY n DESC LIMIT 6""", (disc,))
        misses = db.rows(conn, """SELECT r.date, r.hippodrome, ru.name, pm.pred_rank, pm.actual_pos, pm.tags, pm.note
                                  FROM post_mortem pm JOIN races r USING(race_id) JOIN runners ru USING(race_id, num)
                                  WHERE r.discipline=? AND ((pm.pred_rank<=3 AND (pm.actual_pos IS NULL OR pm.actual_pos>8))
                                  OR (pm.actual_pos<=3 AND pm.pred_rank>=8)) ORDER BY r.date DESC LIMIT 6""", (disc,))
        out["disciplines"][disc] = {
            "label": SPECS[disc]["label"], "races_scored": len(m), "logloss_recent": _ll(recent),
            "logloss_previous": _ll(prev) if prev else None, "trend": trend,
            "corrections": corrections, "error_causes": causes, "notable_errors": misses,
            "updates": db.get_state(conn, disc, "n_updates", 0), "temperature": db.get_state(conn, disc, "temperature", DEFAULT_T),
            "gbm_alpha": db.get_state(conn, disc, "gbm_alpha", 0.0)}
    return out
