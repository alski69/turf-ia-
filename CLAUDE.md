# Turf IA : règles de travail (demande du propriétaire, 30/12/2026)

Le moteur est FIGÉ : il ne modifie plus ses poids, sa température, sa part du marché ni ses pénalités de lui-même.
Réglages en service : `backend/turf/reglages_figes.json` (et les constantes du code, dont `disciplines.py`).

Toute proposition d'ajustement :
1. Se fait sur une branche isolée, jamais directement sur `main` (la version en ligne).
2. Est testée sur des données historiques, chaque jour n'étant appris que sur les jours précédents.
3. Est mesurée (précision et erreur, avec intervalle de confiance) contre les réglages en service.
4. Est présentée au propriétaire sous forme de bilan. Rien n'est appliqué sans son accord explicite.

Les statistiques tirées des courses (formes, lignes, réussite des jockeys) continuent de se mettre à jour : ce sont des données, pas des règles.
