"""Monde synthétique (capacités cachées connues) pour tester/démontrer sans réseau."""
from __future__ import annotations
import random, math, datetime as dt
from . import db, config, feedback, engine

JOCKEYS = [f"JOCKEY{i}" for i in range(14)]
TRAINERS = [f"ENTR{i}" for i in range(10)]
HIPPOS = ["VINCENNES", "LONGCHAMP", "CHANTILLY", "ENGHIEN"]


def _music(places, letter):
    return "".join((str(p) if p <= 9 else "0") + letter for p in places[:6]) if places else ""


def simulate(conn, disc="PLAT", days=60, races_per_day=8, field=10, seed=1, start="2025-01-01",
             predict_from=20, reunion=1, learn=True, verbose=False):
    rnd = random.Random(seed)
    trot = disc in ("ATTELE", "MONTE")
    letter = {"PLAT": "p", "ATTELE": "a", "MONTE": "m", "OBSTACLE": "h"}[disc]
    horses = [{"name": f"CHEVAL{disc[:2]}{i}", "ab": rnd.gauss(0, 1), "age": rnd.randint(3, 9),
               "hist": []} for i in range(140)]
    jock = {j: rnd.gauss(0, 0.3) for j in JOCKEYS}
    d0 = dt.date.fromisoformat(start)
    ranks, done = [], 0
    for day in range(days):
        date = (d0 + dt.timedelta(days=day)).isoformat()
        for c in range(1, races_per_day + 1):
            rid = f"{date.replace('-', '')}_R{reunion}_C{c}"
            dist = rnd.choice([1200, 1600, 2000, 2400]) if not trot else rnd.choice([2100, 2700, 2850])
            hippo = rnd.choice(HIPPOS)
            name = f"PRIX {rid}"
            gs = rnd.choice([0.1, 0.3, 0.6, 0.9])
            conn.execute("INSERT OR REPLACE INTO races(race_id,date,reunion,course,hippodrome,name,discipline,distance,"
                         "going,going_score,start_mode,nb_runners,conditions) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                         (rid, date, reunion, c, hippo, name, disc, dist, "BON", gs, "VOLTE", field, ""))
            lot = rnd.sample(horses, field)
            perfs = {}
            for i, h in enumerate(lot, 1):
                jk, tr = rnd.choice(JOCKEYS), rnd.choice(TRAINERS)
                w = round(rnd.uniform(54, 62), 1)
                perf = h["ab"] + jock[jk] + rnd.gauss(0, 0.9) - (0.06 * (w - 58) if not trot else 0)
                extra = rnd.choice([0, 0, 0, 25, 50]) if trot else 0
                perf -= extra * 0.004
                perfs[i] = (h, jk, tr, w, perf, extra)
                mk = h["ab"] * 0.7 + rnd.gauss(0, 0.5)
                places = [x["place"] for x in h["hist"][::-1] if x["place"]]
                conn.execute("INSERT INTO runners(race_id,num,horse_key,name,age,sex,jockey,trainer,music,nb_races,"
                             "nb_wins,nb_places,earnings,handicap_value,weight,draw,extra_dist,shoes,odds,status) "
                             "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                             (rid, i, config.horse_key(h["name"]), h["name"], h["age"], "M", jk, tr,
                              _music(places, letter), len(h["hist"]), sum(1 for p in places if p == 1),
                              sum(1 for p in places if p <= 3), 20000 + 8000 * max(h["ab"], -1) * len(h["hist"]),
                              60 + 4 * h["ab"] + rnd.gauss(0, 2), w, i, extra, rnd.choice(["FERRE", "FERRE", "D4"]) if disc == "ATTELE" else "FERRE",
                              None, "PARTANT"))
                perfs[i] = perfs[i] + (mk,)
            # cotes de marché (bruitées)
            mk = {i: math.exp(v[5]) for i, v in perfs.items()}
            s = sum(mk.values())
            for i in perfs:
                conn.execute("UPDATE runners SET odds=? WHERE race_id=? AND num=?",
                             (round(max(1.5, 0.85 * s / mk[i]), 1), rid, i))
            conn.commit()
            if day >= predict_from:
                res = engine.analyse_race(conn, rid, store=True, use_gbm=True)
            order = sorted(perfs, key=lambda i: -perfs[i][4])
            best = perfs[order[0]][4]
            hid = f"{date}|{hippo}|{dist}|{name}"
            conn.execute("INSERT OR IGNORE INTO hist_races(hist_id,date,hippodrome,name,discipline,distance,going,track_type,field_size,prize) VALUES(?,?,?,?,?,?,?,?,?,?)",
                         (hid, date, hippo, name, disc, dist, "BON", "HERBE", field, 0))
            for pos, i in enumerate(order, 1):
                h, jk, tr, w, perf, extra, _ = perfs[i]
                rk = 78 - 1.6 * perf + 0.0003 * (dist - 2400) + rnd.gauss(0, 0.15) if trot else None
                margin = None if trot else round(max(0.0, (best - perf) * 4.0 + (w - 58) * 0.0), 2)
                conn.execute("UPDATE runners SET finish_pos=?, finish_code='OK', rk_ms=? WHERE race_id=? AND num=?",
                             (pos, int(rk * 1000) if rk else None, rid, i))
                conn.execute("INSERT OR IGNORE INTO hist_results(hist_id,horse_key,place,code,weight,rk,margin) VALUES(?,?,?,?,?,?,?)",
                             (hid, config.horse_key(h["name"]), pos, "OK", w, rk, margin))
                h["hist"].append({"place": pos})
            conn.commit()
            summ = feedback.settle_race(conn, rid)
            if day >= predict_from and summ and summ.get("scored"):
                ranks.append(summ["winner_rank"]); done += 1
    return ranks
