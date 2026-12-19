"""MODE PARALLÈLE (« shadow ») : statistiques historiques jockey/driver et entraîneur sur 3 ans, calculées et enregistrées À PART.

Rien de ce module ne modifie un pronostic, une probabilité, un classement, un poids ou une variable de production :
  - il LIT le résultat de `engine.analyse_race` (sans le modifier) et écrit dans sa propre base `shadow.sqlite` ;
  - il est appelé dans un try/except : une erreur ici ne peut jamais faire échouer ni changer une publication ;
  - il n'est actif que si la variable d'environnement TURF_SHADOW_DIR est définie (workflow « turf » seulement).

Pronostic « ombre » = pronostic actuel + deux termes :   heur' = heur + T·(a_j·z_jockey + a_t·z_entraîneur)
  où z_* = écart-type centré dans la course de l'EXCÈS DE PODIUM lissé de la personne (voir `person_features`), puis, comme en production :
  softmax(heur'/T) -> (mélange GBM si actif) -> mélange géométrique avec le marché (même alpha, mêmes cotes).
  a_j, a_t : deux coefficients FIGÉS (shadow_coefs.json), ajustés une fois sur les courses réglées jusqu'à `fit_through` ; jamais réappris ici.

Dénominateurs (documentés dans SHADOW_MODE.md) :
  n_all  = toutes les courses courues (partants) du jockey/entraîneur dans la fenêtre, disqualifications/arrêts/chutes compris (donnée brute)
  n_inc  = parmi elles, disqualifié / arrêté / tombé (code ≠ OK sans place)
  n      = n_all - n_inc  : dénominateur des taux de victoire et de podium (les incidents sont EXCLUS du calcul, mais conservés dans la base rides)
  Non-partants : jamais comptés. Courses à moins de 3 partants : ignorées.
"""
from __future__ import annotations
import datetime as dt, hashlib, json, logging, math, os, pathlib, re, sqlite3, unicodedata
import numpy as np

log = logging.getLogger("turf.shadow")
SHADOW_VERSION = "shadow-v1"
COEFS_PATH = pathlib.Path(__file__).with_name("shadow_coefs.json")
K_SMOOTH = 30.0            # force du lissage : (n courses) / (n + 30) ; 10 courses -> 25 % du signal brut, 100 courses -> 77 %
WINDOW_DAYS = 1095         # 3 ans glissants
MIN_DOC = 10               # en dessous : « insuffisamment documenté »
DISCS = ("PLAT", "ATTELE")


def nkey(name):
    """Clé d'une personne : NOM DE FAMILLE|initiale (« A. BARRIER » = « ANTONY BARRIER »). Sans accents."""
    s = unicodedata.normalize("NFKD", str(name or "")).encode("ascii", "ignore").decode().upper()
    p = re.sub(r"[^A-Z ]", " ", s).split()
    if not p:
        return None
    return (p[-1] if len(p) > 1 else p[0]) + "|" + (p[0][:1] if len(p) > 1 else "")


def given_name(name):
    """Prénom complet s'il est donné (plus d'une lettre), sinon None : sert à repérer les homonymes (même nom + même initiale)."""
    s = unicodedata.normalize("NFKD", str(name or "")).encode("ascii", "ignore").decode().upper()
    p = re.sub(r"[^A-Z ]", " ", s).split()
    return p[0] if len(p) > 1 and len(p[0]) > 1 else None


# ---------------------------------------------------------------------------------------------- instantané (statistiques « au jour J »)
SNAP_DDL = """
CREATE TABLE IF NOT EXISTS people(kind TEXT, disc TEXT, key TEXT, n_all INTEGER, n_inc INTEGER, n INTEGER, wins INTEGER, podiums INTEGER,
  e1 REAL, e3 REAL, ambiguous INTEGER, given TEXT, PRIMARY KEY(kind, disc, key));
CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT);
"""


