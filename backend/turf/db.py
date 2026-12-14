import sqlite3, pathlib
from . import config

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
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(hist_results)")}
    if "name" not in cols:
        conn.execute("ALTER TABLE hist_results ADD COLUMN name TEXT")
    if "shoes_raw" not in {r["name"] for r in conn.execute("PRAGMA table_info(runners)")}:
        conn.execute("ALTER TABLE runners ADD COLUMN shoes_raw TEXT")   # ferrure brute (plaqué compris) ; vide = ancienne lecture
    if "p_pub" not in {r["name"] for r in conn.execute("PRAGMA table_info(predictions)")}:
        conn.execute("ALTER TABLE predictions ADD COLUMN p_pub REAL")     # probabilité publiée (mélange marché) ; p_win = modèle seul
    # noms connus via nos propres partants (les autres seront renseignés à la prochaine collecte)
    conn.execute("""UPDATE hist_results SET name=(SELECT r.name FROM runners r WHERE r.horse_key=hist_results.horse_key LIMIT 1)
                    WHERE name IS NULL""")
    conn.commit()


def find_equivalent_hist(conn, date, distance, name):
    """hist_id d'une course déjà connue sous un autre libellé d'hippodrome (« MONS » vs « MONS (GHLIN) »)."""
    r = conn.execute("SELECT hist_id FROM hist_races WHERE date=? AND distance IS ? AND name IS ? LIMIT 1", (date, distance, name)).fetchone()
    return r["hist_id"] if r else None


def upsert(conn, table, row: dict, replace=True):
    cols = list(row)
    verb = "INSERT OR REPLACE" if replace else "INSERT OR IGNORE"
    conn.execute(f"{verb} INTO {table}({','.join(cols)}) VALUES({','.join('?' * len(cols))})",
                 [row[c] for c in cols])


def rows(conn, sql, args=()):
    return [dict(r) for r in conn.execute(sql, args).fetchall()]


def get_state(conn, disc, key, default=None):
    import json
    r = conn.execute("SELECT value FROM model_state WHERE discipline=? AND key=?", (disc, key)).fetchone()
    return json.loads(r["value"]) if r else default


def set_state(conn, disc, key, value):
    import json
    conn.execute("INSERT OR REPLACE INTO model_state VALUES(?,?,?)", (disc, key, json.dumps(value)))
