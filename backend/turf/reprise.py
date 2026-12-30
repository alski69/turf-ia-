"""Reprise des données passées à partir des sources officielles PMU : écarts complets et surfaces.

OUTIL MANUEL : aucune tâche planifiée ne l'appelle. À lancer d'abord sur une copie de la base.
La page « partants » d'une course terminée donne l'écart de TOUS les classés (la fiche des courses passées s'arrête à 6 chevaux).
Une `fiche` : {date, dist, pen, etat, tp, p: [[nom, place, écart libellé, statut], ...]}."""
from __future__ import annotations
import datetime as dt

from .collect.pmu import parse_margin
from .collect.surfaces import surface_code
from .config import horse_key


def marges_officielles(partants):
    """-> {horse_key: longueurs derrière le vainqueur, ou None dès qu'un écart manque}. Rien n'est estimé."""
    classes = sorted((p for p in partants if p[1]), key=lambda p: p[1])
    out, cum, fiable, prev = {}, 0.0, True, None
    for i, (nom, place, ecart, _statut) in enumerate(classes):
        if i == 0:
            fiable = place == 1
        elif place != prev:
            g = parse_margin(ecart) if ecart else None
            manquants = place - prev > sum(1 for p in classes if p[1] == prev)
            if g is None or manquants:
                fiable = False
            else:
                cum += g
        out[horse_key(nom)] = round(cum, 2) if fiable else None
        prev = place
    return out


class Rapprochement:
    """Retrouve dans hist_races la course d'une fiche : même distance, date à un jour près, au moins 60 % des chevaux communs."""

    def __init__(self, conn):
        self.courses, self.chevaux = {}, {}
        for h, date, dist, disc in conn.execute("SELECT hist_id, date, distance, discipline FROM hist_races"):
            self.courses.setdefault((date, dist), []).append((h, disc))
        for h, k in conn.execute("SELECT hist_id, horse_key FROM hist_results"):
            self.chevaux.setdefault(h, set()).add(k)

    def trouver(self, date, dist, keys):
        for delta in (0, -1, 1):
            jour = (dt.date.fromisoformat(date) + dt.timedelta(delta)).isoformat()
            best = None
            for h, disc in self.courses.get((jour, dist), ()):
                connus = self.chevaux.get(h, set())
                n = len(keys & connus)
                if n >= max(2, min(len(keys), len(connus)) * 0.6) and (best is None or n > best[0]):
                    best = (n, h, disc)
            if best:
                return best[1], best[2]
        return None


def corriger(conn, fiches):
    """Écrit dans la base les surfaces connues et les écarts officiels des courses retrouvées. Retourne les compteurs."""
    r = Rapprochement(conn)
    n = {"fiches": 0, "rapprochees": 0, "surfaces": 0, "ecarts": 0}
    for f in fiches:
        n["fiches"] += 1
        courus = [p for p in f["p"] if p[0] and p[3] != "NON_PARTANT"]
        trouve = r.trouver(f["date"], f.get("dist"), {horse_key(p[0]) for p in courus})
        if not trouve:
            continue
        hid, disc = trouve
        n["rapprochees"] += 1
        s = surface_code(f.get("pen") or f.get("etat"), f.get("tp"), disc)
        if s != "INCONNUE":
            n["surfaces"] += conn.execute("UPDATE hist_races SET surface=? WHERE hist_id=?", (s, hid)).rowcount
        if disc in ("PLAT", "OBSTACLE"):
            for key, marge in marges_officielles(courus).items():
                n["ecarts"] += conn.execute("UPDATE hist_results SET margin=? WHERE hist_id=? AND horse_key=?",
                                            (marge, hid, key)).rowcount
    conn.commit()
    return n
