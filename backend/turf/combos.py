"""Repères « cheval × jockey × entraîneur × hippodrome » : quels partants ont déjà GAGNÉ ici, avec le jockey du jour ou avec l'entraîneur du jour.

Case d'information seulement : n'entre dans AUCUNE probabilité, AUCUN classement, AUCUN poids (lecture seule, comme les blocs « opportunités »
et « outsiders »). Source : la base `rides` (3 ans de courses PMU avec jockey/entraîneur/résultat), condensée chaque nuit dans `combos.sqlite`.
Seules les courses STRICTEMENT antérieures au jour de la course affichée sont comptées.
Ferrure (trot) : ferrure du jour (+ changement par rapport à la dernière course) ; ferrure lors de la victoire seulement si elle figure dans nos propres
courses enregistrées (la base PMU historique ne la fournit pas) — sinon « non disponible », jamais déduite."""
from __future__ import annotations
import datetime as dt, json, os, pathlib, sqlite3
from . import db, horspmu, shoes
from .shadow import nkey

DDL = """CREATE TABLE IF NOT EXISTS combos(kind TEXT, horse_key TEXT, who TEXT, hippo TEXT, rides_json TEXT, PRIMARY KEY(kind, horse_key, who, hippo));
CREATE TABLE IF NOT EXISTS duo(disc TEXT, jk TEXT, tk TEXT, hippo TEXT, n INTEGER, wins INTEGER, podiums INTEGER, ew REAL, ep REAL, PRIMARY KEY(disc, jk, tk, hippo));
CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT);"""
SAME_DIST = 100
DUO_MIN_POD, DUO_MAX = 0.45, 5   # affichage du duo entraîneur × jockey : taux de placés (top 3) d'au moins 45 %, 5 partants au plus
SHRINK_K = 30            # lissage du duo entraîneur × jockey : comme le mode parallèle (équivaut à 30 courses « normales » ajoutées)          # « même distance » = à 100 m près


def build(rides_conn, out_path, as_of=None):
    """kind J = (cheval, jockey, hippodrome), T = (cheval, entraîneur, hippodrome), H = (cheval, hippodrome, tous jockeys). Seules les combinaisons
    comptant au moins une victoire sont gardées, avec TOUTES leurs courses (date, place, distance, incident) pour compter exactement avant une date donnée."""
    acc = {}
    duo = {}
    q = """SELECT date, horse_key, jockey, trainer, hippodrome, distance, place, code, discipline, n_partants FROM rides
           WHERE status='PARTANT' AND n_partants>=3 AND horse_key IS NOT NULL AND horse_key!='' AND hippodrome IS NOT NULL
           AND discipline IN ('PLAT','ATTELE','MONTE','OBSTACLE')""" + (" AND date<=?" if as_of else "")
    for d, hk, j, t, hip, dist, place, code, disc, npart in rides_conn.execute(q, (as_of,) if as_of else ()):
        hp = db.hippo_key(hip)
        inc = 1 if (place is None and (code or "OK") != "OK") else 0
        if not inc and nkey(j) and nkey(t):          # duo entraîneur × jockey : sans incident ; « attendu » = ce que ferait un partant moyen de ces courses
            for h in ("", hp):
                a = duo.setdefault((disc, nkey(j), nkey(t), h), [0, 0, 0, 0.0, 0.0])
                a[0] += 1; a[1] += place == 1; a[2] += bool(place and place <= 3); a[3] += 1 / npart; a[4] += min(1, 3 / npart)
        r = [d, place or 0, dist or 0, inc, j or ""]
        jk, tk = nkey(j), nkey(t)
        for kind, who in (("J", jk), ("T", tk), ("H", "")):
            if kind != "H" and not who:
                continue
            acc.setdefault((kind, hk, who, hp), []).append(r)
    out = pathlib.Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    if out.exists():
        out.unlink()
    c = sqlite3.connect(out)
    c.executescript(DDL)
    kept = 0
    for (kind, hk, who, hp), rs in acc.items():
        if kind == "J" or any(x[1] == 1 for x in rs):   # J : tout est gardé (case cheval + jockey ici : un placé hors PMU doit pouvoir s'ajouter au compte exact)
            c.execute("INSERT INTO combos VALUES(?,?,?,?,?)", (kind, hk, who, hp, json.dumps(rs, separators=(",", ":"))))
            kept += 1
    c.executemany("INSERT INTO duo VALUES(?,?,?,?,?,?,?,?,?)", [(*k, *v) for k, v in duo.items()])
    last = max((x[0] for rs in acc.values() for x in rs), default=None)
    meta = {"as_of": as_of or last, "rows": kept, "duos": len(duo), "built_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")}
    c.executemany("INSERT INTO meta VALUES(?,?)", [(k, json.dumps(v)) for k, v in meta.items()])
    c.commit(); c.close()
    return meta


