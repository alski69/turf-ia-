"""Un moteur par discipline. Chaque module expose features(ctx, runner, f) qui complète le dict f
avec SES variables propres ; les features communs (forme, lignes, jockey…) restent dans features.py.
Pour ajouter une discipline : créer un module, l'enregistrer ici et déclarer ses poids dans disciplines.py."""
from . import plat, attele, monte, obstacle

ENGINES = {"PLAT": plat, "ATTELE": attele, "MONTE": monte, "OBSTACLE": obstacle}
