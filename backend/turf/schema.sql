-- Schéma SQLite (un seul fichier, 0 €, portable : GitHub Actions <-> branche "data")
CREATE TABLE IF NOT EXISTS races(
  race_id TEXT PRIMARY KEY,           -- YYYYMMDD_R{reunion}_C{course}
  date TEXT NOT NULL,                 -- ISO YYYY-MM-DD
  reunion INTEGER, course INTEGER,
  hippodrome TEXT, name TEXT,
  discipline TEXT NOT NULL,           -- PLAT | ATTELE | MONTE | OBSTACLE
  distance INTEGER, track_type TEXT,  -- HERBE | PSF | SABLE | CENDREE
  going TEXT, going_score REAL,       -- 0 (très léger/bon) .. 1 (lourd/collant)
  corde TEXT, start_mode TEXT,        -- GAUCHE/DROITE ; VOLTE/AUTOSTART/NA
  prize INTEGER, nb_runners INTEGER, start_ts INTEGER,
  weather_json TEXT, conditions TEXT,
  status TEXT DEFAULT 'SCHEDULED',    -- SCHEDULED | SETTLED
  arrival_json TEXT,
  source TEXT);                       -- NULL/PMU | ZETURF (réunions absentes du PMU, programme seul)
CREATE INDEX IF NOT EXISTS ix_races_date ON races(date, discipline);

CREATE TABLE IF NOT EXISTS runners(
  race_id TEXT NOT NULL, num INTEGER NOT NULL,
  horse_key TEXT NOT NULL, name TEXT,
  age INTEGER, sex TEXT, jockey TEXT, trainer TEXT, music TEXT,
  nb_races INTEGER, nb_wins INTEGER, nb_places INTEGER, earnings REAL,
  handicap_value REAL, weight REAL,   -- kg porté aujourd'hui (plat/obstacle/monté)
  draw INTEGER,                       -- numéro de corde (plat)
  extra_dist INTEGER DEFAULT 0,       -- recul en mètres (trot)
  shoes TEXT,                         -- FERRE | DA | DP | D4 | P4 | PA | PP | DA_PP | DP_PA (voir turf/shoes.py)
  shoes_raw TEXT,                     -- valeur brute de la source (vide = lue avant la prise en compte du plaqué)
  blinkers INTEGER DEFAULT 0, unraced INTEGER DEFAULT 0,
  odds REAL, odds_ref REAL,
  status TEXT DEFAULT 'PARTANT',      -- PARTANT | NON_PARTANT
  finish_pos INTEGER, finish_code TEXT,  -- code: OK | DQ | ARRET | TOMBE | NP
  rk_ms INTEGER, comment TEXT,
  PRIMARY KEY(race_id, num));
CREATE INDEX IF NOT EXISTS ix_runners_horse ON runners(horse_key);

-- Historique normalisé (alimenté par "performances détaillées" ET par nos propres courses réglées)
CREATE TABLE IF NOT EXISTS hist_races(
  hist_id TEXT PRIMARY KEY, date TEXT, hippodrome TEXT, name TEXT,
  discipline TEXT, distance INTEGER, going TEXT, track_type TEXT,
  field_size INTEGER, prize INTEGER);
CREATE INDEX IF NOT EXISTS ix_hr_date ON hist_races(date);
CREATE TABLE IF NOT EXISTS hist_results(
  hist_id TEXT NOT NULL, horse_key TEXT NOT NULL,
  place INTEGER,                      -- NULL si non classé / incident
  code TEXT DEFAULT 'OK',             -- OK | DQ | ARRET | TOMBE
  weight REAL, rk REAL,               -- rk en secondes/km (trot & plat)
  margin REAL,                        -- longueurs derrière le vainqueur (plat/obstacle)
  name TEXT,                          -- nom d'affichage (lignes indirectes : adversaires qui ne courent pas aujourd'hui)
  PRIMARY KEY(hist_id, horse_key));
CREATE INDEX IF NOT EXISTS ix_hres_horse ON hist_results(horse_key);

CREATE TABLE IF NOT EXISTS predictions(
  race_id TEXT NOT NULL, num INTEGER NOT NULL, model_version TEXT,
  p_win REAL, p_top3 REAL, confidence REAL, rank INTEGER, role TEXT,
  heur_score REAL, gbm_p REAL, z_json TEXT, reasons_json TEXT, created_at TEXT,
  PRIMARY KEY(race_id, num));

-- dernière version publiée de chaque course ; frozen=1 : figée (5 min avant le départ), plus jamais recalculée
CREATE TABLE IF NOT EXISTS published(
  race_id TEXT PRIMARY KEY, payload BLOB NOT NULL, frozen INTEGER NOT NULL DEFAULT 0, saved_at TEXT);

CREATE TABLE IF NOT EXISTS post_mortem(
  race_id TEXT NOT NULL, num INTEGER NOT NULL,
  pred_rank INTEGER, actual_pos INTEGER, tags TEXT, note TEXT,
  PRIMARY KEY(race_id, num));
-- instantané des cotes proche de T-30 : réservé à la MESURE (backtest), jamais affiché ni utilisé pour figer un pronostic
CREATE TABLE IF NOT EXISTS odds_snapshot(
  race_id TEXT, num INTEGER, odds REAL, minutes_before REAL, taken_at TEXT,
  PRIMARY KEY(race_id, num));
CREATE TABLE IF NOT EXISTS race_metrics(
  race_id TEXT PRIMARY KEY, date TEXT, discipline TEXT,
  winner_rank INTEGER, winner_p REAL, top3_hits INTEGER, logloss REAL, role_hit TEXT);

CREATE TABLE IF NOT EXISTS model_state(
  discipline TEXT NOT NULL, key TEXT NOT NULL, value TEXT,
  PRIMARY KEY(discipline, key));
