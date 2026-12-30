"""Construction des features « as-of » (aucune fuite du futur : tout est filtré sur date < jour de course)."""
from __future__ import annotations
import json, math, statistics
from collections import defaultdict
from datetime import date, timedelta
from . import config, music as mu
from . import db
from .db import rows
from .disciplines import SPECS, MUSIC_DISCS
from .lines import compute_lines
from .engines import ENGINES

Z_CLIP = 2.5
YIELD = 0.12


def _shrunk(k, n, prior, strength):
    return (k + prior * strength) / (n + strength)


def _history(conn, keys, before):
    """Historique de chaque cheval (récent d'abord) à partir de hist_results/hist_races."""
    out = defaultdict(list)
    for i in range(0, len(keys), 400):
        ch = keys[i:i + 400]
        ph = ",".join("?" * len(ch))
        for r in conn.execute(
                f"""SELECT r.*, h.date, h.hippodrome, h.discipline, h.distance, h.going, h.field_size, h.track_type
                    FROM hist_results r JOIN hist_races h USING(hist_id)
                    WHERE r.horse_key IN ({ph}) AND h.date<? ORDER BY h.date DESC""", [*ch, before]):
            d = dict(r); d["rk"] = db.sane_rk(d.get("rk")); out[r["horse_key"]].append(d)
    return out


def _place_score(h):
    if h["code"] != "OK" or not h["place"]:
        return 0.0 if h["code"] != "OK" else 0.2
    fs = max(h.get("field_size") or 0, h["place"], 2)
    return 1.0 - (h["place"] - 1) / (fs - 1)


def _apt(hist, pred, k=2.0):
    sel = [h for h in hist if pred(h)][:12]
    if not sel:
        return None
    return _shrunk(sum(_place_score(h) for h in sel), len(sel), 0.5, k) - 0.5


def _people_rates(conn, race, runners, col):
    names = list({r[col] for r in runners if r.get(col)})
    if not names:
        return {}
    ph = ",".join("?" * len(names))
    q = rows(conn, f"""SELECT {col} AS nm, COUNT(*) n, SUM(finish_pos<=3) p FROM runners
        JOIN races USING(race_id) WHERE {col} IN ({ph}) AND date<? AND discipline=? AND finish_pos IS NOT NULL
        GROUP BY {col}""", [*names, race["date"], race["discipline"]])
    return {x["nm"]: _shrunk(x["p"] or 0, x["n"], 0.27, 25) - 0.27 for x in q}


def _people_recent(conn, race, runners):
    """Forme récente du jockey (90 j, même discipline) et réussite du duo jockey x entraîneur (12 mois), lissées vers la moyenne.
    Uniquement des courses AVANT la date de la course (aucune fuite)."""
    d = date.fromisoformat(race["date"])
    c90, c365 = (d - timedelta(days=90)).isoformat(), (d - timedelta(days=365)).isoformat()
    j90, duo = {}, {}
    for r in runners:
        j, t = r.get("jockey"), r.get("trainer")
        if j and j not in j90:
            q = rows(conn, """SELECT COUNT(*) n, SUM(finish_pos<=3) p FROM runners JOIN races USING(race_id)
                WHERE jockey=? AND date<? AND date>=? AND discipline=? AND finish_pos IS NOT NULL""", [j, race["date"], c90, race["discipline"]])[0]
            j90[j] = _shrunk(q["p"] or 0, q["n"] or 0, 0.27, 15) - 0.27 if q["n"] else None
        if j and t and (j, t) not in duo:
            q = rows(conn, """SELECT COUNT(*) n, SUM(finish_pos<=3) p FROM runners JOIN races USING(race_id)
                WHERE jockey=? AND trainer=? AND date<? AND date>=? AND finish_pos IS NOT NULL""", [j, t, race["date"], c365])[0]
            duo[(j, t)] = _shrunk(q["p"] or 0, q["n"] or 0, 0.27, 10) - 0.27 if q["n"] else None
    return j90, duo


def _tandem(conn, race, runners):
    out = {}
    for r in runners:
        if not r.get("jockey"):
            continue
        q = rows(conn, """SELECT COUNT(*) n, SUM(finish_pos<=3) p FROM runners JOIN races USING(race_id)
            WHERE horse_key=? AND jockey=? AND date<? AND finish_pos IS NOT NULL""",
                 [r["horse_key"], r["jockey"], race["date"]])[0]
        out[r["num"]] = _shrunk(q["p"] or 0, q["n"] or 0, 0.27, 3) - 0.27
    return out


def _draw_bias(conn, race):
    """Biais de corde appris sur NOTRE base (même hippodrome, distance ±150 m). {draw: avantage}."""
    hv = db.hippo_variants(conn, race["hippodrome"], race["discipline"]) or [race["hippodrome"]]
    q = rows(conn, """SELECT draw, finish_pos, nb_runners FROM runners JOIN races USING(race_id)
        WHERE hippodrome IN (%s) AND discipline=? AND ABS(distance-?)<=150 AND date<? AND draw IS NOT NULL
        AND finish_pos IS NOT NULL AND nb_runners>=5""" % ",".join("?" * len(hv)),
             [*hv, race["discipline"], race["distance"] or 0, race["date"]])
    by = defaultdict(list)
    for x in q:
        by[min(x["draw"], 14)].append(1 - (x["finish_pos"] - 1) / (x["nb_runners"] - 1))
    return {d: (sum(v) / len(v) - 0.5) * len(v) / (len(v) + 30) for d, v in by.items()}


