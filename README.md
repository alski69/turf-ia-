# Turf IA — pronostics hippiques autonomes (Plat · Attelé · Monté · Obstacle)

Zéro saisie, zéro serveur payant. Voir [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md).

## Démarrage local
```bash
pip install -r backend/requirements.txt
cd backend
python -m pytest -q tests                 # 12 tests (parseurs, lignes, pipeline, GBM, feedback)
python -m turf.cli demo                   # données fictives -> ../web/data
cd ../web && python -m http.server 8000   # http://localhost:8000
```
## Production (gratuite)
1. Pousser ce dépôt sur GitHub ; *Settings → Pages → Source : GitHub Actions*.
2. Lancer une fois le workflow `turf` en mode **backfill** (45 jours d'historique et de résultats), puis laisser les crons tourner.
3. Ouvrir l'URL Pages sur le téléphone → « Ajouter à l'écran d'accueil ».

Commandes : `collect | predict | results | train | export | daily | nightly | backfill | demo` (`python -m turf.cli <cmd> [--date YYYY-MM-DD]`).
