"""Journal d'auto-apprentissage lisible : tendance, comparaison à la base experte, corrections appliquées, erreurs marquantes."""
from __future__ import annotations
import json
from . import config
from . import db, config
from .disciplines import SPECS, LABELS
from .engine import feature_names, get_weights, DEFAULT_T


def _ll(m):
    return round(sum(x["logloss"] for x in m) / len(m), 3) if m else None


def leak_check(conn, disc, last=600):
    """Détecteur de fuite : classe les chevaux avec UNE variable à la fois. Une variable honnête trouve rarement le gagnant plus
    de 2,5 fois mieux que le hasard ; au-delà, le futur s'est probablement glissé dans les données."""
    rows = db.rows(conn, """SELECT p.race_id, p.z_json, ru.finish_pos FROM predictions p JOIN runners ru USING(race_id, num)
        WHERE ru.status='PARTANT' AND p.race_id IN (SELECT race_id FROM race_metrics WHERE discipline=? ORDER BY date DESC LIMIT ?)""", (disc, last))
    races = {}
    for r in rows:
        races.setdefault(r["race_id"], []).append((json.loads(r["z_json"]), r["finish_pos"]))
    hit, n, size = {}, 0, 0
    for l in races.values():
        if len(l) < 4 or not any(fp == 1 for _, fp in l):
            continue
        n += 1; size += len(l)
        for f in l[0][0]:
            vals = [z.get(f, 0.0) for z, _ in l]
            if max(vals) == min(vals):
                continue
            hit[f] = hit.get(f, 0) + (max(l, key=lambda t: t[0].get(f, 0.0))[1] == 1)
    if n < 100 or not hit:
        return None
    chance = n / size
    f, h = max(hit.items(), key=lambda kv: kv[1])
    rate = h / n
    return {"feature": LABELS.get(f, f), "top1": round(rate, 3), "chance": round(chance, 3),
            "suspect": rate > max(0.30, 2.5 * chance)}


def build(conn):
    out = {"disciplines": {}, "events": db.get_state(conn, "GLOBAL", "events", [])}
    for disc in config.DISCIPLINES:
        m = db.rows(conn, "SELECT * FROM race_metrics WHERE discipline=? AND race_id NOT IN " + db.BILAN_EXCL_SQL +
                    " ORDER BY date DESC, race_id DESC LIMIT 400", (disc,))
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
                                  WHERE r.discipline=? AND pm.tags<>'' AND r.race_id NOT IN """ + db.BILAN_EXCL_SQL + """ GROUP BY pm.tags ORDER BY n DESC LIMIT 6""", (disc,))
        misses = db.rows(conn, """SELECT r.date, r.hippodrome, ru.name, pm.pred_rank, pm.actual_pos, pm.tags, pm.note
                                  FROM post_mortem pm JOIN races r USING(race_id) JOIN runners ru USING(race_id, num)
                                  WHERE r.discipline=? AND r.race_id NOT IN """ + db.BILAN_EXCL_SQL + """ AND ((pm.pred_rank<=3 AND (pm.actual_pos IS NULL OR pm.actual_pos>8))
                                  OR (pm.actual_pos<=3 AND pm.pred_rank>=8)) ORDER BY r.date DESC LIMIT 6""", (disc,))
        lk = leak_check(conn, disc)
        if lk and lk["suspect"]:
            out["events"] = out["events"] + [{"date": m[0]["date"], "type": "FUITE_POSSIBLE", "discipline": disc,
                "text": f"{SPECS[disc]['label']} : « {lk['feature']} » devine le gagnant dans {lk['top1']:.0%} des courses "
                        f"(hasard {lk['chance']:.0%}) — fuite de données possible, résultats à ne pas croire"}]
        out["disciplines"][disc] = {
            "label": SPECS[disc]["label"], "races_scored": len(m), "logloss_recent": _ll(recent),
            "logloss_previous": _ll(prev) if prev else None, "trend": trend,
            "corrections": corrections, "error_causes": causes, "notable_errors": misses,
            "updates": db.get_state(conn, disc, "n_updates", 0), "temperature": db.get_state(conn, disc, "temperature", DEFAULT_T),
            "gbm_alpha": db.get_state(conn, disc, "gbm_alpha", 0.0)}
    out["fige"] = not config.APPRENTISSAGE_AUTO
    return out
