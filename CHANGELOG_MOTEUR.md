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
