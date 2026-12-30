"""Un moteur d'analyse par discipline : features propres + poids experts de départ.
Tous les features sont orientés « plus grand = meilleur » puis standardisés (z-score) DANS le lot."""

COMMON = {
    "form": 0.45, "win_rate": 0.25, "place_rate": 0.20, "earn_start": 0.25, "rest": 0.10,
    "age_fit": 0.10, "dist_apt": 0.30, "track_apt": 0.15, "going_apt": 0.15,
    "jockey_rate": 0.20, "trainer_rate": 0.20, "tandem_rate": 0.15,
    "jockey90": 0.10, "duo_rate": 0.10,   # forme du jockey sur 90 j ; duo jockey x entraîneur (poids de départ faibles, ajustés par l'apprentissage)
    "line_rating": 0.45, "h2h_net": 0.20,
    "market": 0.20,   # volontairement faible : on privilégie le sportif/physique sur la cote
}

SPECS = {
    "PLAT": {
        "label": "Plat",
        "weights": {**COMMON, "going_apt": 0.30, "hv": 0.50, "weight_neg": 0.25, "wdelta": 0.20,
                    "speed_peak": 0.30, "draw_adv": 0.25, "hv_diff": 0.0, "hv_delta": 0.0},   # hv_* : calculées et stockées mais à poids 0 (mesure hors échantillon : -0,003 de log-loss, voir backtest),
        "going_features": ["going_apt"],
        "peak_age": 4,
    },
    "ATTELE": {
        "label": "Trot attelé",
        # chances de placé : prudence sur les 2e et 3e positions (appris sur les 600 courses du 29/11 au 29/12/2026)
        "place_exp": (0.83, 0.86),
        "weights": {**COMMON, "going_apt": 0.0, "rk_best": 0.70, "rk_recent": 0.50, "rk_dist": 0.30,
                    "recul": 0.35, "shoe_new": 0.15, "shoe_d4": 0.05, "dq_rate": 0.45,
                    "start_apt": 0.15},
        "going_features": [],
        "peak_age": 6,
    },
    "MONTE": {
        "label": "Trot monté",
        "place_exp": (0.62, 0.57),                 # idem, 229 courses du 21/10 au 29/12/2026
        "weights": {**COMMON, "going_apt": 0.10, "monte_form": 0.50, "monte_wr": 0.20, "weight_neg": 0.20,
                    "rk_best": 0.50, "rk_recent": 0.30, "gait_fault": 0.50, "monte_exp": 0.15,
                    "recul": 0.30, "tandem_rate": 0.35, "rk_dist": 0.20,
                    "shoe_new": 0.15, "shoe_d4": 0.05},
        "going_features": ["going_apt"],
        "peak_age": 7,
    },
    "OBSTACLE": {
        "label": "Obstacle",
        "weights": {**COMMON, "going_apt": 0.30, "obst_form": 0.50, "fall_rate": 0.40, "hv": 0.35,
                    "weight_neg": 0.20, "jump_exp": 0.15, "wdelta": 0.10, "speed_peak": 0.10, "draw_adv": 0.0},
        "going_features": ["going_apt"],
        "peak_age": 6,
    },
}

# lettres de musique propres à chaque discipline
MUSIC_DISCS = {"PLAT": {"p"}, "ATTELE": {"a"}, "MONTE": {"m"}, "OBSTACLE": {"h", "s", "c"}}
# libellés lisibles pour l'explication
LABELS = {
    "form": "forme récente", "win_rate": "taux de victoire", "place_rate": "régularité à l'arrivée",
    "earn_start": "gains/course", "rest": "fraîcheur", "age_fit": "âge idéal", "dist_apt": "aptitude distance",
    "track_apt": "affinité hippodrome", "going_apt": "aptitude terrain", "jockey_rate": "réussite jockey/driver",
    "trainer_rate": "réussite entraîneur", "jockey90": "jockey en forme (90 j)", "hv_diff": "valeur supérieure au poids imposé", "hv_delta": "valeur en hausse", "duo_rate": "duo jockey/entraîneur réussi", "tandem_rate": "complicité cheval/jockey",
    "line_rating": "lignes (battus/battants)", "h2h_net": "confrontations directes", "market": "marché",
    "hv": "valeur handicap", "weight_neg": "poids porté léger", "wdelta": "remise de poids",
    "speed_peak": "vitesse de pointe", "draw_adv": "avantage de corde", "rk_best": "meilleure réduction km",
    "rk_recent": "réduction km récente", "rk_dist": "record sur la distance", "recul": "pas de recul/ faible recul",
    "shoe_new": "déferrage inédit", "shoe_d4": "déferré 4 pieds", "dq_rate": "régularité d'allure (peu de DQ)",
    "start_apt": "aptitude mode de départ", "monte_form": "forme sous la selle", "monte_wr": "victoires sous la selle",
    "gait_fault": "sûreté des allures", "monte_exp": "expérience du monté", "obst_form": "forme à l'obstacle",
    "fall_rate": "sûreté (chutes)", "jump_exp": "expérience obstacle",
}
# libellés des POINTS FAIBLES quand ils diffèrent du point fort (évite « − déferré 4 pieds » pour un cheval qui n'est PAS déferré des 4)
NEG_LABELS = {"shoe_d4": "pas déferré des 4 pieds", "shoe_new": "pas de nouveau déferrage", "recul": "recul important",
              "dq_rate": "allures irrégulières (DQ)", "gait_fault": "allures peu sûres", "fall_rate": "risque de chute",
              "weight_neg": "poids élevé", "draw_adv": "corde défavorable"}
