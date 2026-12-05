"""PLAT : valeur handicap, remise de poids, aptitude distance/terrain, vitesse de pointe, numéro de corde."""
from ._galop import galop_features


def features(ctx, r, f):
    galop_features(ctx, r, f)