def _last_shoes(conn, key, before):
    """(code, exacte ?) de la dernière ferrure CONNUE du cheval. exacte = lue avec le plaqué (shoes_raw renseigné) ;
    les lignes ZEturf anciennes (ferrure inventée « ferré ») sont ignorées."""
    r = conn.execute("""SELECT shoes, shoes_raw FROM runners JOIN races USING(race_id) WHERE horse_key=? AND date<?
        AND runners.status='PARTANT' AND shoes IS NOT NULL AND (COALESCE(races.source,'')<>'ZETURF' OR shoes_raw IS NOT NULL)
        ORDER BY date DESC LIMIT 1""", (key, before)).fetchone()
    return (r["shoes"], r["shoes_raw"] is not None) if r else (None, False)


def _start_apt(conn, key, mode, before):
    if not mode or mode == "NA":
        return None
    r = conn.execute("""SELECT COUNT(*) n, SUM(finish_pos<=3) p FROM runners JOIN races USING(race_id)
        WHERE horse_key=? AND start_mode=? AND date<? AND finish_pos IS NOT NULL""", (key, mode, before)).fetchone()
    return None if not r["n"] else _shrunk(r["p"] or 0, r["n"], 0.27, 4) - 0.27


def build_raw(conn, race: dict, runners: list[dict]):
    """-> (raw features par num, lignes). runners = partants uniquement."""
    disc = race["discipline"]
    spec = SPECS[disc]
    trot = disc in ("ATTELE", "MONTE")
    D = race.get("distance") or 0
    keys = [r["horse_key"] for r in runners]
    hist = _history(conn, keys, race["date"])
    lines = compute_lines(conn, race, runners)
    jr, tr = _people_rates(conn, race, runners, "jockey"), _people_rates(conn, race, runners, "trainer")
    tand = _tandem(conn, race, runners)
    j90, duo = _people_recent(conn, race, runners)
    draw_b = _draw_bias(conn, race) if disc == "PLAT" else {}
    mdiscs = MUSIC_DISCS[disc]
    inv = [1 / r["odds"] for r in runners if r.get("odds")]
    overround = sum(inv) if len(inv) == len(runners) and inv else None
    raw = {}
    ctx = {"conn": conn, "race": race, "runners": runners, "D": D, "draw_bias": draw_b, "mdiscs": mdiscs,
           "last_shoes": lambda k: _last_shoes(conn, k, race["date"]),
           "start_apt": lambda k, m: _start_apt(conn, k, m, race["date"])}
    for r in runners:
        h = hist.get(r["horse_key"], [])
        items = mu.parse(r.get("music"))
        ctx["hist"], ctx["items"] = h, items
        n = r.get("nb_races") or 0
        f = {}
        f["form"] = mu.form(items)
        f["win_rate"] = _shrunk(r.get("nb_wins") or 0, n, 0.09, 8) - 0.09 if n else None
        f["place_rate"] = _shrunk(min(n, (r.get("nb_wins") or 0) + (r.get("nb_places") or 0)), n, 0.27, 8) - 0.27 if n else None
        gains = r.get("earnings")
        if config.GAINS_ZERO_REELS and gains is None and n and race.get("source") != "ZETURF":
            gains = 0.0                       # le PMU envoie toujours le champ : vide en base = 0 € gagné
        f["earn_start"] = math.log1p(max(gains, 0) / max(n, 1)) if gains or (config.GAINS_ZERO_REELS and gains == 0) else None
        if h:
            d = (date.fromisoformat(race["date"]) - date.fromisoformat(h[0]["date"])).days
            f["rest"] = -abs(math.log((d + 1) / 25.0))
        else:
            f["rest"] = None
        f["age_fit"] = -abs((r.get("age") or spec["peak_age"]) - spec["peak_age"]) if r.get("age") else None
        f["dist_apt"] = _apt(h, lambda x: x["distance"] and D and abs(x["distance"] - D) <= 0.15 * D)
        group = db.psf_group(race)                       # PSF : Chantilly et Deauville = même référence (sans les courses connues sur gazon)
        f["track_apt"] = _apt(h, lambda x: (db.track_key(x["hippodrome"], disc) in group and not db.not_psf(x.get("going"))) if group
                              else db.track_key(x["hippodrome"], disc) == db.track_key(race.get("hippodrome"), disc))
        gs = race.get("going_score")
        f["going_apt"] = _apt(h, lambda x: gs is not None and (_gs(x) is not None) and abs(_gs(x) - gs) <= 0.2)
        f["jockey_rate"] = jr.get(r.get("jockey"))
        f["trainer_rate"] = tr.get(r.get("trainer"))
        f["tandem_rate"] = tand.get(r["num"])
        f["jockey90"] = j90.get(r.get("jockey"))
        f["duo_rate"] = duo.get((r.get("jockey"), r.get("trainer")))
        ln = lines["ratings"][r["num"]]
        f["line_rating"] = ln["rating"] if ln["evidence"] > 0 else None
        f["h2h_net"] = lines["h2h"][r["num"]] if ln["evidence"] > 0 else None
        f["market"] = math.log((1 / r["odds"]) / overround) if (overround and r.get("odds")) else None

        ENGINES[disc].features(ctx, r, f)      # variables propres à la discipline (turf/engines/)
        raw[r["num"]] = f
    return raw, lines


