"""Réparations ponctuelles : historique (courses mélangées, doublons, dates décalées), remise à zéro de l'apprentissage contaminé."""
from __future__ import annotations
import pathlib
from datetime import date
from . import db, config, engine, feedback


def flag_mixed(conn):
    """Marque (mixed=1) les courses d'historique qui mélangent plusieurs courses rangées ensemble par erreur : deux places en double
    ou plus (deux gagnants ET deux 2es...), ou une même place trois fois. Un dead-heat (une seule place partagée) n'est pas visé.
    Une course mélangée ne sert plus jamais aux lignes (lines._load_network) ; chaque cheval y garde sa propre performance."""
    ids = [r[0] for r in conn.execute("""WITH d AS (SELECT hist_id, place, COUNT(*) n FROM hist_results WHERE place>=1
                                                     GROUP BY hist_id, place HAVING n>=2)
                                         SELECT hist_id FROM d GROUP BY hist_id HAVING COUNT(*)>=2 OR MAX(n)>=3""")]
    for i in range(0, len(ids), 500):
        ch = ids[i:i + 500]
        conn.execute(f"UPDATE hist_races SET mixed=1 WHERE hist_id IN ({','.join('?' * len(ch))})", ch)
    return len(ids)


def fix_unplaced_zero(conn):
    """Ancienne lecture Zone-Turf : le rang « 0 » (non classé) était rangé « place 0 », donc trié avant le vainqueur dans le calcul des
    écarts : le non-classé prenait la marge du gagnant (0 L) et tous les classés étaient décalés. On remet les écarts à partir du
    vainqueur et le non-classé sans place ni écart."""
    ids = [r[0] for r in conn.execute("SELECT DISTINCT hist_id FROM hist_results WHERE place=0")]
    for i in range(0, len(ids), 500):
        ch = ids[i:i + 500]
        ph = ",".join("?" * len(ch))
        conn.execute(f"""UPDATE hist_results SET margin=ROUND(margin-(SELECT MIN(x.margin) FROM hist_results x
                         WHERE x.hist_id=hist_results.hist_id AND x.place>=1), 2)
                         WHERE hist_id IN ({ph}) AND place>=1 AND margin IS NOT NULL""", ch)
    n = conn.execute("UPDATE hist_results SET place=NULL, margin=NULL WHERE place=0").rowcount
    return {"courses": len(ids), "non_classes": n}


def reattach_mixed(conn):
    """Chaque cheval d'une course mélangée dont la VRAIE course est connue par ailleurs (même cheval, même distance, à un jour près,
    course propre) : sa ligne complète la vraie course puis quitte la course mélangée."""
    pairs = conn.execute("""SELECT m.hist_id mid, m.horse_key k, MIN(c.hist_id) cid
        FROM hist_results m JOIN hist_races hm ON hm.hist_id=m.hist_id AND hm.mixed=1
        JOIN hist_results c ON c.horse_key=m.horse_key AND c.hist_id<>m.hist_id
        JOIN hist_races hc ON hc.hist_id=c.hist_id AND COALESCE(hc.mixed,0)=0 AND hc.distance IS hm.distance
             AND hc.date BETWEEN date(hm.date,'-1 day') AND date(hm.date,'+1 day')
        GROUP BY m.hist_id, m.horse_key""").fetchall()
    for p in pairs:
        conn.execute("""UPDATE hist_results SET
               place=COALESCE(place,(SELECT o.place FROM hist_results o WHERE o.hist_id=? AND o.horse_key=?)),
               rk=COALESCE(rk,(SELECT o.rk FROM hist_results o WHERE o.hist_id=? AND o.horse_key=?)),
               weight=COALESCE(weight,(SELECT o.weight FROM hist_results o WHERE o.hist_id=? AND o.horse_key=?)),
               name=COALESCE(name,(SELECT o.name FROM hist_results o WHERE o.hist_id=? AND o.horse_key=?))
               WHERE hist_id=? AND horse_key=?""", (p["mid"], p["k"]) * 4 + (p["cid"], p["k"]))
        conn.execute("DELETE FROM hist_results WHERE hist_id=? AND horse_key=?", (p["mid"], p["k"]))
    return len(pairs)


def restore_own_races(conn):
    """Nos courses réglées (arrivée officielle complète) sont rangées à nouveau, par chevaux communs (db.store_hist) : celles qu'un
    libellé générique avait mélangées à d'autres retrouvent leur propre course ; les dates décalées (UTC) sont recalées."""
    n = 0
    for race in db.rows(conn, "SELECT * FROM races WHERE status='SETTLED' ORDER BY date"):
        runners = db.rows(conn, "SELECT * FROM runners WHERE race_id=? AND status='PARTANT'", (race["race_id"],))
        if any(r["finish_pos"] == 1 for r in runners):
            feedback._to_history(conn, race, runners); n += 1
    return n


