"""OBSTACLE : forme à l'obstacle (haies/steeple/cross), sûreté (chutes), handicap, poids."""
from .. import music as mu
from ._galop import galop_features


def features(ctx, r, f):
    galop_features(ctx, r, f)
    items, discs = ctx["items"], ctx["mdiscs"]
    f["obst_form"] = mu.form(items, discs=discs)
    fr = mu.fault_rate(items, discs=discs)
    f["fall_rate"] = -fr if fr is not None else None
    f["jump_exp"] = __import__("math").log1p(sum(1 for i in items if i["disc"] in discs))
