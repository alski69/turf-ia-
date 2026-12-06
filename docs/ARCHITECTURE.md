# Turf IA — architecture technique

Coût d'infrastructure : **0 €**. Aucun serveur : un cron GitHub Actions collecte, calcule et publie des JSON statiques
sur GitHub Pages ; la PWA (HTML/JS pur, sans build) les lit. La base SQLite vit sur une branche orpheline `data`.

```
 GitHub Actions (cron 07h30 / 23h45)                         Téléphone (PWA installable, hors-ligne)
┌────────────────────────────────────────────┐   JSON    ┌───────────────────────────────────┐
│ collect/pmu.py  → SQLite (courses, partants,│ ───────▶  │ index.json · races/*.json · stats  │
│   historiques détaillés, cotes, météo)      │  Pages    │ onglets Plat/Attelé/Monté/Obstacle │
│ features.py + lines.py  (as-of, sans fuite) │           │ + Bilan (calibration, causes d'erreur)
│ engine.py : heuristique experte ⊕ GBM       │           └───────────────────────────────────┘
│ feedback.py : arrivée → post-mortem → poids │
│ training.py : GBM hebdo, blend adaptatif    │
└────────────────────────────────────────────┘
```

## 1. Base de données (`backend/turf/schema.sql`)
| Table | Rôle |
|---|---|
| `races` | une course : discipline, distance, piste, terrain (`going_score` 0→1), corde, mode de départ, météo, arrivée |
| `runners` | un partant : musique, gains, handicap/poids, corde, **recul** (`extra_dist`), **déferrage**, cote, résultat, commentaire d'après-course |
| `hist_races` / `hist_results` | historique normalisé (alimenté par les « performances détaillées » PMU **et** par nos courses réglées) : place, poids, rk, **marge en longueurs**. C'est la matière première des *lignes* |
| `predictions` | proba victoire / top 3, indice de confiance, rôle, vecteur z (pour réapprendre exactement ce qui a été vu) |
| `post_mortem`, `race_metrics` | diagnostic par cheval (étiquettes d'erreur) et métriques par course |
| `model_state` | poids appris, température, part du GBM, par discipline |

## 2. Un moteur par discipline (`disciplines.py`, `features.py`)
Tous les features sont « plus grand = meilleur », standardisés **dans le lot** (z-score, écrêtés à ±2,5) ; manquant → 0 (moyenne du lot).
Tout est calculé *as-of* (`date < jour de course`) : l'entraînement n'a donc aucune fuite du futur.

* **Plat** : valeur handicap, poids porté, **remise de poids** (poids passé − poids du jour), aptitude distance/terrain/hippodrome, vitesse de pointe (meilleure rk sur la distance ±20 %), **biais de corde** appris sur notre base (hippodrome × distance, avec rétrécissement bayésien).
* **Attelé** : meilleure/médiane des **réductions kilométriques corrigées de la distance**, record sur le parcours, **recul** (25/50 m), **déferrage** (D4/DP/DA, et « déferré pour la 1ʳᵉ fois »), mode de départ (volté/autostart, aptitude propre au cheval), **taux de disqualification** (musique : D/A/T).
* **Monté** : forme et victoires *sous la selle* (lettre `m` de la musique), sûreté des allures, poids porté, expérience du monté, **tandem cheval/jockey** (poids fort), rk.
* **Obstacle** : forme à l'obstacle (h/s/c), taux de chute, handicap, poids, expérience.
* Communs : forme pondérée (décroissance 0,85), taux de victoire/place **rétrécis** vers un prior, gains/course, fraîcheur, âge idéal, réussite jockey/entraîneur (taux top 3 bayésien sur notre base), **lignes**, et la **cote du marché avec un poids volontairement faible**.

> Limite assumée : la **morphologie** n'existe dans aucune source ouverte ; elle n'est approchée que par des proxys (âge, sexe, fautes d'allure, expérience dans la spécialité).

Chaque discipline a son **module moteur** (`backend/turf/engines/{plat,attele,monte,obstacle}.py`, avec `_galop.py` et `_trot.py` pour le socle commun) ;
`features.py` n'orchestre que les features communs puis délègue à `ENGINES[discipline]`. Poids, onglet de l'app et statistiques du Bilan sont également séparés par discipline.

## 3. Algorithme des lignes (`lines.py`)
**a) Confrontations directes** — pour chaque paire du lot ayant déjà couru ensemble, avantage recalculé *pour aujourd'hui* :
* plat/obstacle (longueurs) : `edge = (mB − mA) + [(wA_p − wB_p) − (wA_t − wB_t)] / kg_par_longueur(distance)` (barème 3 lb/L à 1000 m → 1 lb/L à 3200 m).
* trot (secondes) : `edge = [rkB'·(D+eB) − rkA'·(D+eA)] / 1000`, avec `rk' = rk + 0,12·(D_jour − D_passée)/100` (**rendement de distance**) et `e` = recul.
  Exemple testé : A bat B de 1 s/km, mais A recule de 50 m aujourd'hui → B devient favori de 0,95 s.

**b) Note de réseau (lignes indirectes)** — ridge « niveau cheval + effet course » sur toutes les courses où un partant du jour a couru :
`y_ij − ȳ_j = r_i − moyenne_j(r) + ε`, `y` = −marge ajustée au poids (plat) ou −rk ajustée à la distance (trot), pondération par
récence (demi-vie 150 j) et taille du lot. Si A > C et C > B, alors r_A > r_B même sans A–B direct (testé).
Les deux sorties (`line_rating`, `h2h_net`) sont des features ; les confrontations lisibles sont affichées dans l'app.

