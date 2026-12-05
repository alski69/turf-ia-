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
    db = ctx["draw_bias"]
    f["draw_adv"] = db.get(min(r["draw"], 14)) if r.get("draw") and db else None
