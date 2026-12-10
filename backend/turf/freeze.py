"""Blocage (« gel ») des blocs qui dépendent du favori du marché : méthode experte (3 favoris + tournoi) et opportunités.

Problème : ces blocs étaient recalculés à chaque relevé de cotes ; si le favori changeait (même 2 minutes avant le départ),
tout changeait. Désormais :
  - dès que TOUS les partants d'une course ont une cote (au moins MIN_PRICED), le bloc calculé à CETTE publication est enregistré (« figé ») ;
  - si aucune cote n'est arrivée avant le départ (ou si la course est réglée), il est figé à ce moment-là, au plus tard ;
  - ensuite, chaque publication réaffiche le bloc figé tel quel : les cotes ultérieures ne le modifient plus.
Ne touche ni à notre pronostic ni aux probabilités : seulement à l'affichage de ces deux blocs.
"""
from __future__ import annotations
import datetime as dt
import json

KINDS = ("expert", "opportunities")
MIN_PRICED = 3


def load(conn, race_id):
    out = {}
    for r in conn.execute("SELECT kind, payload FROM frozen_blocks WHERE race_id=?", (race_id,)):
        try:
            out[r["kind"]] = json.loads(r["payload"])
        except Exception:
            pass                                   # ligne illisible : on recalculera et on réécrira
    return out


def reason_to_freeze(race, n_priced, now_ms=None, n_total=None):
    """'cotes' si tous les partants sont cotés (et au moins MIN_PRICED) ; 'depart' si la course a commencé / est réglée ;
    sinon None (on attend). Sans n_total connu : seuil MIN_PRICED seul."""
    if n_priced >= MIN_PRICED and (n_total is None or n_priced >= n_total):
        return "cotes"
    now_ms = now_ms if now_ms is not None else dt.datetime.now(dt.timezone.utc).timestamp() * 1000
    if race.get("status") == "SETTLED" or (race.get("start_ts") and race["start_ts"] <= now_ms):
        return "depart"
    return None


def valid(payload):
    return isinstance(payload, dict) and "error" not in payload and bool(payload)


def resolve(conn, race, kind, computed, frozen, n_priced, now=None, n_total=None):
    """Bloc à publier : le bloc figé s'il existe ; sinon le bloc calculé, figé maintenant si les conditions sont réunies."""
    if kind in frozen:
        return frozen[kind]
    if not valid(computed):
        return computed                            # erreur ou bloc absent : jamais figé, on recalculera
    now = now or dt.datetime.now(dt.timezone.utc)
    reason = reason_to_freeze(race, n_priced, now.timestamp() * 1000, n_total)
    if reason is None:
        return {**computed, "frozen": None}        # en attente des cotes
    payload = {**computed, "frozen": {"at": now.isoformat(timespec="seconds"), "reason": reason, "odds_count": n_priced}}
    conn.execute("INSERT OR REPLACE INTO frozen_blocks(race_id, kind, payload, frozen_at, reason, odds_count) VALUES(?,?,?,?,?,?)",
                 (race["race_id"], kind, json.dumps(payload), payload["frozen"]["at"], reason, n_priced))
    conn.commit()
    return payload
