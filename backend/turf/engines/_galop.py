"""Variables communes aux disciplines au galop (plat, obstacle) : handicap, poids, vitesse, corde."""


def galop_features(ctx, r, f):
    D, h = ctx["D"], ctx["hist"]
    f["hv"] = r.get("handicap_value")
    f["weight_neg"] = -r["weight"] if r.get("weight") else None
    lastw = next((x["weight"] for x in h if x.get("weight")), None)
    f["wdelta"] = (lastw - r["weight"]) if (lastw and r.get("weight")) else None   # remise de poids
    rks = [x["rk"] for x in h[:8] if x.get("rk") and x["code"] == "OK" and x["distance"]
           and abs(x["distance"] - D) <= 0.2 * max(D, 1)]
    f["speed_peak"] = -min(rks) if rks else None
    plat_value_features(ctx, r, f)
    db = ctx["draw_bias"]
    f["draw_adv"] = db.get(min(r["draw"], 14)) if r.get("draw") and db else None


def _coherence(ctx):
    """France Galop : Valeur = poids porté - référence, donc (poids - valeur) est constant dans une course de handicap cohérente.
    Retourne (médiane de poids - valeur, cohérente ?) ; cohérente = au moins 8 partants documentés dont 70 % à ±0,5 kg de la médiane."""
    if "_hv_coh" in ctx:
        return ctx["_hv_coh"]
    d = [x["weight"] - x["handicap_value"] for x in ctx.get("runners", []) if x.get("weight") and x.get("handicap_value") is not None]
    res = (None, False)
    if len(d) >= 8:
        med = sorted(d)[len(d) // 2]
        res = (med, sum(abs(v - med) <= 0.5 for v in d) >= 0.7 * len(d))
    ctx["_hv_coh"] = res
    return res


def plat_value_features(ctx, r, f):
    """hv_diff : écart de (poids - valeur) à la médiane de la course, SEULEMENT si la course est cohérente (sinon None : pas d'information).
    hv_delta : variation de la valeur du cheval depuis sa dernière course connue chez nous. Les deux sont facultatives (None = moyenne du lot)."""
    f["hv_diff"] = f["hv_delta"] = None
    if ctx["race"].get("discipline") != "PLAT":
        return
    med, ok = _coherence(ctx)
    if ok and r.get("weight") and r.get("handicap_value") is not None:
        f["hv_diff"] = -((r["weight"] - r["handicap_value"]) - med)       # valeur plus haute que le poids ne l'impose = mieux classé
    if r.get("handicap_value") is not None:
        q = ctx["conn"].execute("""SELECT handicap_value v FROM runners JOIN races USING(race_id) WHERE horse_key=? AND date<?
            AND runners.status='PARTANT' AND handicap_value IS NOT NULL ORDER BY date DESC LIMIT 1""", (r["horse_key"], ctx["race"]["date"])).fetchone()
        if q:
            f["hv_delta"] = r["handicap_value"] - q["v"]
