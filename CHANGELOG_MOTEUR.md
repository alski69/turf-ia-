# Journal du moteur (changements mesurés hors échantillon)

Version de référence avant ces travaux : branche `ref-2026-12-17` (poids appris sur le gagnant seul, GBM inactif).

Méthode : validation chronologique par semaines (apprentissage = semaines passées uniquement, test = semaine suivante),
mêmes courses et mêmes informations pour tous les modèles ; intervalles de confiance bootstrap 95 % sur les écarts appariés.
Base : courses réglées du 21/10 au 17/12/2026 (plat 1 626, attelé 1 466, monté 194, obstacle 229).

## Chantier 1 — GBM
- `gbm_alpha` = 0 dans les 4 disciplines : garde-fou de `training.py` (gain > 0,01 de log-loss ET borne basse du bootstrap > 0).
- Le garde-fou compare le GBM à une heuristique dont les poids ont déjà été appris sur les courses de validation (biais défavorable au GBM).
- Test équitable (heuristique apprise uniquement sur le passé) : le GBM est MOINS BON que l'heuristique en attelé (−0,048 [−0,071 ; −0,024]) et en plat (−0,038 [−0,057 ; −0,020]) ; non concluant en monté/obstacle. La fusion heuristique+GBM (0,25) n'apporte rien (IC contenant 0).
- Décision : GBM laissé inactif (apport non démontré).

## Chantier 3 — apprendre aussi des 2e et 3e places
`PODIUM_W` passe de (1, 0, 0) à (1, 0,5, 0,25). Gain vs « gagnant seul » (log-loss du gagnant / du podium, positif = meilleur) :
- Attelé : +0,002 [−0,008 ; +0,012] / +0,024 [+0,017 ; +0,030]
- Plat : +0,014 [+0,007 ; +0,021] / +0,016 [+0,012 ; +0,020]
- Monté : +0,069 [+0,027 ; +0,115] / +0,064 [+0,034 ; +0,096]
- Obstacle : +0,085 [+0,044 ; +0,131] / +0,084 [+0,053 ; +0,117]
Limite : mesuré par ajustement hors ligne (Plackett-Luce pénalisé), proxy de l'apprentissage en ligne de `feedback.settle_race`.

## Chantier 4 — anomalies de données
- Chronos : 225 réductions kilométriques aberrantes sur 287 379 (valeurs-codes 568,8 [112 fois] et 148,8 [68 fois], et des valeurs < 50 s/km). Désormais traitées comme absentes à la lecture (`db.sane_rk`, bornes 50–130 s/km) et à la collecte ; la donnée brute reste en base. Impact : 6 partants sur 937 le 17/12 avaient un chrono aberrant dans leur historique.
- Courses réglées « sans gagnant unique » : 5 courses (Krieau, Vincennes 03/11, Pornichet, Chartres, Le Mans) ont DEUX vainqueurs ex æquo (arrivée 1-1-3) : ce n'est pas une erreur de données. Elles sont exclues des comparaisons de log-loss (un seul gagnant attendu) mais conservées en base.

## Chantier 7 — règle « absent depuis plus de 90 jours » (mesure, règle conservée telle que demandée)
Rejeu chronologique (poids appris sur le passé, podium 1/0,5/0,25), mêmes courses avec et sans la règle :
- Courses avec ≥ 1 cheval écarté : 56 % (plat, attelé), 63 % (obstacle), 38 % (monté).
- Le vainqueur est un cheval écarté dans 9,7 % des courses de plat (79/814), 5,5 % en attelé (38/689), 13 % en obstacle (14/108).
- N°1 gagnant : plat 22,2 % → 22,1 % ; attelé 27,9 % → 27,0 % ; obstacle 18,5 % → 17,6 % ; monté 17,9 % → 19,0 %.
- Podium dans notre top 3 : plat 45,9 → 45,1 ; attelé 44,0 → 43,6 ; obstacle 46,6 → 44,4 ; monté 45,6 → 46,0.
- Aucun gain démontré (les écarts sont dans le bruit), léger recul en plat/attelé/obstacle ; la log-loss n'est pas comparable (le vainqueur écarté n'a plus de probabilité).
- Chevaux > 90 j : ils placent moins que le hasard (attelé 15,7 % vs 24,4 % attendu ; plat 27,7 % vs 31,2 %) mais gagnent à peu près ce que le modèle leur donne (attelé 5,5 % vs 6,3 %).

