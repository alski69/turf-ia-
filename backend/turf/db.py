import json, sqlite3, pathlib, re, unicodedata
from . import config
from .collect.surfaces import surface_code

SCHEMA = pathlib.Path(__file__).with_name("schema.sql")


def connect(path=None):
    path = pathlib.Path(path or config.DB_PATH)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.executescript(SCHEMA.read_text())
    _migrate(conn)
    return conn


def _migrate(conn):
    """Migrations idempotentes des bases créées avant l'évolution du schéma."""
    if "source" not in {r["name"] for r in conn.execute("PRAGMA table_info(races)")}:
        conn.execute("ALTER TABLE races ADD COLUMN source TEXT")
    if "country" not in {r["name"] for r in conn.execute("PRAGMA table_info(races)")}:
        conn.execute("ALTER TABLE races ADD COLUMN country TEXT")        # code pays PMU de l'hippodrome (FRA, ARG, USA...), NULL = inconnu
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(hist_results)")}
    if "name" not in cols:
        conn.execute("ALTER TABLE hist_results ADD COLUMN name TEXT")
    if "shoes_raw" not in {r["name"] for r in conn.execute("PRAGMA table_info(runners)")}:
        conn.execute("ALTER TABLE runners ADD COLUMN shoes_raw TEXT")   # ferrure brute (plaqué compris) ; vide = ancienne lecture
    if "p_pub" not in {r["name"] for r in conn.execute("PRAGMA table_info(predictions)")}:
        conn.execute("ALTER TABLE predictions ADD COLUMN p_pub REAL")     # probabilité publiée (mélange marché) ; p_win = modèle seul
    if "mixed" not in {r["name"] for r in conn.execute("PRAGMA table_info(hist_races)")}:
        conn.execute("ALTER TABLE hist_races ADD COLUMN mixed INTEGER")   # 1 = plusieurs courses rangées ensemble par erreur : jamais de lignes
    if "odds_at" not in {r["name"] for r in conn.execute("PRAGMA table_info(races)")}:
        conn.execute("ALTER TABLE races ADD COLUMN odds_at TEXT")         # heure (UTC) du dernier relevé des cotes de la course
    for t in ("races", "hist_races"):                                 # code de surface unique, rempli une fois pour l'existant
        if "surface" not in {r["name"] for r in conn.execute(f"PRAGMA table_info({t})")}:
            conn.execute(f"ALTER TABLE {t} ADD COLUMN surface TEXT")
            for g, tt, d in conn.execute(f"SELECT DISTINCT going, track_type, discipline FROM {t}").fetchall():
                conn.execute(f"UPDATE {t} SET surface=? WHERE going IS ? AND track_type IS ? AND discipline IS ?",
                             (surface_code(g, tt, d), g, tt, d))
            conn.commit()
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(predictions)")}
    for c, typ in (("p_place", "REAL"), ("places", "INTEGER")):
        if c not in cols:
            conn.execute(f"ALTER TABLE predictions ADD COLUMN {c} {typ}")
    # noms connus via nos propres partants (les autres seront renseignés à la prochaine collecte)
    conn.execute("""UPDATE hist_results SET name=(SELECT r.name FROM runners r WHERE r.horse_key=hist_results.horse_key LIMIT 1)
                    WHERE name IS NULL""")
    conn.commit()


def _same_race(common, n_new, n_old):
    """Deux listes de chevaux décrivent-elles la même course ? Au moins 3 chevaux communs (ou tous, si l'une en compte moins)
    et au moins 60 % de la plus petite. Un cheval ne court pas deux courses de même distance à un jour d'écart."""
    m = min(n_new, n_old)
    return m > 0 and common >= min(3, m) and common >= 0.6 * m


