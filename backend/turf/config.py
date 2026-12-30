"""Configuration centrale (chemins, normalisation des disciplines)."""
import os, pathlib, re, unicodedata

ROOT = pathlib.Path(__file__).resolve().parents[2]
DB_PATH = pathlib.Path(os.environ.get("TURF_DB", ROOT / "data" / "turf.sqlite"))
EXPORT_DIR = pathlib.Path(os.environ.get("TURF_EXPORT", ROOT / "web" / "data"))
PMU_BASE = os.environ.get("PMU_BASE", "https://online.turfinfo.api.pmu.fr/rest/client/7")
DISCIPLINES = ("PLAT", "ATTELE", "MONTE", "OBSTACLE")
TROT = ("ATTELE", "MONTE")
# GEL (demande du 30/12/2026) : le modèle ne modifie plus ses règles. Les réglages en service sont lus dans
# turf/reglages_figes.json. Ne repasser à True que sur une branche d'essai, jamais sur la version en ligne sans accord écrit.
APPRENTISSAGE_AUTO = False

# Corrections de données du 30/12/2026, ÉTEINTES : elles changent des pronostics. Ne passer à True qu'avec l'accord du propriétaire,
# après lecture du bilan de rejeu.
LIGNES_PAR_SURFACE = False        # lignes : même discipline ET même surface, tous hippodromes (PSF Deauville/Chantilly réunis ; Vincennes seul)
MARGES_SANS_ESTIMATION = False    # écart illisible ou manquant : longueurs inconnues (au lieu de 1,5 estimée) ; valeurs absurdes ignorées
GAINS_ZERO_REELS = False          # PMU : un cheval ayant couru sans rien gagner vaut 0 (au lieu de « inconnu »)

_DISC = {"PLAT": "PLAT", "ATTELE": "ATTELE", "MONTE": "MONTE", "TROTATTELE": "ATTELE", "TROTMONTE": "MONTE",
         "HAIE": "OBSTACLE", "HAIES": "OBSTACLE", "STEEPLE": "OBSTACLE", "STEEPLECHASE": "OBSTACLE",
         "CROSS": "OBSTACLE", "CROSSCOUNTRY": "OBSTACLE", "OBSTACLE": "OBSTACLE"}


def norm_discipline(s):
    """Discipline PMU -> PLAT | ATTELE | MONTE | OBSTACLE (None si inconnue). Accents, espaces, tirets et soulignés ignorés :
    'STEEPLECHASE', 'Steeple-Chase', 'STEEPLE_CHASE', 'steeple chase' -> OBSTACLE. Avant, 'STEEPLECHASE' (écriture PMU)
    n'était pas reconnu et la course était sautée sans message (ex. Pau R2 C5 et C7)."""
    t = unicodedata.normalize("NFKD", str(s or "")).encode("ascii", "ignore").decode().upper()
    return _DISC.get(re.sub(r"[^A-Z]", "", t))


def horse_key(name):
    """Clé stable d'un cheval : nom sans accents/ponctuation, majuscules."""
    s = unicodedata.normalize("NFKD", str(name or "")).encode("ascii", "ignore").decode()
    return re.sub(r"[^A-Z0-9]", "", s.upper())


GOING_SCORE = [  # mot-clé -> 0 (léger) .. 1 (très pénible)
    ("TRES LOURD", 1.0), ("LOURD", 0.9), ("COLLANT", 0.8), ("TRES SOUPLE", 0.75),
    ("SOUPLE", 0.6), ("TRES SOUPLE", 0.75), ("BON SOUPLE", 0.45), ("BON", 0.3),
    ("TRES LEGER", 0.05), ("LEGER", 0.1), ("SEC", 0.05), ("RAPIDE", 0.1), ("STANDARD", 0.3),
    ("PSF", 0.3), ("FIBRE", 0.3)]


def going_score(text):
    t = unicodedata.normalize("NFKD", str(text or "")).encode("ascii", "ignore").decode().upper()
    for k, v in sorted(GOING_SCORE, key=lambda kv: -len(kv[0])):
        if k in t:
            return v
    return None