def fix_mont_discipline(conn):
    """Ancienne lecture Zone-Turf : un hippodrome « Mont… » (Le Mont Saint Michel, Montauban, Mont de Marsan...) faisait classer la
    course en trot monté. En attendant la relecture des fiches, la discipline est rétablie d'après les AUTRES courses de ses chevaux,
    seulement quand le vote est net (trotteurs qui ne courent presque jamais au monté -> attelé ; galopeurs -> plat ou obstacle)."""
    import re
    from collections import Counter, defaultdict
    mont = re.compile(r"\bMONT")
    sus = [r for r in db.rows(conn, "SELECT hist_id, hippodrome FROM hist_races WHERE discipline='MONTE' AND COALESCE(mixed,0)=0")
           if mont.search(r["hippodrome"] or "")]
    if not sus:
        return 0
    disc = defaultdict(Counter)
    for k, d, hip in conn.execute("""SELECT r.horse_key, h.discipline, h.hippodrome FROM hist_results r JOIN hist_races h USING(hist_id)
                                     WHERE COALESCE(h.mixed,0)=0 AND h.discipline IS NOT NULL"""):
        if not mont.search(hip or ""):
            disc[k][d] += 1
    fixed = 0
    for s in sus:
        tot = Counter()
        for (k,) in conn.execute("SELECT horse_key FROM hist_results WHERE hist_id=?", (s["hist_id"],)):
            d = disc.get(k)
            n = sum(d.values()) if d else 0
            if n >= 2:
                for x, v in d.items():
                    tot[x] += v / n                      # chaque cheval pèse 1
        nh = sum(tot.values())
        if nh < 3:
            continue
        trot, gal = tot["ATTELE"] + tot["MONTE"], tot["PLAT"] + tot["OBSTACLE"]
        new = None
        if trot >= 0.8 * nh and tot["MONTE"] / trot <= 0.15:
            new = "ATTELE"
        elif gal >= 0.8 * nh:
            sh = tot["OBSTACLE"] / gal
            new = "OBSTACLE" if sh >= 0.7 else "PLAT" if sh <= 0.3 else None
        if new:
            conn.execute("UPDATE hist_races SET discipline=? WHERE hist_id=?", (new, s["hist_id"])); fixed += 1
    return fixed


def merge_duplicate_hist(conn):
    """Fusionne les doublons d'historique : MÊMES CHEVAUX (au moins 3, ou 60 % de la plus petite liste), même distance, à un jour
    près. Jamais d'après le seul libellé (plusieurs courses du même jour portent souvent le même nom générique). On garde la date la
    plus récente (l'ancienne lecture PMU en UTC datait certaines courses de la veille) et on complète les champs manquants."""
    size = {r[0]: r[1] for r in conn.execute("SELECT hist_id, COUNT(*) FROM hist_results GROUP BY hist_id")}
    info = {r["hist_id"]: r for r in db.rows(conn, "SELECT hist_id, date, hippodrome, discipline FROM hist_races WHERE COALESCE(mixed,0)=0")}
    pairs = conn.execute("""SELECT ra.hist_id a, rb.hist_id b, COUNT(*) common
        FROM hist_results ra JOIN hist_results rb ON rb.horse_key=ra.horse_key AND rb.hist_id>ra.hist_id
        JOIN hist_races a ON a.hist_id=ra.hist_id JOIN hist_races b ON b.hist_id=rb.hist_id
        WHERE COALESCE(a.mixed,0)=0 AND COALESCE(b.mixed,0)=0 AND a.distance IS b.distance
              AND b.date BETWEEN date(a.date,'-1 day') AND date(a.date,'+1 day')
        GROUP BY ra.hist_id, rb.hist_id""").fetchall()
    parent = {}

    def root(x):
        while parent.get(x, x) != x:
            x = parent[x]
        return x
    for a, b, common in pairs:
        if a in info and b in info and db._same_race(common, size.get(a, 0), size.get(b, 0)):
            ra, rb = root(a), root(b)
            if ra != rb:
                parent[rb] = ra
    groups = {}
    for x in parent:
        groups.setdefault(root(x), set()).add(x)
    merged = 0
    for g in groups.values():
        g |= {root(next(iter(g)))}
        keep = max(g, key=lambda h: (info[h]["date"], size.get(h, 0), h))
        for old in sorted(g - {keep}):
            for col in ("margin", "rk", "weight", "place", "name"):          # complète la course gardée avec ce que l'autre sait
                conn.execute(f"""UPDATE hist_results SET {col}=COALESCE({col}, (SELECT o.{col} FROM hist_results o
                                 WHERE o.hist_id=? AND o.horse_key=hist_results.horse_key)) WHERE hist_id=?""", (old, keep))
            conn.execute("""INSERT OR IGNORE INTO hist_results(hist_id,horse_key,place,code,weight,rk,margin,name)
                            SELECT ?, horse_key, place, code, weight, rk, margin, name FROM hist_results WHERE hist_id=?""", (keep, old))
            if info[keep]["discipline"] == "MONTE" and info[old]["discipline"] not in (None, "MONTE") \
                    and "MONT" in (info[keep]["hippodrome"] or ""):        # « Mont… » (hippodrome) lu comme du monté
                conn.execute("UPDATE hist_races SET discipline=? WHERE hist_id=?", (info[old]["discipline"], keep))
            conn.execute("UPDATE hist_races SET field_size=MAX(COALESCE(field_size,0),(SELECT COALESCE(field_size,0) FROM hist_races WHERE hist_id=?)) WHERE hist_id=?",
                         (old, keep))
            conn.execute("DELETE FROM hist_results WHERE hist_id=?", (old,))
            conn.execute("DELETE FROM hist_races WHERE hist_id=?", (old,))
            merged += 1
    conn.commit()
    return {"merged_duplicates": merged}


