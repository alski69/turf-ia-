"""Variables communes au trot : réductions kilométriques corrigées du rendement de distance, recul."""
import statistics

YIELD = 0.12   # s/km perdues par 100 m de distance en plus


def trot_features(ctx, r, f):
    D, h = ctx["D"], ctx["hist"]
    adj = [x["rk"] + YIELD * (D - (x["distance"] or D)) / 100.0 for x in h[:12] if x.get("rk") and x["code"] == "OK"]
    f["rk_best"] = -min(adj) if adj else None
    f["rk_recent"] = -statistics.median(adj[:5]) if adj else None
    same = [x["rk"] for x in h if x.get("rk") and x["code"] == "OK" and x["distance"] and abs(x["distance"] - D) <= 150]
    f["rk_dist"] = -min(same) if same else None
    f["recul"] = -(r.get("extra_dist") or 0)