def build_snapshot(rides_conn, as_of, out_path, window=WINDOW_DAYS):
    """Cumuls par personne et par discipline sur les courses datées de (as_of - window, as_of] — jamais après `as_of`."""
    as_of_d = dt.date.fromisoformat(as_of)
    start = (as_of_d - dt.timedelta(days=window - 1)).isoformat()
    acc, names = {}, {}
    q = """SELECT discipline, jockey, trainer, place, code, n_partants FROM rides
           WHERE status='PARTANT' AND n_partants>=3 AND date>=? AND date<=? AND discipline IN ('PLAT','ATTELE','MONTE','OBSTACLE')"""
    nrows = 0
    for disc, j, t, place, code, n in rides_conn.execute(q, (start, as_of)):
        nrows += 1
        inc = place is None and (code or "OK") != "OK"
        for kind, raw in (("J", j), ("T", t)):
            k = nkey(raw)
            if not k:
                continue
            a = acc.setdefault((kind, disc, k), [0, 0, 0, 0, 0, 0.0, 0.0])
            a[0] += 1
            if inc:
                a[1] += 1
                continue
            a[2] += 1
            a[3] += 1 if place == 1 else 0
            a[4] += 1 if (place and place <= 3) else 0
            a[5] += 1.0 / n
            a[6] += min(1.0, 3.0 / n)
            g = given_name(raw)
            if g:
                names.setdefault((kind, disc, k), set()).add(g)
    out = pathlib.Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    if out.exists():
        out.unlink()
    c = sqlite3.connect(out)
    c.executescript(SNAP_DDL)
    for (kind, disc, k), a in acc.items():
        g = sorted(names.get((kind, disc, k), ()))
        c.execute("INSERT INTO people VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                  (kind, disc, k, a[0], a[1], a[2], a[3], a[4], a[5], a[6], 1 if len(g) >= 2 else 0, ",".join(g)))
    meta = {"as_of": as_of, "window_start": start, "window_days": window, "rides_rows": nrows, "people": len(acc),
            "built_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"), "k_smooth": K_SMOOTH, "version": SHADOW_VERSION}
    c.executemany("INSERT INTO meta VALUES(?,?)", [(k, json.dumps(v)) for k, v in meta.items()])
    c.commit(); c.close()
    return meta


class PeopleStats:
    """Lecture seule de l'instantané : cumuls d'une personne connus jusqu'à `as_of` inclus."""

    def __init__(self, path):
        c = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        self.meta = {k: json.loads(v) for k, v in c.execute("SELECT k, v FROM meta")}
        self.as_of = self.meta["as_of"]
        self.d = {(r[0], r[1], r[2]): r[3:] for r in c.execute("SELECT kind, disc, key, n_all, n_inc, n, wins, podiums, e1, e3, ambiguous FROM people")}
        c.close()

    def get(self, kind, disc, key):
        return self.d.get((kind, disc, key)) if key else None


def person_features(rec, k=K_SMOOTH):
    """Taux et statistique lissée d'une personne. rec = (n_all, n_inc, n, wins, podiums, e1, e3, ambiguous) ou None.
    - taux de victoire / de podium bruts : wins/n, podiums/n ;
    - lissés : (cumul + k × taux attendu au hasard de ces mêmes courses) / (n + k) — peu de courses => on reste proche du hasard ;
    - excès de podium lissé = (podiums − attendu) / (n + k) : la variable testée hors échantillon (attendu au hasard = min(1, 3/partants))."""
    if not rec:
        return {"n_all": 0, "n_inc": 0, "n": 0, "wins": 0, "podiums": 0, "rate_win": None, "rate_podium": None,
                "smooth_win": None, "smooth_podium": None, "excess": None, "excess_win": None, "ambiguous": 0}
    n_all, n_inc, n, wins, pod, e1, e3, amb = rec
    if n <= 0:
        return {"n_all": n_all, "n_inc": n_inc, "n": 0, "wins": 0, "podiums": 0, "rate_win": None, "rate_podium": None,
                "smooth_win": None, "smooth_podium": None, "excess": None, "excess_win": None, "ambiguous": amb}
    return {"n_all": n_all, "n_inc": n_inc, "n": n, "wins": wins, "podiums": pod, "rate_win": wins / n, "rate_podium": pod / n,
            "smooth_win": (wins + k * e1 / n) / (n + k), "smooth_podium": (pod + k * e3 / n) / (n + k),
            "excess": (pod - e3) / (n + k), "excess_win": (wins - e1) / (n + k), "ambiguous": amb}


def zscore(values):
    """Même standardisation que le test hors échantillon : centré-réduit dans la course, borné à ±3, manquant -> 0."""
    v = np.array([np.nan if x is None else x for x in values], float)
    m = ~np.isnan(v)
    if m.sum() < 2 or v[m].std() < 1e-9:
        return np.zeros(len(v))
    z = np.zeros(len(v))
    z[m] = np.clip((v[m] - v[m].mean()) / v[m].std(), -3, 3)
    return z


def load_coefs(path=None):
    return json.loads(pathlib.Path(path or COEFS_PATH).read_text())