def find_equivalent_hist(conn, date, distance, keys, days=1):
    """hist_id de la MÊME course déjà connue (autre source, autre libellé d'hippodrome ou de prix, éventuellement datée de la veille) :
    même distance, à `days` jour près, et surtout les MÊMES chevaux. Jamais d'après le seul libellé : plusieurs courses différentes
    du même jour portent souvent le même nom générique (« HANDICAP », « GRANDE PISTE »...). Les courses mélangées sont ignorées."""
    import datetime as _dt
    keys = [k for k in dict.fromkeys(keys or []) if k]
    if not keys or not date:
        return None
    d0 = _dt.date.fromisoformat(date)
    lo, hi = (d0 - _dt.timedelta(days=days)).isoformat(), (d0 + _dt.timedelta(days=days)).isoformat()
    best = None
    for i in range(0, len(keys), 400):
        ch = keys[i:i + 400]
        ph = ",".join("?" * len(ch))
        for c in conn.execute(f"""SELECT h.hist_id, h.date, COUNT(*) common,
                    (SELECT COUNT(*) FROM hist_results x WHERE x.hist_id=h.hist_id) size
                    FROM hist_results r JOIN hist_races h USING(hist_id)
                    WHERE r.horse_key IN ({ph}) AND h.date BETWEEN ? AND ? AND h.distance IS ? AND COALESCE(h.mixed,0)=0
                    GROUP BY h.hist_id""", [*ch, lo, hi, distance]):
            if _same_race(c["common"], len(keys), c["size"]):
                score = (c["date"] == date, c["common"], c["date"])
                if best is None or score > best[0]:
                    best = (score, c["hist_id"])
    return best[1] if best else None


def resolve_hist_id(conn, hid, date, distance, keys):
    """-> (identifiant à utiliser, course déjà connue ?). La même course déjà connue (find_equivalent_hist) ; sinon `hid` s'il est
    libre (ou encore vide) ; sinon `hid#2`, `hid#3`... : le libellé désigne déjà une AUTRE course, on ne les mélange jamais."""
    eq = find_equivalent_hist(conn, date, distance, keys)
    if eq:
        return eq, True
    cur, k = hid, 1
    while True:
        r = conn.execute("SELECT (SELECT COUNT(*) FROM hist_results x WHERE x.hist_id=h.hist_id) n FROM hist_races h WHERE h.hist_id=?",
                         (cur,)).fetchone()
        if r is None or r["n"] == 0:
            return cur, False
        k += 1
        cur = f"{hid}#{k}"


def store_hist(conn, hr, rows, need_discipline=False):
    """Range une course d'historique (`hr` : colonnes de hist_races) et ses résultats (`rows` : horse_key, place, code, weight, rk,
    margin, name) SANS JAMAIS mélanger deux courses : la même course déjà connue (mêmes chevaux) est COMPLÉTÉE (date la plus récente
    = la bonne : l'ancienne lecture PMU en UTC datait certaines courses de la veille) ; sinon nouvel identifiant.
    Retourne (hist_id, nombre de résultats ajoutés) ; (None, 0) si la course est inconnue et sans discipline (need_discipline)."""
    keys = [x["horse_key"] for x in rows if x.get("horse_key")]
    hid, known = resolve_hist_id(conn, hr["hist_id"], hr["date"], hr.get("distance"), keys)
    if known:
        conn.execute("UPDATE hist_races SET date=? WHERE hist_id=? AND date<?", (hr["date"], hid, hr["date"]))
        conn.execute("UPDATE hist_races SET field_size=? WHERE hist_id=? AND COALESCE(field_size,0)<?",
                     (hr.get("field_size"), hid, hr.get("field_size") or 0))
        if hr.get("discipline") and hr["discipline"] != "MONTE":   # ancienne lecture Zone-Turf : « Mont… » (hippodrome) pris pour du monté
            conn.execute("UPDATE hist_races SET discipline=? WHERE hist_id=? AND discipline='MONTE' AND hippodrome LIKE '%MONT%'",
                         (hr["discipline"], hid))
        if hr.get("surface") not in (None, "INCONNUE"):           # surface apprise après coup : on remplit le vide, sans rien écraser
            conn.execute("UPDATE hist_races SET surface=? WHERE hist_id=? AND COALESCE(surface,'INCONNUE')='INCONNUE'", (hr["surface"], hid))
    else:
        if need_discipline and not hr.get("discipline"):
            return None, 0
        # identifiant libre ou vidé (ex. ancienne course mélangée dont tous les chevaux ont retrouvé leur vraie course) : fiche neuve
        conn.execute("DELETE FROM hist_races WHERE hist_id=? AND NOT EXISTS (SELECT 1 FROM hist_results WHERE hist_id=?)", (hid, hid))
        upsert(conn, "hist_races", {**{k: v for k, v in hr.items() if k != "mixed"}, "hist_id": hid}, replace=False)
    added = 0
    for x in rows:
        if not x.get("horse_key"):
            continue
        cur = conn.execute("""INSERT OR IGNORE INTO hist_results(hist_id,horse_key,place,code,weight,rk,margin,name)
                              VALUES(?,?,?,?,?,?,?,?)""", (hid, x["horse_key"], x.get("place"), x.get("code") or "OK", x.get("weight"),
                                                         x.get("rk"), x.get("margin"), x.get("name")))
        added += cur.rowcount
        if not cur.rowcount:                                   # déjà connu : on complète ce qui manquait (écarts, réductions, poids...)
            conn.execute("""UPDATE hist_results SET name=COALESCE(name,?), place=COALESCE(place,?), rk=COALESCE(rk,?),
                            weight=COALESCE(weight,?), margin=COALESCE(margin,?) WHERE hist_id=? AND horse_key=?""",
                         (x.get("name"), x.get("place"), x.get("rk"), x.get("weight"), x.get("margin"), hid, x["horse_key"]))
    drop_superseded_mixed(conn, keys, hr["date"], hr.get("distance"), keep=hid)
    return hid, added


