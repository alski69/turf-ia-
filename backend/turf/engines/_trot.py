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
    """Ferrure (commun attelé / monté) :
    shoe_new = 1er allègement : 1 s'il était ferré à sa dernière course et qu'il est déferré aujourd'hui ; 0,5 s'il passe de ferré
               à seulement plaqué (connu uniquement quand la course précédente a été lue avec le plaqué) ;
    shoe_d4  = déferré des 4 (1) ; 4 pieds allégés avec du plaqué = demi-effet (0,75 / 0,5) ; sinon 0."""
    from ..shoes import d_part, d4_level
    race = ctx["race"]
    last, exact = ctx["last_shoes"](r["horse_key"])
    sh = r.get("shoes")
    if sh is None and race.get("source") == "ZETURF":
        sh, inferred = last, True              # ferrure inconnue (ZEturf) : reprise de la dernière ferrure CONNUE, jamais « ferré » par défaut
    else:
        sh, inferred = sh or "FERRE", False
    if inferred or not last:
        f["shoe_new"] = None
    elif d_part(last) == "FERRE" and d_part(sh) != "FERRE":
        f["shoe_new"] = 1.0
    elif exact and last == "FERRE" and sh != "FERRE":
        f["shoe_new"] = 0.5
    else:
        f["shoe_new"] = 0.0
    f["shoe_d4"] = None if sh is None else d4_level(sh)
