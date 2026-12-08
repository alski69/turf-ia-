"""Orchestrateur de flux : chaque source est indépendante ; l'échec de l'une ne bloque pas les autres.
Pour brancher une nouvelle source (France Galop, Le Trot…), ajouter une fonction (conn, date)->dict à SOURCES."""
from __future__ import annotations
import logging
from . import pmu, weather, zeturf

log = logging.getLogger("turf.sources")


def _pmu(conn, date, history=True):
    return pmu.collect_day(conn, date, history=history)


def _weather(conn, date, history=True):
    return {"weather_races": weather.enrich_day(conn, date)}


def _zeturf(conn, date, history=True):
    return zeturf.collect_day(conn, date, history)


SOURCES = [("pmu", _pmu), ("meteo", _weather), ("zeturf", _zeturf)]     # l'ordre compte : PMU crée les courses, la météo les complète


def collect_all(conn, date, history=True):
    report = {}
    for name, fn in SOURCES:
        try:
            report[name] = fn(conn, date, history)
        except Exception as e:                      # panne réseau/format : on journalise et on continue
            log.error("source %s en échec: %s", name, e)
            report[name] = {"error": str(e)}
    return report
