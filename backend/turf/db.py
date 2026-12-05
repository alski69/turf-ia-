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
    return conn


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
