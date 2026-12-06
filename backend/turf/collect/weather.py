"""Météo Open-Meteo (gratuit, sans clé). Sert à compléter la météo PMU et à ESTIMER l'état du terrain
(gazon) quand il n'est pas publié : pluie cumulée sur les 3 derniers jours + le jour de course."""
from __future__ import annotations
import json, logging
from .. import db
from . import pmu

log = logging.getLogger("turf.weather")
URL = "https://api.open-meteo.com/v1/forecast"
COORDS = {  # lat, lon des principaux hippodromes (compléter au besoin ; inconnu => pas de météo, pas d'erreur)
    "VINCENNES": (48.833, 2.439), "LONGCHAMP": (48.857, 2.233), "AUTEUIL": (48.848, 2.255),
    "SAINT-CLOUD": (48.84, 2.22), "ENGHIEN": (48.97, 2.31), "MAISONS-LAFFITTE": (48.945, 2.145),
    "CHANTILLY": (49.19, 2.48), "DEAUVILLE": (49.35, 0.07), "CABOURG": (49.28, -0.12),
    "COMPIEGNE": (49.4, 2.82), "FONTAINEBLEAU": (48.4, 2.7), "LE MANS": (48.0, 0.2),
    "CAGNES-SUR-MER": (43.66, 7.15), "MARSEILLE BORELY": (43.26, 5.38), "LYON-PARILLY": (45.73, 4.89),
    "TOULOUSE": (43.58, 1.4), "BORDEAUX LE BOUSCAT": (44.87, -0.6), "PAU": (43.31, -0.37), "VICHY": (46.12, 3.43)}


def parse_weather(js, date_iso):
    """-> {'rain_day','rain_3d','temp_max','wind_max'} ou None. Les valeurs None de l'API sont ignorées."""
    d = (js or {}).get("daily") or {}
    days = d.get("time") or []
    if date_iso not in days:
        return None
    i = days.index(date_iso)
    g = lambda k, j: (d.get(k) or [None] * len(days))[j] or 0.0
    return {"rain_day": g("precipitation_sum", i),
            "rain_3d": sum(g("precipitation_sum", j) for j in range(max(0, i - 3), i + 1)),
            "temp_max": g("temperature_2m_max", i), "wind_max": g("wind_speed_10m_max", i)}


def estimate_going_score(rain_3d, track_type):
    """Heuristique : 0.2 (sec) + 0.04/mm de pluie cumulée, plafonné à 0.9. Seulement pour l'herbe."""
    if str(track_type or "").upper() not in ("HERBE", "GAZON", ""):
        return None
    return round(min(0.9, 0.2 + 0.04 * rain_3d), 2)


def fetch(hippodrome, date_iso):
    c = COORDS.get(str(hippodrome).upper())
    if not c:
        return None
    r = pmu.SESSION.get(URL, params={"latitude": c[0], "longitude": c[1], "timezone": "Europe/Paris", "past_days": 3,
        "forecast_days": 3, "daily": "precipitation_sum,temperature_2m_max,wind_speed_10m_max"}, timeout=20)
    r.raise_for_status()
    return parse_weather(r.json(), date_iso)


def enrich_day(conn, date_iso):
    """Complète weather_json et, si absent, going_score des courses du jour. Jamais bloquant."""
    n = 0
    for hippo in {r["hippodrome"] for r in db.rows(conn, "SELECT DISTINCT hippodrome FROM races WHERE date=?", (date_iso,))}:
        try:
            w = fetch(hippo, date_iso)
        except Exception as e:
            log.warning("météo %s indisponible: %s", hippo, e); continue
        if not w:
            continue
        for r in db.rows(conn, "SELECT race_id, track_type, going_score, weather_json FROM races WHERE date=? AND hippodrome=?",
                         (date_iso, hippo)):
            gs = r["going_score"] if r["going_score"] is not None else estimate_going_score(w["rain_3d"], r["track_type"])
            conn.execute("UPDATE races SET going_score=?, weather_json=? WHERE race_id=?",
                         (gs, json.dumps({**json.loads(r["weather_json"] or "{}"), **w}), r["race_id"]))
            n += 1
    conn.commit()
    return n