def _stats(rides_json, before, dist):
    """Courses strictement avant `before` : (courses courues sans incident, victoires, podiums, dernière victoire, victoires à ≤100 m de `dist`)."""
    rs = [x for x in json.loads(rides_json) if x[0] < before]
    ran = [x for x in rs if not x[3]]
    wins = [x for x in ran if x[1] == 1]
    return {"n": len(ran), "wins": len(wins), "podiums": sum(1 for x in ran if 0 < x[1] <= 3),
            "last_win": max((w[0] for w in wins), default=None),
            "wins_same_dist": sum(1 for w in wins if dist and w[2] and abs(w[2] - dist) <= SAME_DIST),
            "last_win_dist": next((w[2] for w in sorted(wins, reverse=True)[:1]), None)}


def _rates(row):
    n, w, p, ew, ep = row
    kw, kp = ew / n, ep / n                      # taux « normal » d'un partant moyen de ces courses
    return {"n": n, "wins": w, "podiums": p, "win_rate": w / n, "pod_rate": p / n, "win_expected": kw, "pod_expected": kp,
            "win_smooth": (w + SHRINK_K * kw) / (n + SHRINK_K), "pod_smooth": (p + SHRINK_K * kp) / (n + SHRINK_K)}


def _duo(c, disc, jk, tk, hp, as_of, day):
    """Statistiques du duo entraîneur × jockey du jour (même discipline, 3 ans, sans incidents), au total et à cet hippodrome.
    Taux lissé = (réussites + 30 × taux normal) / (courses + 30). None si le duo est inconnu ou si la base n'est pas strictement antérieure au jour."""
    if not (jk and tk and disc and as_of and as_of < day):
        return None
    got = {h: c.execute("SELECT n,wins,podiums,ew,ep FROM duo WHERE disc=? AND jk=? AND tk=? AND hippo=?", (disc, jk, tk, h)).fetchone() for h in ("", hp)}
    if not got[""]:
        return None
    return {"all": _rates(got[""]), "here": _rates(got[hp]) if got[hp] else None}


def _past_win_shoes(conn, horse_key, hippo, before, jockey_key=None):
    """Ferrure lors d'une victoire AU MÊME hippodrome (avec le même jockey si précisé), si cette course est dans nos propres données ; sinon None."""
    for r in conn.execute("""SELECT r.shoes, r.jockey, ra.date, ra.hippodrome FROM runners r JOIN races ra ON ra.race_id=r.race_id
                             WHERE r.horse_key=? AND r.finish_pos=1 AND r.status='PARTANT' AND ra.date<? ORDER BY ra.date DESC""", (horse_key, before)):
        if db.hippo_key(r["hippodrome"]) == hippo and r["shoes"] and (not jockey_key or nkey(r["jockey"]) == jockey_key):
            return r["shoes"], r["date"]
    return None


def _placed_shoes(conn, horse_key, hippo, before, jockey_key, extra=()):
    """Déferré (True/False) à chaque course où le cheval a été placé (top 3) ICI avec CE jockey, d'après nos propres données ; la plus récente d'abord.
    Liste vide si aucune de ces courses n'a de ferrure connue. Le plaqué seul compte comme « pas déferré »."""
    q = """SELECT r.shoes, r.jockey, ra.hippodrome FROM runners r JOIN races ra ON ra.race_id=r.race_id
           WHERE r.horse_key=? AND r.finish_pos BETWEEN 1 AND 3 AND r.status='PARTANT' AND ra.date<? ORDER BY ra.date DESC"""
    ours = [shoes.d_part(r["shoes"]) != "FERRE" for r in conn.execute(q, (horse_key, before))
            if r["shoes"] and db.hippo_key(r["hippodrome"]) == hippo and nkey(r["jockey"]) == jockey_key]
    return ours + [shoes.d_part(s) != "FERRE" for _, p, s in extra if s and p and p <= 3]        # places lues sur ZEturf