def _gs(hist_row):
    from .config import going_score
    return going_score(hist_row.get("going"))


def standardize(raw: dict, feature_names):
    """z-score dans le lot, manquants -> 0 (= moyenne du lot). Retourne (z, qualité 0..1 par num)."""
    nums = list(raw)
    z = {n: {} for n in nums}
    avail = {n: 0 for n in nums}
    for k in feature_names:
        vals = [raw[n].get(k) for n in nums]
        present = [v for v in vals if v is not None]
        mu_, sd = (statistics.fmean(present), statistics.pstdev(present)) if len(present) >= 2 else (0, 0)
        for n, v in zip(nums, vals):
            if v is None or sd < 1e-9:
                z[n][k] = 0.0
            else:
                z[n][k] = max(-Z_CLIP, min(Z_CLIP, (v - mu_) / sd))
            avail[n] += v is not None
    q = {n: avail[n] / max(len(feature_names), 1) for n in nums}
    return z, q


MAX_ABSENCE_DAYS = 90      # un cheval absent depuis plus de 90 jours est retiré du pronostic


def long_absent(conn, race, runners, limit=MAX_ABSENCE_DAYS):
    """{num: jours depuis la dernière course} des partants absents depuis PLUS de `limit` jours.
    Un inédit (aucune course connue) n'est pas concerné : il n'a pas « cessé de courir »."""
    hist = _history(conn, [r["horse_key"] for r in runners], race["date"])
    d0 = date.fromisoformat(race["date"])
    out = {}
    for r in runners:
        h = hist.get(r["horse_key"])
        if h:
            d = (d0 - date.fromisoformat(h[0]["date"])).days
            if d > limit:
                out[r["num"]] = d
    return out


def race_inputs(conn, race_id):
    race = rows(conn, "SELECT * FROM races WHERE race_id=?", (race_id,))[0]
    runners = rows(conn, "SELECT * FROM runners WHERE race_id=? AND status='PARTANT' ORDER BY num", (race_id,))
    return race, runners


def trainer_context(conn, race, runners):
    """Par partant : stats de l'entraîneur (12 mois / 75 jours, d'après NOTRE base) et engagements dans la réunion / aujourd'hui.
    Retourne {num: {...}}. Tout champ inconnu vaut None : l'interface sait l'ignorer."""
    d0 = date.fromisoformat(race["date"])
    first = conn.execute("SELECT MIN(date) FROM races WHERE status='SETTLED'").fetchone()[0]
    coverage = (d0 - date.fromisoformat(first)).days if first else 0
    out = {}
    for r in runners:
        tr = r.get("trainer")
        if not tr:
            out[r["num"]] = None
            continue
        st = {}
        for label, days in (("d365", 365), ("d75", 75)):
            since = (d0 - timedelta(days=days)).isoformat()
            q = conn.execute("""SELECT COUNT(*) n, COALESCE(SUM(ru.finish_pos=1),0) w, COALESCE(SUM(ru.finish_pos<=3),0) p
                FROM runners ru JOIN races ra USING(race_id) WHERE ru.trainer=? AND ra.date<? AND ra.date>=?
                AND ra.status='SETTLED' AND ru.status='PARTANT'""", (tr, race["date"], since)).fetchone()
            st[label] = {"runs": q["n"], "wins": q["w"], "places": q["p"]} if q["n"] else None
        today = conn.execute("""SELECT ra.race_id, ra.reunion, ra.course, ru.horse_key FROM runners ru JOIN races ra USING(race_id)
            WHERE ru.trainer=? AND ra.date=? AND ru.status='PARTANT' ORDER BY ra.reunion, ra.course""", (tr, race["date"])).fetchall()
        meeting = [t for t in today if t["reunion"] == race["reunion"]]
        uniq = lambda rows, f: list(dict.fromkeys(f(t) for t in rows))            # dédoublonne en gardant l'ordre
        out[r["num"]] = {
            "name": tr, "stats": st, "coverage_days": coverage,
            "meeting_horses": len({t["horse_key"] for t in meeting}),             # chevaux engagés dans la réunion
            "meeting_runs": len(uniq(meeting, lambda t: t["race_id"])),           # courses distinctes de la réunion
            "today_horses": len({t["horse_key"] for t in today}),                 # chevaux engagés aujourd'hui (toutes réunions)
            "today_runs": len(uniq(today, lambda t: t["race_id"])),               # courses distinctes aujourd'hui
            "today_races": uniq(today, lambda t: f"R{t['reunion']}C{t['course']}")[:8]}
    return out