## Règle des 90 jours — retirée (décision : plus d'exclusion automatique)
Les chevaux absents depuis plus de 90 jours restent dans le classement, sans malus ; un avertissement visible les signale (information seulement).
Étude des approches (validation chronologique par semaines, mêmes courses ; gain = log-loss du gagnant vs « sans règle », IC 95 %) :
- Exclusion (ancienne règle) : n°1 et top 3 sans gain ; 79 gagnants écartés en plat (sur 814 courses), 38 en attelé (689), 14 en obstacle (108), 1 en monté (84). Sa log-loss n'est pas comparable (le vainqueur écarté n'a plus de probabilité).
- Malus progressif (seuils 60/90/120/180 j, forme « pas » ou « log », coefficient appris sur le passé uniquement) : coefficient négatif et STABLE d'une semaine à l'autre en plat (−0,11 à −0,18) et attelé (−0,28 à −0,43) ; mais gains minuscules : plat +0,001 à +0,003 (meilleur : log/60 j, +0,0027 [+0,0001 ; +0,0052]), attelé +0,000 à +0,003 (IC contenant 0 pour le gagnant ; podium +0,003 [+0,001 ; +0,005] pour « pas 90 j »). Monté/obstacle : signe instable, échantillons trop petits.
- Contextuel (âge ≤ 3 ans, ≤ 5 courses, forme) : l'absence pénalise moins les 3 ans et les chevaux de ≤ 5 courses (coefficients stables), mais les métriques sont contradictoires (plat : log-loss +0,005 mais n°1 gagnant −1,2 pt, significatif).
- Verdict : aucune approche n'améliore de façon nette et reproductible toutes les métriques → AUCUN malus déployé. Piste à revalider sur les prochaines périodes : malus progressif en plat/attelé.
- Infos de préparation (qualifications, engagements, retour d'entraînement) : non disponibles dans nos données.


## Mode parallèle jockey / entraîneur (2026-12-19) — AUCUN changement de production
Ajout de `shadow.py`, `shadow_report.py`, des workflows `shadow-stats` et `shadow-report`, et d'un appel isolé dans `export.export_day`
(actif seulement si `TURF_SHADOW_DIR` est défini). Les probabilités, classements, poids et variables publiés ne changent pas
(test : JSON et `predictions` identiques à l'octet près). Détails, définitions et critère de validation : `SHADOW_MODE.md`.

## Noms d'hippodromes rapprochés — PLAT uniquement (2026-12-24), changement de production validé par l'utilisateur
Défaut : l'historique écrit certaines pistes autrement que le PMU (« TOULOUSE »/« LA CEPIERE », « CAGNES SUR MER »/« CAGNES/MER »,
« BORDEAUX-LE BOUSCAT »/« LE BOUSCAT »...). L'affinité hippodrome et, en plat, les lignes (limitées au même hippodrome) étaient donc vides ou partielles.
Correction : `hippo_alias.json` (81 noms, établis par les faits : même cheval, même jour, dans les deux sources ; ≥ 20 cas, ≥ 90 % concordants),
lue par `db.track_key(nom, discipline)`. Active seulement pour `HIPPO_ALIAS_DISCS = ("PLAT",)`.
Rejeu du 2026-10-21 au 2026-12-23, mêmes courses, mêmes poids (ceux du 23/12, non réappris), dernières cotes enregistrées ; écart après − avant, IC 95 % bootstrap :
- PLAT (1 050 courses, 832 modifiées) : log-loss gagnant −0,0115 [−0,0185 ; −0,0047] ; podium −0,0042 [−0,0073 ; −0,0010] ; n°1 gagnant 24,1 % → 25,6 % (+1,5 pt [+0,4 ; +2,9]) ; gagnant dans le top 3 +1,1 pt [−0,2 ; +2,3].
  France seule (364) : log-loss gagnant −0,0085 [−0,0152 ; −0,0018] ; n°1 +0,6 pt [−0,8 ; +2,2]. Gain retrouvé sur les deux moitiés de la période.
- ATTELE (549) : log-loss gagnant +0,0010 [−0,0009 ; +0,0028] ; podium +0,0014 [+0,0004 ; +0,0025] (légèrement moins bon) → non appliqué.
- MONTE (26) et OBSTACLE (48) : trop peu de courses → non appliqué.
Contrôle : aucune arrivée testée ne figurait dans l'historique 1 à 3 jours avant la course.
Limites : poids et cotes finales ≠ version affichée à l'époque ; la part de chaque variable (lignes, affinité) n'a pas été isolée.
Les blocs « opportunités », « méthode experte » et « déjà gagné ici » gardent leur propre rapprochement de noms (`hippo_key`), inchangé.
Retour en arrière : `HIPPO_ALIAS_DISCS = ()` dans `db.py`.
L'application « bis » lit les mêmes données publiées : elle reçoit la même correction (accord de l'utilisateur, 2026-12-24).

