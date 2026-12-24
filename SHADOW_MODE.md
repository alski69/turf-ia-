# Mode parallèle (« shadow ») — statistiques historiques jockey / entraîneur

**Statut : actif en observation. Aucun effet sur les pronostics, probabilités, classements, poids ou variables de production.**
Activation réelle : uniquement après validation hors échantillon présentée à l'utilisateur et accord explicite.

## Ce qui est calculé
Pour chaque course de **plat** et d'**attelé** publiée avant son départ (jamais monté ni obstacle) :

| Élément | Définition |
|---|---|
| Fenêtre | 3 ans glissants (1095 jours) de courses du jockey/driver et de l'entraîneur, **dans la même discipline**, strictement antérieures à la course |
| Clé de personne | NOM DE FAMILLE + initiale du prénom, sans accents (« A. BARRIER » = « ANTONY BARRIER ») |
| `n_all` | toutes les courses courues (partants) dans la fenêtre — **donnée brute, incidents compris** |
| `n_inc` | parmi elles : disqualifié / arrêté / tombé (code ≠ OK, sans place) — conservés dans la base `rides` |
| `n` | `n_all − n_inc` : **dénominateur** des taux. Les incidents sont exclus du calcul (en plat comme en attelé : écart nul en plat, 0,3 % d'incidents ; l'exclusion est nominalement la meilleure partout dans les tests) |
| Non-partants | jamais comptés. Courses à moins de 3 partants ignorées |
| Taux brut | victoires / `n` ; podiums (place ≤ 3) / `n` |
| Taux lissé | (cumul + 30 × taux attendu au hasard de ces courses) / (`n` + 30) : avec peu de courses on reste proche du hasard |
| Variable | **excès de podium lissé** = (podiums − Σ min(1, 3/partants)) / (`n` + 30), puis z-score dans la course (borné à ±3, inconnu = 0) |

Pronostic « ombre » : `heur' = heur + T × (a_jockey × z_jockey + a_entraineur × z_entraineur)`, puis exactement le calcul de production
(softmax à température T, mélange GBM s'il est actif, mélange géométrique avec le marché au même alpha et aux mêmes cotes).
Les deux coefficients sont **figés** (`backend/turf/shadow_coefs.json`, ajustés une fois sur les courses jusqu'au 2026-12-17) ; ils ne sont jamais réappris pendant la validation.
Ni jockey-entraîneur, ni jockey-cheval, ni entraîneur-cheval : non intégrés.

## Isolation
- Code : `backend/turf/shadow.py` (calcul, instantané), `shadow_report.py` (validation). La publication appelle `shadow.record` dans un `try/except`, uniquement si `TURF_SHADOW_DIR` est défini.
- Test automatique : les JSON publiés et la table `predictions` sont **identiques à l'octet près** avec et sans mode parallèle, et une panne de l'ombre ne bloque pas la publication.
- Données : `shadow.sqlite` (branche `shadow-data`), instantané `people_stats.sqlite` (branche `shadow-stats`), base `rides` (branche `rides-data`), rapports (branche `shadow-report`). La base de production (branche `data`) n'est jamais écrite par ces étapes.
- Workflows : `shadow-stats` (nuit : complète `rides`, fige l'instantané « jusqu'à la veille »), `turf` (restaure et sauvegarde l'ombre avec `continue-on-error`), `shadow-report` (nuit : rapports).

## Ce qui est enregistré pour chaque course (`shadow_races`, `shadow_runners`)
Probabilités actuelles (`p_win_cur`, `p_pub_cur`, rang) et « ombre » (`p_win_new`, `p_pub_new`, rang) ; scores heuristiques ; pour le jockey et l'entraîneur :
`n_all`, `n_inc`, `n`, victoires, podiums, taux bruts et lissés, excès, z, drapeau d'homonymie ; date et heure de calcul (`calc_ts`),
date de l'instantané (`stats_as_of`) et son retard, version du moteur (`engine_version`), version de l'ombre, version du code, coefficients, T, alpha marché.
La ligne d'une course est **remplacée** à chaque publication avant le départ : on garde, comme en production, la dernière version affichée avant le départ.

## Garde-fous
- **Fuite temporelle** : l'instantané ne contient que des jours ≤ `stats_as_of` ; si `stats_as_of` n'est pas strictement antérieur au jour de la course, rien n'est enregistré ; après le départ, rien n'est enregistré ; le rapport recalcule indépendamment un échantillon de cumuls depuis `rides` (courses strictement antérieures) et signale tout écart.
- **Homonymes** : drapeau `ambiguous` quand deux prénoms complets différents partagent nom + initiale ; part des partants concernés et gain par sous-ensemble dans le rapport. Les noms abrégés ne permettent pas de distinguer deux homonymes : risque résiduel assumé et mesuré.
- **Statistiques insuffisamment documentées** : part des partants sans historique ou sous 10 courses ; gain par sous-ensemble.

## Validation (critère fixé avant les mesures)
Au moins **300 courses évaluables par discipline** (réglées, gagnant unique, ≥ 5 partants, calculées avant le départ, postérieures à l'ajustement des coefficients), mêmes courses et mêmes partants pour les deux versions.
Mesures : log-loss du gagnant, log-loss du podium, Top 1, gagnant dans le Top 3, podium retrouvé dans le Top 3, Brier, calibration (ECE), IC 95 % par bootstrap apparié sur les courses.
**Confirmé** seulement si, sur les probabilités publiées : gain du log-loss gagnant à borne basse d'IC > 0 **et** aucune dégradation significative du log-loss podium ni de l'ECE.
Rapports distincts plat / attelé ; aucune extrapolation à l'obstacle ni au monté.

## Attentes mesurées avant lancement (hors échantillon, sans valeur de validation)
Plat : +0,006 [−0,003 ; +0,015] ; attelé : +0,0105 [+0,004 ; +0,017] avec podium −0,0047 [−0,0092 ; −0,0004] (probabilités publiées, courses cotées).
Ces gains sont **bien plus faibles** que ceux d'un test sans cotes (+0,02 à +0,04), parce que le marché contient déjà une partie de l'information jockey/entraîneur.

## Changement de production pendant la mesure (2026-12-24)
Le calcul publié du PLAT change ce jour-là (noms d'hippodromes rapprochés, voir `CHANGELOG_MOTEUR.md`). La comparaison ombre / production reste appariée
(les deux versions partent du même `heur`), mais les coefficients figés du PLAT ont été ajustés sur l'ancien calcul : à signaler dans le rapport, et à vérifier avant/après le 24/12. L'ATTELE n'est pas concerné.
