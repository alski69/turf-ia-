"""TROT ATTELÉ : rk, recul, déferrage (D4/DP/DA), mode de départ, taux de disqualification."""
from .. import music as mu
from ._trot import trot_features


def features(ctx, r, f):
    trot_features(ctx, r, f)
    conn, race = ctx["conn"], ctx["race"]
    last = ctx["last_shoes"](r["horse_key"])
    sh = r.get("shoes") or "FERRE"
    f["shoe_new"] = 1.0 if (last == "FERRE" and sh != "FERRE") else (0.0 if last else None)   # 1er déferrage
    f["shoe_d4"] = 1.0 if sh == "D4" else 0.0
    fr = mu.fault_rate(ctx["items"], discs={"a"})
    f["dq_rate"] = -fr if fr is not None else None
    f["start_apt"] = ctx["start_apt"](r["horse_key"], race.get("start_mode"))