**Fiche cheval** (clic dans l'app) : musique colorée, badge de déferrage (D4/DA/DP/ferré) et œillères, entraîneur (stats 12 mois / 75 jours sur notre base, chevaux engagés dans la réunion et aujourd'hui), lignes directes séparées (« Devant » / « Derrière » avec date, hippodrome, distance, décompte des partants battus) et lignes indirectes `A › B › cheval`.
Ces détails sont dans `races/<id>.json` (`lines_by_horse`, `trainer_ctx`…) ; `index.json` (vue liste) reste léger.

## 4. Moteur prédictif (`engine.py`, `training.py`)
1. **Heuristique experte** : `score = Σ wₖ·zₖ`, `p = softmax(score/T)`. Poids de départ par discipline, **réajustés par la boucle de rétroaction**.
2. **Gradient Boosting** (`HistGradientBoostingClassifier`, 1 modèle/discipline, cible = vainqueur, profondeur 3, régularisé) entraîné chaque dimanche sur les courses réglées, **dès 150 courses**.
3. **Mélange géométrique** `p ∝ p_gbm^α · p_heur^(1−α)`. α est fixé par validation temporelle (25 % les plus récentes) : 0 si le GBM ne bat pas l'heuristique, plafonné à 0,75.
4. **Sorties** : `p_win`, `p_top3` (Plackett-Luce, 6000 simulations de Gumbel), **indice de confiance** = `min(95, 100·p_top3·(0,55+0,45·complétude des données))`.
   Rôles : **BASE** (≤ 2, p ≥ 1,5/n), **OUTSIDER** (rang ≤ 6, valeur vs marché ≥ 1,1 ou cote ≥ 8), **TOCARD** (cote ≥ 20 mais p_top3 ≥ moyenne).

## 5. Auto-correction post-course (`feedback.py`)
Après chaque arrivée officielle : (1) métriques (rang du vainqueur, top 3 retrouvés, log-loss) ; (2) **diagnostic** des écarts
(favori battu, surprise) → étiquettes `MALCHANCE` (enfermé, gêné…), `FAUTE_ALLURE` (D/A, galop), `CHUTE`, `TERRAIN`, `TACTIQUE`, ou `…_NON_EXPLIQUEE`, à partir du code d'incident, du commentaire d'après-course et d'un test statistique (aptitude terrain négative sur piste lourde) ;
(3) **réapprentissage** : un pas de gradient du log-vraisemblance listwise (softmax) sur les poids, **en excluant du lot les chevaux « excusés »** (malchance/faute/chute : l'erreur n'est pas informative), avec multiplicateurs ciblés (`TERRAIN` ×3 sur aptitude terrain ; `FAUTE_ALLURE` ×2 sur régularité), rappel L2 vers les poids experts et bornes [0, 3×w₀] contre la dérive ;
(4) recalibrage de la **température T** (minimise la log-loss sur les 400 dernières courses) ; (5) la course réglée alimente l'historique.
La page *Bilan* affiche la **calibration** réelle de l'indice de confiance : c'est le juge de paix.

## 6. Collecte résiliente (`collect/pmu.py`)
API JSON « turfinfo » de PMU : programme, partants, cotes, météo de réunion, pénétromètre, performances détaillées (adversaires, poids, rk, écarts).
Retry exponentiel, une course en échec n'arrête pas la journée, parseurs purs tolérants (champs `get`, unités ms/dixièmes de kg normalisées).
**Flux automatiques** (`collect/sources.py`) : PMU (programme, partants, cotes, historiques, arrivées) puis **Open-Meteo** (`collect/weather.py` : pluie 3 j, vent, température, et *estimation du terrain* quand il n'est pas publié). Chaque source est isolée : une panne est journalisée sans bloquer les autres.
Pour ajouter une source (France Galop, Le Trot…) : écrire `(conn, date) -> dict` produisant les mêmes lignes `races/runners/hist_*` et l'ajouter à `SOURCES`.

## 7. Limites et honnêteté
* L'API PMU n'est pas officiellement documentée et ses conditions d'usage peuvent évoluer : **valider les parseurs sur le premier run réel** (`tests/fixtures/`).
* Le code a été validé sur un monde **synthétique** (capacités cachées connues) : cela prouve la plomberie et l'apprentissage, **pas** une performance réelle.
* Les courses hippiques sont un jeu à espérance négative après prélèvements : aucun modèle ne garantit un gain. Lancer `backfill` puis laisser tourner plusieurs semaines avant de juger le Bilan.
