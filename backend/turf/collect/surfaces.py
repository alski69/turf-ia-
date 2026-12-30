"""Surface d'une course en code unique, quel que soit l'hippodrome. Dictionnaire strict : tout libellé absent reste INCONNUE."""
import unicodedata

PSF, GAZON, SABLE, POUZZOLANE, CENDREE, INCONNUE = "PSF", "GAZON", "SABLE", "POUZZOLANE", "CENDREE", "INCONNUE"

# libellés de piste synthétique : toujours prioritaires (la source indique parfois « GAZON » comme type sur ces mêmes courses)
GOING_PSF = ("PSF", "PSF STANDARD", "PSF RAPIDE", "PSF LENTE", "PSF TRES LENTE", "PSF TRES RAPIDE")
# mots du pénétromètre du gazon (plat et obstacle seulement)
GOING_GAZON = ("TRES LEGER", "LEGER", "BON LEGER", "BON", "BON SOUPLE", "SOUPLE", "TRES SOUPLE", "COLLANT", "LOURD", "TRES LOURD")
# type de piste donné seul. « GAZON » est volontairement absent : la source le met aussi sur des courses en PSF.
TRACK = {"PSF": PSF, "HERBE": GAZON, "SABLE": SABLE, "POUZZOLANE": POUZZOLANE, "CENDREE": CENDREE}


def _norm(text):
    t = unicodedata.normalize("NFKD", str(text or "")).encode("ascii", "ignore").decode().upper()
    return " ".join(t.replace("-", " ").split())


def surface_code(going, track_type=None, discipline=None):
    g = _norm(going)
    if g in GOING_PSF or _norm(track_type) in GOING_PSF:
        return PSF
    if discipline in ("PLAT", "OBSTACLE") and g in GOING_GAZON:
        return GAZON
    return TRACK.get(_norm(track_type)) or TRACK.get(g) or INCONNUE