def analyse(conn, race, rows, runners, path=None):
    """rows : partants (race_inputs) ; runners : sortie du moteur (lecture seule). Retourne le bloc à publier ; ne modifie rien."""
    path = path or os.environ.get("TURF_COMBOS")
    if not path or not pathlib.Path(path).exists():
        return {"status": "absent"}
    c = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    meta = {k: json.loads(v) for k, v in c.execute("SELECT k, v FROM meta")}
    hp = db.hippo_key(race.get("hippodrome"))
    day, dist = race["date"], race.get("distance") or 0
    trot = race.get("discipline") in ("ATTELE", "MONTE")
    info = {r["num"]: r for r in rows}
    get = lambda kind, hk, who: (c.execute("SELECT rides_json FROM combos WHERE kind=? AND horse_key=? AND who=? AND hippo=?", (kind, hk, who, hp)).fetchone() or [None])[0]
    cands, duos, track = [], [], []
    for d in runners:
        x = info.get(d["num"]) or {}
        hk = x.get("horse_key")
        if not hk:
            continue
        jk, tk = nkey(x.get("jockey")), nkey(x.get("trainer"))
        du = _duo(c, race.get("discipline"), jk, tk, hp, meta.get("as_of"), day)
        if du:
            duos.append({"num": d["num"], "name": d.get("name"), "odds": d.get("odds"), "rank": d.get("rank"),
                         "jockey": x.get("jockey"), "trainer": x.get("trainer"), **du})
        sj = _stats(get("J", hk, jk), day, dist) if jk and get("J", hk, jk) else None
        st = _stats(get("T", hk, tk), day, dist) if tk and get("T", hk, tk) else None
        sh = _stats(get("H", hk, ""), day, dist) if get("H", hk, "") else None
        # case « cheval + jockey ici » : courses PMU + courses hors PMU (base à part ; jamais deux fois la même date)
        mine = get("J", hk, jk) if jk else None
        known = {r[0] for r in json.loads(mine)} if mine else set()
        zt = horspmu.rides_for(os.environ.get("TURF_HORSPMU"), hk, hp, day, x.get("jockey"))
        extra = [e for e in zt if e[0] not in known]            # pour le compte ; pour la ferrure, toutes les dates (zt) servent
        tk_ = dict(sj or {"n": 0, "wins": 0, "podiums": 0})
        tk_["n"] += len(extra)
        tk_["wins"] += sum(1 for _, p, _s in extra if p == 1)
        tk_["podiums"] += sum(1 for _, p, _s in extra if p and p <= 3)
        if tk_["podiums"]:                                      # déjà placé ensemble sur cette piste
            today = x.get("shoes") if trot else None
            past = _placed_shoes(conn, hk, hp, day, jk, zt) if today else []
            deferred = shoes.d_part(today) != "FERRE" if today else False
        if tk_["podiums"] and not (today and not deferred and past and all(past)):   # bien fait ici seulement déferré, ferré aujourd'hui : écarté
            track.append({"num": d["num"], "name": d.get("name"), "odds": d.get("odds"), "rank": d.get("rank"), "jockey": x.get("jockey"),
                          "n": tk_["n"], "wins": tk_["wins"], "podiums": tk_["podiums"],
                          "priority": bool(deferred and past and not any(past)),     # bien fait ici ferré, déferré aujourd'hui : toujours en tête
                          "shoe": {"today": today, "today_label": shoes.label(today), "change": d.get("shoe_change"),
                                   "past_known": bool(past)} if today else None})
        sj = sj if sj and sj["wins"] else None
        st = st if st and st["wins"] else None
        sh = sh if sh and sh["wins"] else None
        if not (sj or st or sh):
            continue
        e = {"num": d["num"], "name": d.get("name"), "odds": d.get("odds"), "rank": d.get("rank"), "p_pub": d.get("p_pub"),
             "jockey": x.get("jockey"), "trainer": x.get("trainer"), "jockey_here": sj, "trainer_here": st, "any_jockey_here": sh}
        if trot:
            today = x.get("shoes")
            e["shoe"] = {"today": today, "today_label": shoes.label(today) if today else None, "change": d.get("shoe_change")}
            pw = _past_win_shoes(conn, hk, hp, day, jk if sj else None)
            e["shoe"]["at_win"] = pw[0] if pw else None
            e["shoe"]["at_win_label"] = shoes.label(pw[0]) if pw else None
            e["shoe"]["at_win_date"] = pw[1] if pw else None
        cands.append(e)
    top = sorted((e for e in cands if e["jockey_here"]),
                 key=lambda e: (-e["jockey_here"]["wins"], -e["jockey_here"]["wins_same_dist"], -e["jockey_here"]["wins"] / max(e["jockey_here"]["n"], 1), e["rank"] or 99))[:3]
    duos = sorted((e for e in duos if e["all"]["pod_rate"] >= DUO_MIN_POD), key=lambda e: (-e["all"]["pod_smooth"], e["rank"] or 99))[:DUO_MAX]   # demande : au plus 5, taux de placés ≥ 45 % ; tri par taux lissé
    track.sort(key=lambda e: (not e["priority"], -(e["podiums"] + 1) / (e["n"] + 3), -e["wins"], -e["n"], e["rank"] or 99))
    return {"status": "ok", "track": track, "as_of": meta.get("as_of"), "hippodrome": race.get("hippodrome"), "distance": dist, "top3": top, "duos": duos,
            "note": "Repères historiques (3 ans, courses antérieures seulement) : ils n'entrent pas dans notre pronostic."}
