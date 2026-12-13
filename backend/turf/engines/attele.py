"""TROT ATTELÉ : rk, recul, déferrage (D4/DP/DA), mode de départ, taux de disqualification."""
from .. import music as mu
from ._trot import trot_features


def features(ctx, r, f):
    trot_features(ctx, r, f)
    conn, race = ctx["conn"], ctx["race"]
    last = ctx["last_shoes"](r["horse_key"])
    sh = r.get("shoes")
    if sh is None and race.get("source") == "ZETURF":
        sh, inferred = last, True              # ferrure inconnue (ZEturf) : reprise de la dernière ferrure CONNUE, jamais « ferré » par défaut
    else:
        sh, inferred = sh or "FERRE", False
    # « 1er déferrage » n'est affirmé que sur une ferrure réellement lue ; inférée ou inconnue -> pas d'information
    f["shoe_new"] = None if (inferred or not last) else (1.0 if (last == "FERRE" and sh != "FERRE") else 0.0)
    f["shoe_d4"] = None if sh is None else (1.0 if sh == "D4" else 0.0)
    fr = mu.fault_rate(ctx["items"], discs={"a"})
    f["dq_rate"] = -fr if fr is not None else None
    f["start_apt"] = ctx["start_apt"](r["horse_key"], race.get("start_mode"))
