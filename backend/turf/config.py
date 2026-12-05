"""Configuration centrale (chemins, normalisation des disciplines)."""
import os, pathlib, re, unicodedata

ROOT = pathlib.Path(__file__).resolve().parents[2]
DB_PATH = pathlib.Path(os.environ.get("TURF_DB", ROOT / "data" / "turf.sqlite"))
EXPORT_DIR = pathlib.Path(os.environ.get("TURF_EXPORT", ROOT / "web" / "data"))
PMU_BASE = os.environ.get("PMU_BASE", "https://online.turfinfo.api.pmu.fr/rest/client/7")
DISCIPLINES = ("PLAT", "ATTELE", "MONTE", "OBSTACLE")
TROT = ("ATTELE", "MONTE")

_DISC = {"PLAT": "PLAT", "ATTELE": "ATTELE", "MONTE": "MONTE", "TROT_ATTELE": "ATTELE",
         "TROT_MONTE": "MONTE", "HAIE": "OBSTACLE", "STEEPLE": "OBSTACLE",
         "STEEPLE-CHASE": "OBSTACLE", "STEEPLE_CHASE": "OBSTACLE", "CROSS": "OBSTACLE",
         "CROSS-COUNTRY": "OBSTACLE", "CROSS_COUNTRY": "OBSTACLE", "OBSTACLE": "OBSTACLE"}


def norm_discipline(s):
    return _DISC.get(str(s or "").strip().upper().replace(" ", "_"))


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
