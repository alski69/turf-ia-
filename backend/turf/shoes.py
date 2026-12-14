"""Ferrure au trot : ce que porte chaque bipède (antérieurs / postérieurs) : F = ferré, P = plaqué (« protégé » au PMU), D = déferré.

Codes stockés (compatibles avec les anciens) :
    FERRE, D4, DA, DP                 (anciens codes, inchangés)
    P4, PA, PP                        plaqué des 4 / des antérieurs / des postérieurs
    DA_PP, DP_PA                      déferré d'un bipède et plaqué de l'autre

Avant décembre 2026, le « plaqué » était lu comme « ferré » : une ligne ancienne (shoes_raw vide) ne dit donc que la partie
« déferré ». Toute comparaison avec une course ancienne se fait sur cette seule partie, pour ne jamais affirmer un faux changement."""
from __future__ import annotations

SIDES = {"FERRE": ("F", "F"), "D4": ("D", "D"), "DA": ("D", "F"), "DP": ("F", "D"),
         "P4": ("P", "P"), "PA": ("P", "F"), "PP": ("F", "P"), "DA_PP": ("D", "P"), "DP_PA": ("P", "D")}
CODE = {v: k for k, v in SIDES.items()}

LABEL = {"FERRE": "ferré", "D4": "déferré des 4", "DA": "déferré des antérieurs", "DP": "déferré des postérieurs",
         "P4": "plaqué des 4", "PA": "plaqué des antérieurs", "PP": "plaqué des postérieurs",
         "DA_PP": "déferré des antérieurs et plaqué des postérieurs", "DP_PA": "déferré des postérieurs et plaqué des antérieurs"}
LIGHT = {"F": 0.0, "P": 0.5, "D": 1.0}          # plaqué = allègement partiel (entre ferré et déferré)


def from_sides(ant, post):
    return CODE.get((ant or "F", post or "F"), "FERRE")


def label(code):
    return LABEL.get(code, str(code or "").lower() or "inconnue")


def d_part(code):
    """Partie « déferré » seule (P compte comme F) : le seul élément fiable dans les lignes anciennes."""
    if code not in SIDES:
        return code
    a, p = SIDES[code]
    return from_sides("D" if a == "D" else "F", "D" if p == "D" else "F")


def lightness(code):
    """0 = ferré des 4 … 2 = déferré des 4 (plaqué = 0,5 par bipède)."""
    a, p = SIDES.get(code, ("F", "F"))
    return LIGHT[a] + LIGHT[p]


def d4_level(code):
    """Variable « déferré des 4 » du modèle : 1 déferré des 4 ; 4 pieds allégés avec du plaqué = demi-effet (0,75 / 0,5) ; sinon 0."""
    a, p = SIDES.get(code, ("F", "F"))
    if a == "F" or p == "F":
        return 0.0
    return (LIGHT[a] + LIGHT[p]) / 2.0


def change(old, old_exact, new):
    """Changement de ferrure entre la dernière course connue et aujourd'hui -> {"from","to","kind"} ou None.
    old_exact = False : la course précédente a été lue avant la prise en compte du plaqué -> on ne compare que la partie « déferré »."""
    if not old or not new:
        return None
    a, b = (old, new) if old_exact else (old, d_part(new))
    if a == b:
        return None
    la, lb = lightness(a), lightness(b)
    kind = "DEFERRE" if lb > la else "REFERRE" if lb < la else "MODIFIE"
    return {"from": old, "to": new, "kind": kind, "exact": bool(old_exact)}