# ---------------------------------------------------------------------------------------------- base « ombre »
DDL = """
CREATE TABLE IF NOT EXISTS shadow_races(
  race_id TEXT PRIMARY KEY, date TEXT, discipline TEXT, hippodrome TEXT, reunion INTEGER, course INTEGER, source TEXT, start_ts INTEGER,
  n_runners INTEGER, all_priced INTEGER, calc_ts TEXT, stats_as_of TEXT, stats_lag_days INTEGER, engine_version TEXT, shadow_version TEXT,
  code_version TEXT, coef_json TEXT, temperature REAL, market_alpha REAL, gbm_alpha REAL);
CREATE TABLE IF NOT EXISTS shadow_runners(
  race_id TEXT NOT NULL, num INTEGER NOT NULL, name TEXT, horse_key TEXT, jockey TEXT, trainer TEXT, j_key TEXT, t_key TEXT, odds REAL,
  heur_cur REAL, heur_new REAL, p_win_cur REAL, p_pub_cur REAL, rank_cur INTEGER, p_win_new REAL, p_pub_new REAL, rank_new INTEGER,
  j_n_all INTEGER, j_n_inc INTEGER, j_n INTEGER, j_wins INTEGER, j_podiums INTEGER, j_rate_win REAL, j_rate_podium REAL,
  j_smooth_win REAL, j_smooth_podium REAL, j_excess REAL, j_z REAL, j_ambiguous INTEGER,
  t_n_all INTEGER, t_n_inc INTEGER, t_n INTEGER, t_wins INTEGER, t_podiums INTEGER, t_rate_win REAL, t_rate_podium REAL,
  t_smooth_win REAL, t_smooth_podium REAL, t_excess REAL, t_z REAL, t_ambiguous INTEGER,
  PRIMARY KEY(race_id, num));
"""


def connect(path):
    path = pathlib.Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(path)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA journal_mode=WAL")
    c.executescript(DDL)
    return c


def _softmax(s, T):
    a = np.array(s, float) / T
    a -= a.max()
    e = np.exp(a)
    return e / e.sum()


def _code_version():
    return (os.environ.get("GITHUB_SHA") or "local")[:10]


def compute(res, people, runners_info, coefs, race, tag_now=None):
    """Calcule la version « ombre » d'une analyse déjà faite. `res` n'est pas modifié. Retourne (ligne course, lignes partants) ou None.
    runners_info : {num: {jockey, trainer, horse_key}}."""
    disc = race["discipline"]
    c = coefs[disc]
    T = float(res["model"]["temperature"])
    m_alpha = float(res["model"]["market_alpha"])
    g_alpha = float(res["model"].get("gbm_alpha") or 0.0)
    rs = res["runners"]                                   # trié par rang ; on recalcule dans l'ordre de ce tableau
    nums = [d["num"] for d in rs]
    feats = {}
    for d in rs:
        info = runners_info.get(d["num"], {})
        jk, tk = nkey(info.get("jockey")), nkey(info.get("trainer"))
        feats[d["num"]] = (jk, tk, person_features(people.get("J", disc, jk)), person_features(people.get("T", disc, tk)))
    zj = zscore([feats[n][2]["excess"] for n in nums])
    zt = zscore([feats[n][3]["excess"] for n in nums])
    heur_cur = np.array([d["heur"] for d in rs])
    heur_new = heur_cur + T * (c["a_jockey"] * zj + c["a_trainer"] * zt)
    p_h = _softmax(heur_new, T)
    p_model = p_h
    if g_alpha > 0 and all(d.get("gbm_p") is not None for d in rs):                 # même mélange que le moteur (inactif aujourd'hui : alpha = 0)
        pg = np.array([d["gbm_p"] for d in rs])
        lp = g_alpha * np.log(pg + 1e-9) + (1 - g_alpha) * np.log(p_h + 1e-9)
        p_model = np.exp(lp - lp.max()); p_model /= p_model.sum()
    priced = all(d.get("odds") for d in rs)
    p_pub = p_model
    if priced and m_alpha < 1.0:
        inv = np.array([1 / d["odds"] for d in rs]); pm = inv / inv.sum()
        lp = m_alpha * np.log(p_model + 1e-9) + (1 - m_alpha) * np.log(pm + 1e-9)
        p_pub = np.exp(lp - lp.max()); p_pub /= p_pub.sum()
    order = np.argsort(-p_pub)
    rank_new = {nums[i]: r + 1 for r, i in enumerate(order)}
    rows = []
    for i, d in enumerate(rs):
        n = d["num"]; info = runners_info.get(n, {}); jk, tk, jf, tf = feats[n]
        row = {"num": n, "name": d.get("name"), "horse_key": info.get("horse_key"), "jockey": info.get("jockey"), "trainer": info.get("trainer"),
               "j_key": jk, "t_key": tk, "odds": d.get("odds"), "heur_cur": float(heur_cur[i]), "heur_new": float(heur_new[i]),
               "p_win_cur": float(d["p_win"]), "p_pub_cur": float(d["p_pub"]), "rank_cur": int(d["rank"]),
               "p_win_new": float(p_model[i]), "p_pub_new": float(p_pub[i]), "rank_new": int(rank_new[n])}
        for pre, f, z in (("j", jf, zj[i]), ("t", tf, zt[i])):
            row.update({f"{pre}_n_all": f["n_all"], f"{pre}_n_inc": f["n_inc"], f"{pre}_n": f["n"], f"{pre}_wins": f["wins"], f"{pre}_podiums": f["podiums"],
                        f"{pre}_rate_win": f["rate_win"], f"{pre}_rate_podium": f["rate_podium"], f"{pre}_smooth_win": f["smooth_win"],
                        f"{pre}_smooth_podium": f["smooth_podium"], f"{pre}_excess": f["excess"], f"{pre}_z": float(z), f"{pre}_ambiguous": int(f["ambiguous"] or 0)})
        rows.append(row)
    head = {"temperature": T, "market_alpha": m_alpha, "gbm_alpha": g_alpha, "all_priced": int(priced), "n_runners": len(rs),
            "coef_json": json.dumps({"a_jockey": c["a_jockey"], "a_trainer": c["a_trainer"], "fit_through": c.get("fit_through")}),
            "engine_version": res["model"]["version"]}
    return head, rows


