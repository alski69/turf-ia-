"""Erreurs non bloquantes : la publication continue, mais l'erreur est écrite et comptée au lieu de disparaître."""
import collections, logging

log = logging.getLogger("turf.alertes")
COMPTE = collections.Counter()


def signaler(lieu, erreur):
    COMPTE[lieu] += 1
    if COMPTE[lieu] <= 3:                                   # les trois premières en détail, ensuite on compte seulement
        print(f"::warning::{lieu}: {type(erreur).__name__}: {str(erreur)[:200]}")   # visible en tête de l'exécution GitHub
        log.warning("%s: %r", lieu, erreur)


def bilan():
    if COMPTE:
        print({"erreurs_non_bloquantes": dict(COMPTE)})
    return dict(COMPTE)
