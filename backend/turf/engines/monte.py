"""TROT MONTÉ : spécialité sous la selle (lettre 'm'), poids porté, sûreté des allures, expérience."""
import math
from .. import music as mu
from ._trot import trot_features, shoe_features


def features(ctx, r, f):
    trot_features(ctx, r, f)
    shoe_features(ctx, r, f)
    items = ctx["items"]
    f["monte_form"] = mu.form(items, discs={"m"})
    f["monte_wr"] = mu.win_rate(items, discs={"m"})
    f["weight_neg"] = -r["weight"] if r.get("weight") else None
    fr = mu.fault_rate(items, discs={"m"})
    f["gait_fault"] = -fr if fr is not None else None
    f["monte_exp"] = math.log1p(sum(1 for i in items if i["disc"] == "m"))