## Case « À surveiller » — ATTELÉ uniquement (2026-12-24), information à part : aucun pronostic, classement, poids ni étiquette modifié
Constat : en attelé, les chevaux cotés 8 à 25 et classés 7e ou plus loin sont sous-estimés (1 001 courses du 21/10 au 06/12, non utilisées pour trouver l'idée) :
placés 21,1 % contre 15,7 % prévus (écart +5,5 pt [+3,5 ; +7,5]). Rien de net en plat, monté, obstacle.
Élargir l'étiquette OUTSIDER a été écarté : ces chevaux sont placés moins souvent que nos OUTSIDER (29,3 %). Avec au moins 3 signaux du bloc « Outsiders » :
24,5 % placés (364 chevaux, environ 1 toutes les 3 courses), écart avec les OUTSIDER −4,8 pt [−9,7 ; +0,1]. Aucun gain démontré aux paris.
Calculs refaits avec les réglages du 24/12 et les dernières cotes. Code : `outsider.watch`, clé `watch` du JSON de course. Retour en arrière : `WATCH_DISC = None`.

## Lignes sur toutes les pistes PSF françaises — mesuré, NON déployé (2026-12-24)
479 courses de plat PSF en France (21/10 → 23/12), mêmes poids, mêmes cotes ; écart contre la production, IC 95 % bootstrap :
- lignes sur toutes les pistes PSF : log-loss gagnant −0,0084 [−0,0142 ; −0,0029], podium −0,0003 [−0,0031 ; +0,0025], n°1 gagnant 114 → 116 courses ;
- plus la corde opposée comptée moitié : +0,0014 [0,0000 ; +0,0028] (pas de gain) ; corde opposée ignorée : +0,0066 [+0,0027 ; +0,0108] (moins bon) ;
- plus un bonus de régularité sur plusieurs pistes PSF : coefficient appris sur la 1re moitié = 0 ; à 0,1 ou 0,2, podium légèrement moins bon sur la 2de moitié ;
- lignes sur tous les hippodromes de plat : −0,0052 [−0,0126 ; +0,0024] (pas de gain net).
Non déployé : cela changerait des pronostics, l'utilisateur a demandé de ne pas toucher au calcul.

## Cotes ZEturf des courses hors PMU (2026-12-24) — AFFICHAGE SEUL, aucun pronostic modifié
Source : pages « Évolution des cotes » de Canalturf (`collect/canalturf.py`), citée dans l'application. ZEturf ne donne ses cotes que par /api/, interdit aux robots.
Conditions de Canalturf : robots non interdits, mais droits réservés sur le contenu. Lecture légère : la page du jour + les courses hors PMU partant dans les 3 h
(toute la nuit à partir de 20 h), 2 s entre deux pages, 25 courses au plus, arrêt au premier refus du site.
Les cotes vont dans la table `ze_odds` (un relevé par passage, gardé pour la mesure), jamais dans `runners.odds` : le moteur ne les voit pas.
Contrôles : numéro et nom doivent concorder (80 % des partants au moins) ; marché fermé (tout à 300) = rien d'affiché.
Fiabilité (23/12, 19 gagnants) : 14 cotes identiques au rapport ZEturf à 0,1 près, 5 différentes (la dernière mise à jour précède parfois les dernières mises).
Première mesure, 35 courses des 23 et 24/12, cotes FINALES (donc optimiste) : n°1 gagnant 7 (nous), 11 (cotes), 10 (moitié-moitié) ; log-loss 2,281 / 1,855 / 1,989.
À refaire avec les cotes relevées AVANT le départ (table `ze_odds`) sur beaucoup plus de courses avant de proposer de les utiliser dans le calcul.
Retour en arrière : retirer les appels `foreign_odds()` de `cli.py`.

## 24/12/2026 — Méthode experte : les chevaux qui ont battu le favori disputent le tournoi (bloc séparé, pronostics inchangés)
- Avant : seuls les 3 favoris jouaient tous leurs duels ; un cheval ayant battu le favori ne rencontrait que ces 3 favoris. Le sens d'une ligne indirecte était
  déduit de la probabilité du duel (qui mêle notre modèle) : sur 80 chevaux ayant battu le favori indirectement (23-24/12), 74 étaient affichés « derrière » lui.
- Après : les 3 favoris ET tous les partants ayant battu le 1er favori (direct ou indirect, mêmes chevaux que la case « À retenir ») affrontent chacun tous les partants ;
  ils sont toujours affichés avec leur rang ; le sens affiché est celui des lignes ; les duels entre deux têtes tiennent compte du bonus des deux chevaux.
- Mesure (21/10 → 23/12, n°1 du tournoi gagnant, avant → après) : trot 1 495 courses, log-loss −0,001 (IC contenant 0) ; galop 1 231 courses, 22,3 % → 21,4 %
  (−0,8 pt [−1,6 ; −0,1]). Rang moyen des chevaux ayant battu le favori en trot : 5,8 → 6,1 (jouer tous les duels ne les fait pas monter en moyenne).
  Aucun gain de réussite démontré : c'est une correction d'affichage et de définition, pas une amélioration du pronostic.
- Vérifié : 136 courses des 23-24/12, 0 différence en dehors de la méthode experte.
- Piste mesurée, NON déployée : utiliser dans les duels nos probabilités publiées (avec les cotes) au lieu du modèle seul. Log-loss du tournoi −0,08 en trot
  (deux moitiés de période), −0,11 [−0,12 ; −0,09] en galop ; le tournoi reste alors moins bon que notre pronostic.

## 26/12/2026 — Plat en PSF : Chantilly et Deauville réunis (demande de l'utilisateur, les pronostics de ces courses peuvent changer)
- Concerne uniquement les courses de plat dont le terrain commence par « PSF » à Chantilly ou Deauville : lignes directes et indirectes et affinité hippodrome
  ne prennent que les courses connues en PSF sur ces deux pistes. Le gazon et les courses dont la surface n'est pas connue (historique ancien) sont écartés.
- Comparaison sur 266 courses passées (21/10 au 23/12, cotes finales, échantillon petit) avant → après : n°1 gagnant 67 → 67 ; gagnant dans le top 3 142 → 145 ; log-loss 2,1605 → 2,1552.
- Gazon, autres hippodromes, autres disciplines : inchangés. Retour en arrière : `PSF_GROUPS = ()` dans `db.py`.
- L'application « bis » garde l'ancien calcul (même hippodrome) pour ces courses : publié dans `data/bis/races/`, sans rien enregistrer. Sa Mémoire et son Bilan restent ceux de l'application principale.

## 27/12/2026 — Méthode experte, liste du bas : tournoi entre ceux qui font mieux que le favori (affichage, pronostics inchangés)
- La liste réunit ceux qui ont battu le 1er favori (direct ou indirect) et ceux jugés meilleurs que lui face aux adversaires communs ; ils sont classés par un tournoi ENTRE EUX.
- Podium, synthèse et classement complet de la méthode : inchangés. Favoris saisis à la main (courses étrangères) : ancien affichage.
- Réussite de cette nouvelle liste : pas encore mesurée.

## 27/12/2026 — Méthode experte : résultat croisé sur les trois favoris (demande de l'utilisateur ; pronostic principal inchangé)
- Disputent le tournoi contre tous les partants : les 3 favoris, ceux qui ont battu l'un d'eux (direct ou indirect) et ceux jugés meilleurs face aux adversaires communs. Le podium sort de ce groupe.
- Liste du bas : inchangée.
- Mesure (69 courses de trot, 24 au 27/12, cotes finales, calcul après coup) : gagnant dans les 3 = 43 (avant : 45 ; les 3 favoris : 48). Aucun gain démontré ; échantillon petit.
- Retour en arrière : annuler ce commit.

## 30/12/2026 — Lignes des courses à l'étranger (données, pas de réglage)
- Courses passées ZEturf (base horspmu) ajoutées le temps de publier pour les partants des réunions hors PMU, puis retirées.
- Noms abîmés par la source (« ï¿½ » à la place de Ø) : même clé que le nom correct.