def drop_superseded_mixed(conn, keys, date, distance, keep=None):
    """Les résultats de ces chevaux rangés par erreur dans une course mélangée (même distance, à un jour près) sont remplacés par
    leur vraie course, qu'on vient de ranger : on les retire de la course mélangée (pas de double compte)."""
    import datetime as _dt
    keys = [k for k in dict.fromkeys(keys or []) if k]
    if not keys or not date:
        return 0
    d0 = _dt.date.fromisoformat(date)
    lo, hi = (d0 - _dt.timedelta(days=1)).isoformat(), (d0 + _dt.timedelta(days=1)).isoformat()
    n = 0
    for i in range(0, len(keys), 400):
        ch = keys[i:i + 400]
        ph = ",".join("?" * len(ch))
        n += conn.execute(f"""DELETE FROM hist_results WHERE horse_key IN ({ph}) AND hist_id IN
                              (SELECT hist_id FROM hist_races WHERE mixed=1 AND distance IS ? AND date BETWEEN ? AND ?
                               AND hist_id IS NOT ?)""",
                          [*ch, distance, lo, hi, keep]).rowcount
    return n


def upsert(conn, table, row: dict, replace=True):
    cols = list(row)
    verb = "INSERT OR REPLACE" if replace else "INSERT OR IGNORE"
    conn.execute(f"{verb} INTO {table}({','.join(cols)}) VALUES({','.join('?' * len(cols))})",
                 [row[c] for c in cols])


def rows(conn, sql, args=()):
    return [dict(r) for r in conn.execute(sql, args).fetchall()]


_FIGES_FICHIER = pathlib.Path(__file__).with_name("reglages_figes.json")
CLES_FIGEES = ("weights", "temperature", "market_alpha", "gbm_alpha")


def get_state(conn, disc, key, default=None):
    import json
    if not config.APPRENTISSAGE_AUTO and key in CLES_FIGEES:          # la base ne peut plus changer le moteur
        fige = json.loads(_FIGES_FICHIER.read_text())["disciplines"].get(disc, {})
        return fige.get(key, default)
    r = conn.execute("SELECT value FROM model_state WHERE discipline=? AND key=?", (disc, key)).fetchone()
    return json.loads(r["value"]) if r else default


def set_state(conn, disc, key, value):
    import json
    if not config.APPRENTISSAGE_AUTO and key in CLES_FIGEES:
        return
    conn.execute("INSERT OR REPLACE INTO model_state VALUES(?,?,?)", (disc, key, json.dumps(value)))


_HIPPO_PREFIX = re.compile(r"^(PARIS|GB|IRE|USA|ARG|URU|HK|BRA|AUS|JPN|UAE)-")


