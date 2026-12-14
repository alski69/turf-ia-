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


def shoe_features(ctx, r, f):
    """Ferrure : 1er déferrage (ferré à la dernière course connue, déferré aujourd'hui) et déferré des 4. Commun à l'attelé et au monté."""
    race = ctx["race"]
    last = ctx["last_shoes"](r["horse_key"])
    sh = r.get("shoes")
    if sh is None and race.get("source") == "ZETURF":
        sh, inferred = last, True              # ferrure inconnue (ZEturf) : reprise de la dernière ferrure CONNUE, jamais « ferré » par défaut
    else:
        sh, inferred = sh or "FERRE", False
    # « 1er déferrage » n'est affirmé que sur une ferrure réellement lue ; inférée ou inconnue -> pas d'information
    f["shoe_new"] = None if (inferred or not last) else (1.0 if (last == "FERRE" and sh != "FERRE") else 0.0)
    f["shoe_d4"] = None if sh is None else (1.0 if sh == "D4" else 0.0)
