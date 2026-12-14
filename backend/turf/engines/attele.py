"""TROT ATTELÉ : rk, recul, déferrage (D4/DP/DA), mode de départ, taux de disqualification."""
from .. import music as mu
from ._trot import trot_features, shoe_features


def features(ctx, r, f):
    trot_features(ctx, r, f)
    conn, race = ctx["conn"], ctx["race"]
    shoe_features(ctx, r, f)
    fr = mu.fault_rate(ctx["items"], discs={"a"})
    f["dq_rate"] = -fr if fr is not None else None
    f["start_apt"] = ctx["start_apt"](r["horse_key"], race.get("start_mode"))