def hippo_key(name):
    """Clé d'un hippodrome : la même piste écrite de plusieurs façons (« PARIS-VINCENNES »/« VINCENNES », « GB-ASCOT »/« ASCOT »,
    « AGON-COUTAINVILLE »/« AGON COUTAINVILLE ») donne la même clé."""
    s = unicodedata.normalize("NFD", name or "").encode("ascii", "ignore").decode().upper().strip()
    return re.sub(r"[^A-Z0-9]", "", _HIPPO_PREFIX.sub("", s))


# Pistes dont l'historique porte un autre nom que le PMU (« TOULOUSE »/« LA CEPIERE », « CAGNES SUR MER »/« CAGNES/MER »...).
# Appliqué au calcul du PLAT seulement : gain mesuré en plat, aucun en attelé (voir CHANGELOG_MOTEUR.md). () = retour à l'ancien calcul.
HIPPO_ALIAS_DISCS = ("PLAT",)
_HIPPO_ALIAS = json.loads(pathlib.Path(__file__).with_name("hippo_alias.json").read_text(encoding="utf-8"))["alias"]


def track_key(name, disc=None):
    """`hippo_key`, plus les noms équivalents si la discipline est concernée (HIPPO_ALIAS_DISCS)."""
    k = hippo_key(name)
    return _HIPPO_ALIAS.get(k, k) if disc in HIPPO_ALIAS_DISCS else k


def hippo_variants(conn, name, disc=None):
    """Toutes les graphies de `name` présentes dans nos tables (courses du jour et historique)."""
    k = track_key(name, disc)
    if not k:
        return [name] if name else []
    out = {name}
    for t in ("hist_races", "races"):
        out |= {r[0] for r in conn.execute(f"SELECT DISTINCT hippodrome FROM {t}") if r[0] and track_key(r[0], disc) == k}
    return sorted(out)


# Plat sur le sable (PSF) : hippodromes réunis dans la même référence pour les lignes et l'affinité hippodrome (demande du 26/12/2026).
# () = retour à « même hippodrome seulement ».
PSF_GROUPS = (("CHANTILLY", "DEAUVILLE"),)


def psf_group(race):
    """Les hippodromes réunis avec celui d'une course de plat courue en PSF, sinon None."""
    if race.get("discipline") != "PLAT" or not str(race.get("going") or "").upper().startswith("PSF"):
        return None
    k = track_key(race.get("hippodrome"), "PLAT")
    return next((g for g in PSF_GROUPS if k in g), None)


def not_psf(going):
    """Vrai si la course d'historique n'est pas connue comme courue en PSF (surface inconnue comprise)."""
    return not str(going or "").upper().startswith("PSF")


RK_MIN, RK_MAX = 50.0, 130.0      # réduction kilométrique plausible (s/km) ; au-delà : codes sentinelles (568,8 ; 148,8…) ou erreurs de lecture


def sane_rk(v):
    """Une réduction kilométrique hors de [50 ; 130] s/km n'est pas un chrono : traitée comme absente (la donnée brute reste en base)."""
    return v if v is not None and RK_MIN <= v <= RK_MAX else None


BILAN_FR_FROM = "2026-12-22"      # à partir de cette date, le Bilan ne compte que les courses françaises (avant : tout, inchangé)


BILAN_EXCL_SQL = ("(SELECT race_id FROM races WHERE date>='" + BILAN_FR_FROM +
                  "' AND ((country IS NOT NULL AND UPPER(country)<>'FRA') OR source='ZETURF'))")


def bilan_excluded(conn):
    """Courses écartées du Bilan : réunions étrangères (pays connu et différent de FRA, ou programme ZEturf seul) datées à partir de BILAN_FR_FROM.
    Pays inconnu (NULL) = conservée : on n'écarte jamais une course sans preuve qu'elle est étrangère."""
    return {r[0] for r in conn.execute(
        "SELECT race_id FROM races WHERE date>=? AND ((country IS NOT NULL AND UPPER(country)<>'FRA') OR source='ZETURF')", (BILAN_FR_FROM,))}