def record(conn, res, race_id, now_ms=None, shadow_dir=None):
    """Point d'entrée appelé par la publication. N'écrit QUE dans shadow.sqlite. Retourne le statut (texte) ; ne lève jamais."""
    try:
        d = shadow_dir or os.environ.get("TURF_SHADOW_DIR")
        if not d:
            return "inactif"
        d = pathlib.Path(d)
        snap = d / "people_stats.sqlite"
        if not snap.exists():
            return "pas d'instantané de statistiques"
        race = res["race"]
        if race.get("discipline") not in DISCS or race.get("source") == "ZETURF":
            return "hors périmètre"
        st = race.get("start_ts")
        now_ms = now_ms if now_ms is not None else int(dt.datetime.now(dt.timezone.utc).timestamp() * 1000)
        if st and now_ms >= st:
            return "course commencée : rien n'est enregistré"            # l'ombre suit la règle du pronostic gardé : avant le départ seulement
        people = PeopleStats(snap)
        if not (people.as_of < race["date"]):                               # garde anti-fuite : l'instantané ne doit contenir que des jours AVANT la course
            return f"instantané du {people.as_of} non antérieur à la course du {race['date']} : ignoré"
        info = {r["num"]: {"jockey": r["jockey"], "trainer": r["trainer"], "horse_key": r["horse_key"]}
                for r in conn.execute("SELECT num, jockey, trainer, horse_key FROM runners WHERE race_id=?", (race_id,))}
        head, rows = compute(res, people, info, load_coefs(), race)
        sc = connect(d / "shadow.sqlite")
        lag = (dt.date.fromisoformat(race["date"]) - dt.date.fromisoformat(people.as_of)).days - 1
        sc.execute("DELETE FROM shadow_runners WHERE race_id=?", (race_id,))
        sc.execute("DELETE FROM shadow_races WHERE race_id=?", (race_id,))
        sc.execute("""INSERT INTO shadow_races(race_id,date,discipline,hippodrome,reunion,course,source,start_ts,n_runners,all_priced,calc_ts,
                      stats_as_of,stats_lag_days,engine_version,shadow_version,code_version,coef_json,temperature,market_alpha,gbm_alpha)
                      VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                   (race_id, race["date"], race["discipline"], race.get("hippodrome"), race.get("reunion"), race.get("course"), race.get("source"),
                    st, head["n_runners"], head["all_priced"], dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"), people.as_of, lag,
                    head["engine_version"], SHADOW_VERSION, _code_version(), head["coef_json"], head["temperature"], head["market_alpha"], head["gbm_alpha"]))
        for r in rows:
            cols = ["race_id"] + list(r)
            sc.execute(f"INSERT INTO shadow_runners({','.join(cols)}) VALUES({','.join('?' * len(cols))})", [race_id] + list(r.values()))
        sc.commit(); sc.close()
        return "ok"
    except Exception as e:                                                    # l'ombre ne doit JAMAIS gêner la publication
        log.warning("shadow %s : %s", race_id, e)
        return f"erreur ignorée : {e}"