def recompute_metrics(conn):
    """Recalcule le bilan de chaque course réglée d'après le pronostic gardé, SANS les non-partants (avant : un non-partant pouvait
    rester n°1 du pronostic, compter comme perdant et fausser le bilan)."""
    n = 0
    for race in db.rows(conn, """SELECT * FROM races r WHERE status='SETTLED'
                                 AND EXISTS (SELECT 1 FROM predictions p WHERE p.race_id=r.race_id)"""):
        runners = db.rows(conn, "SELECT * FROM runners WHERE race_id=? AND status='PARTANT'", (race["race_id"],))
        by_num = {r["num"]: r for r in runners}
        preds = feedback.partant_preds(db.rows(conn, "SELECT * FROM predictions WHERE race_id=?", (race["race_id"],)), by_num)
        win = [r for r in runners if r["finish_pos"] == 1]
        if len(preds) < 3 or not win or win[0]["num"] not in preds:
            conn.execute("DELETE FROM race_metrics WHERE race_id=?", (race["race_id"],))
            continue
        db.upsert(conn, "race_metrics", feedback.metric_row(race, runners, preds)); n += 1
    conn.commit()
    return {"bilans_recalcules": n}


def repair_hist(conn):
    """Réparation complète de l'historique (une fois) : courses mélangées marquées et exclues des lignes, chevaux rattachés à leur
    vraie course quand on la connaît, nos courses réglées rangées à nouveau, doublons fusionnés par chevaux communs, rangs « 0 »
    corrigés ; toutes les fiches Zone-Turf seront relues avec la lecture corrigée (nom du prix, discipline) au fil des courses."""
    import time as _t
    t0 = _t.time()
    out = {"non_classes": fix_unplaced_zero(conn), "melangees": flag_mixed(conn)}
    out["rattaches_1"] = reattach_mixed(conn)
    out["nos_courses"] = restore_own_races(conn)
    out["rattaches_2"] = reattach_mixed(conn)
    out.update(merge_duplicate_hist(conn))
    out["discipline_mont_corrigee"] = fix_mont_discipline(conn)
    conn.execute("DELETE FROM hist_races WHERE NOT EXISTS (SELECT 1 FROM hist_results r WHERE r.hist_id=hist_races.hist_id)")
    if conn.execute("SELECT 1 FROM sqlite_master WHERE name='zt_horses'").fetchone():
        out["fiches_a_relire"] = conn.execute("UPDATE zt_horses SET fetched_at='2000-01-01'").rowcount
    out["melangees_restantes"] = conn.execute("SELECT COUNT(*) FROM hist_races WHERE mixed=1").fetchone()[0]
    out["lignes_en_quarantaine"] = conn.execute(
        "SELECT COUNT(*) FROM hist_results WHERE hist_id IN (SELECT hist_id FROM hist_races WHERE mixed=1)").fetchone()[0]
    conn.commit()
    out["secondes"] = round(_t.time() - t0, 1)
    return out


def reset_learning(conn):
    """Efface tout ce qui a été appris/évalué (pronostics, post-mortem, métriques, poids, modèles) pour repartir propre."""
    for t in ("predictions", "post_mortem", "race_metrics", "model_state"):
        conn.execute(f"DELETE FROM {t}")
    conn.commit()
    for f in pathlib.Path(engine.MODEL_DIR).glob("*.pkl.gz"):
        f.unlink()
    engine._cache.clear()
