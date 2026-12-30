import json, pathlib, sys, statistics
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import pytest
from turf import db, music, synthetic, lines, training, engine, feedback, export
from turf import config, features, reprise
from turf.config import horse_key
from turf.collect import pmu

FX = pathlib.Path(__file__).parent / "fixtures"


@pytest.fixture(autouse=True)
def apprentissage_ouvert(monkeypatch):
    """Les anciens tests vérifient la mécanique d'apprentissage (utile sur une branche d'essai). La production est figée :
    voir les tests « gel » en fin de fichier, qui remettent le réglage réel."""
    from turf import config
    monkeypatch.setattr(config, "APPRENTISSAGE_AUTO", True)


@pytest.fixture()
def conn(tmp_path, monkeypatch):
    monkeypatch.setattr(engine, "MODEL_DIR", tmp_path / "models")
    monkeypatch.setattr(training, "MODEL_DIR", tmp_path / "models")
    return db.connect(tmp_path / "t.sqlite")


def test_music():
    it = music.parse("1a2aDa0a(24)3a")
    assert [i["place"] for i in it] == [1, 2, None, 10, 3]
    assert it[2]["fault"] == "DQ"
    assert music.fault_rate(it) == pytest.approx(0.2)
    assert music.form(it) > music.form(music.parse("0a0aDa"))


def test_margin_parser():
    assert pmu.parse_margin("1 L 1/2") == 1.5 and pmu.parse_margin("3/4") == .75
    assert pmu.parse_margin("Tête") == .2 and pmu.parse_margin("ALL") is None
    assert pmu._rk_seconds(74500) == 74.5 and pmu._rk_seconds("1'14\"5") == pytest.approx(74.5)
    assert pmu._kg(580) == 58.0 and pmu._kg(56.5) == 56.5


def test_pmu_parsers():
    races = pmu.parse_programme(json.loads((FX / "programme.json").read_text()), "2026-12-05")
    assert [r["discipline"] for r in races] == ["ATTELE", "OBSTACLE"]
    a = races[0]
    assert a["race_id"] == "20261205_R1_C3" and a["start_mode"] == "AUTOSTART" and a["corde"] == "GAUCHE"
    assert races[1]["going_score"] == 0.75
    rn = pmu.parse_participants(json.loads((FX / "participants.json").read_text()), a)
    assert len(rn) == 4 and rn[0]["horse_key"] == "ETOILEDUNORD" and rn[0]["shoes"] == "D4"
    assert rn[0]["extra_dist"] == 25 and rn[0]["finish_pos"] == 2 and rn[0]["earnings"] == 125000.0
    assert rn[2]["finish_code"] == "DQ" and rn[3]["status"] == "NON_PARTANT"
    hist = pmu.parse_perf(json.loads((FX / "perf.json").read_text()), "PLAT")
    hr, res = hist[0]
    m = {x["horse_key"]: x for x in res}
    assert m["CHEVALBETA"]["margin"] == 1.5 and m["CHEVALGAMMA"]["margin"] == pytest.approx(1.7)
    assert m["CHEVALDELTA"]["code"] == "DQ" and m["CHEVALALPHA"]["weight"] == 58.0


def _mk_race(conn, rid, disc, dist, date="2026-06-01"):
    conn.execute("INSERT INTO races(race_id,date,hippodrome,name,discipline,distance) VALUES(?,?,?,?,?,?)",
                 (rid, date, "X", rid, disc, dist))


def _hist(conn, hid, date, disc, dist, rows):
    conn.execute("INSERT INTO hist_races(hist_id,date,hippodrome,name,discipline,distance,field_size) VALUES(?,?,?,?,?,?,?)",
                 (hid, date, "X", hid, disc, dist, len(rows)))
    for k, place, w, rk, mg in rows:
        conn.execute("INSERT INTO hist_results(hist_id,horse_key,place,code,weight,rk,margin) VALUES(?,?,?,?,?,?,?)", (hid, k, place, "OK", w, rk, mg))


def test_lines_weight_adjustment_plat(conn):
    # A a battu B de 2 L, A portait 60, B 56 ; aujourd'hui A 56 / B 60 => l'avantage de A grandit.
    _hist(conn, "h1", "2026-05-01", "PLAT", 1600, [("A", 1, 60, None, 0.0), ("B", 2, 56, None, 2.0)])
    race = {"race_id": "r", "date": "2026-06-01", "discipline": "PLAT", "distance": 1600}
    rn = [{"num": 1, "horse_key": "A", "name": "A", "weight": 56}, {"num": 2, "horse_key": "B", "name": "B", "weight": 60}]
    res = lines.compute_lines(conn, race, rn)
    kgl = lines.kg_per_length(1600)
    assert res["direct"][0]["edge_today"] == pytest.approx(2 + (4 - (-4)) / kgl, abs=0.01)
    assert res["ratings"][1]["rating"] > res["ratings"][2]["rating"]
    # sans changement de poids l'écart reste 2 L
    rn[0]["weight"], rn[1]["weight"] = 60, 56
    assert lines.compute_lines(conn, race, rn)["direct"][0]["edge_today"] == pytest.approx(2.0)


def test_lines_indirect_and_trot(conn):
    # A > C et C > B (jamais A vs B) => rating(A) > rating(B)
    _hist(conn, "h1", "2026-04-01", "ATTELE", 2700, [("A", 1, None, 73.0, None), ("C", 2, None, 74.0, None), ("Z", 3, None, 75.5, None)])
    _hist(conn, "h2", "2026-04-15", "ATTELE", 2700, [("C", 1, None, 73.5, None), ("B", 2, None, 75.0, None), ("Y", 3, None, 76.5, None)])
    race = {"race_id": "r", "date": "2026-06-01", "discipline": "ATTELE", "distance": 2700}
    rn = [{"num": 1, "horse_key": "A", "name": "A", "extra_dist": 0}, {"num": 2, "horse_key": "B", "name": "B", "extra_dist": 0}]
    res = lines.compute_lines(conn, race, rn)
    assert not res["direct"] and res["ratings"][1]["rating"] > res["ratings"][2]["rating"]
    # direct trot avec recul : A (73.0) vs B (74.0) sur 2700 m, A recule de 50 m
    _hist(conn, "h3", "2026-05-10", "ATTELE", 2700, [("A", 1, None, 73.0, None), ("B", 2, None, 74.0, None)])
    rn[0]["extra_dist"] = 50
    d = lines.compute_lines(conn, race, rn)["direct"][0]
    # le recul de 50 m fait basculer l'avantage : B devient favori sur A de 0.95 s
    assert d["a"] == 2 and d["edge_today"] == pytest.approx(0.95, abs=1e-6)


def test_distance_yield_trot(conn):
    # course passée sur 2100 m, course du jour 2700 m : les deux rk sont majorés de façon identique
    _hist(conn, "h1", "2026-05-01", "ATTELE", 2100, [("A", 1, None, 72.0, None), ("B", 2, None, 73.0, None)])
    race = {"race_id": "r", "date": "2026-06-01", "discipline": "ATTELE", "distance": 2700}
    rn = [{"num": 1, "horse_key": "A", "name": "A", "extra_dist": 0}, {"num": 2, "horse_key": "B", "name": "B", "extra_dist": 0}]
    assert lines.compute_lines(conn, race, rn)["direct"][0]["edge_today"] == pytest.approx(2.7, abs=1e-6)


@pytest.mark.parametrize("disc", ["PLAT", "ATTELE", "MONTE", "OBSTACLE"])
def test_pipeline_learns(conn, disc):
    ranks = synthetic.simulate(conn, disc, days=30, races_per_day=6, predict_from=12)
    assert statistics.mean(ranks) < 4.2            # hasard = 5.5
    assert db.get_state(conn, disc, "n_updates", 0) > 0
    assert conn.execute("SELECT COUNT(*) FROM post_mortem").fetchone()[0] >= 0


def test_gbm_trains_and_predicts(conn):
    synthetic.simulate(conn, "PLAT", days=45, races_per_day=6, predict_from=100)
    info = training.train(conn, "PLAT")
    assert info["trained"] and 0 <= info["alpha"] <= 0.75
    rid = conn.execute("SELECT race_id FROM races ORDER BY date DESC LIMIT 1").fetchone()[0]
    res = engine.analyse_race(conn, rid, store=False)
    assert abs(sum(r["p_win"] for r in res["runners"]) - 1) < 1e-6
    assert all(r["gbm_p"] is not None for r in res["runners"])


def test_feedback_excuses_bad_luck(conn):
    synthetic.simulate(conn, "PLAT", days=14, races_per_day=4, predict_from=5)
    rid = conn.execute("SELECT race_id FROM races WHERE status='SETTLED' ORDER BY date DESC LIMIT 1").fetchone()[0]
    order = [r[0] for r in conn.execute("SELECT num FROM predictions WHERE race_id=? ORDER BY rank", (rid,))]
    fav, others = order[0], order[1:]
    for pos, num in enumerate(others, 1):                  # le favori « enfermé » termine dernier
        conn.execute("UPDATE runners SET finish_pos=?, finish_code='OK' WHERE race_id=? AND num=?", (pos, rid, num))
    conn.execute("UPDATE runners SET finish_pos=?, comment='Enfermé en fond de peloton' WHERE race_id=? AND num=?",
                 (len(order), rid, fav))
    s = feedback.settle_race(conn, rid)
    pm = conn.execute("SELECT tags FROM post_mortem WHERE race_id=? AND num=?", (rid, fav)).fetchone()
    assert pm and "MALCHANCE" in pm[0] and s["excused"] >= 1


def test_weather_and_sources(conn, monkeypatch):
    from turf.collect import weather, sources
    js = {"daily": {"time": ["2026-06-01", "2026-06-02", "2026-06-03", "2026-06-04"],
                    "precipitation_sum": [10, 5, None, 2], "temperature_2m_max": [18, 20, 21, 22],
                    "wind_speed_10m_max": [10, 12, 8, 15]}}
    w = weather.parse_weather(js, "2026-06-04")
    assert w["rain_3d"] == 17 and w["rain_day"] == 2 and w["wind_max"] == 15
    assert weather.parse_weather(js, "2030-01-01") is None
    assert weather.estimate_going_score(17, "HERBE") == 0.88 and weather.estimate_going_score(17, "PSF") is None
    # enrichissement : terrain estimé seulement s'il manque
    _mk_race(conn, "r1", "PLAT", 1600, "2026-06-04"); _mk_race(conn, "r2", "PLAT", 1600, "2026-06-04")
    conn.execute("UPDATE races SET hippodrome='LONGCHAMP', track_type='HERBE'"); conn.execute("UPDATE races SET going_score=0.3 WHERE race_id='r2'")
    monkeypatch.setattr(weather, "fetch", lambda h, d: w)
    assert weather.enrich_day(conn, "2026-06-04") == 2
    gs = dict(conn.execute("SELECT race_id, going_score FROM races").fetchall())
    assert gs == {"r1": 0.88, "r2": 0.3}
    # une source en échec ne bloque pas les autres
    monkeypatch.setattr(sources, "SOURCES", [("pmu", lambda *a: 1 / 0), ("meteo", lambda *a: {"ok": 1})])
    rep = sources.collect_all(conn, "2026-06-04")
    assert "error" in rep["pmu"] and rep["meteo"] == {"ok": 1}


def test_collect_results_creates_missing_race(conn, monkeypatch):
    """Régression : une course jamais collectée le matin doit quand même être enregistrée et réglée le soir."""
    prog, part = json.loads((FX / "programme.json").read_text()), json.loads((FX / "participants.json").read_text())
    monkeypatch.setattr(pmu, "get_json", lambda path: part if path.endswith("/participants") else prog)
    out = pmu.collect_results(conn, "2026-12-05")
    assert len(out) == 1
    assert conn.execute("SELECT status FROM races WHERE race_id='20261205_R1_C3'").fetchone()[0] == "SETTLED"
    assert conn.execute("SELECT COUNT(*) FROM hist_results").fetchone()[0] >= 2


def test_evening_publishes_tomorrow(conn, monkeypatch, tmp_path):
    """21h : pronostics de DEMAIN (sans cotes ni historique) publiés ; les arrivées du jour réglées avant."""
    from turf import cli, config
    from turf.collect import sources
    synthetic.simulate(conn, "PLAT", days=10, races_per_day=3, predict_from=100, start="2026-11-20")
    conn.commit()
    def fake_collect(c, date, history=True):
        c.execute("INSERT OR REPLACE INTO races(race_id,date,reunion,course,hippodrome,name,discipline,distance,status) "
                  "VALUES('T_R1_C1',?,1,1,'VINCENNES','PRIX DEMAIN','ATTELE',2700,'SCHEDULED')", (date,))
        for n in range(1, 7):
            c.execute("INSERT OR REPLACE INTO runners(race_id,num,horse_key,name,status) VALUES('T_R1_C1',?,?,?,'PARTANT')", (n, f"H{n}", f"H{n}"))
        c.commit(); return {"fake": True}
    monkeypatch.setattr(sources, "collect_all", fake_collect)
    monkeypatch.setattr(pmu, "collect_results", lambda c, d: [])
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "t.sqlite")
    monkeypatch.setattr(config, "EXPORT_DIR", tmp_path / "out")
    cli.main(["evening", "--date", "2026-12-06"])
    idx = json.loads((tmp_path / "out" / "index.json").read_text())
    assert idx["date"] == "2026-12-07" and [r["race_id"] for r in idx["races"]] == ["T_R1_C1"]
    race = json.loads((tmp_path / "out" / "races" / "T_R1_C1.json").read_text())
    assert abs(sum(r["p_win"] for r in race["runners"]) - 1) < 1e-6


def test_replay_learns_from_unpredicted_history(conn):
    from turf import replay, report
    synthetic.simulate(conn, "PLAT", days=25, races_per_day=5, predict_from=999)   # courses courues, jamais pronostiquées
    assert conn.execute("SELECT COUNT(*) FROM predictions").fetchone()[0] == 0
    out = replay.replay(conn)
    assert out["replayed"] >= 100 and db.get_state(conn, "PLAT", "n_updates", 0) >= 100
    # aucune fuite : toute prédiction rejouée n'utilise que des données antérieures à la course (cotes masquées)
    assert conn.execute("SELECT COUNT(*) FROM race_metrics").fetchone()[0] == out["replayed"]
    rep = report.build(conn)["disciplines"]["PLAT"]
    assert rep["races_scored"] == out["replayed"] and rep["corrections"]


def test_guard_reverts_harmful_learning(conn):
    import numpy as np
    from turf.disciplines import SPECS
    names = engine.feature_names("PLAT")
    db.set_state(conn, "PLAT", "weights", {k: -v for k, v in SPECS["PLAT"]["weights"].items()})   # apprentissage « cassé »
    for i in range(100):
        rid = f"g{i}"
        conn.execute("INSERT INTO races(race_id,date,hippodrome,name,discipline,distance,status) VALUES(?,?,?,?,?,?,?)",
                     (rid, f"2026-01-{1 + i % 28:02d}", "X", rid, "PLAT", 1600, "SETTLED"))
        conn.execute("INSERT INTO race_metrics VALUES(?,?,?,?,?,?,?,?)", (rid, f"2026-01-{1 + i % 28:02d}", "PLAT", 5, .1, 0, 2.0, ""))
        for n in range(1, 7):
            win = n == 1
            z = {f: (1.0 if (f == "form" and win) else 0.0) for f in names}
            conn.execute("INSERT INTO runners(race_id,num,horse_key,name,status,finish_pos) VALUES(?,?,?,?,?,?)", (rid, n, f"H{n}", f"H{n}", "PARTANT", n))
            conn.execute("INSERT INTO predictions(race_id,num,heur_score,z_json) VALUES(?,?,?,?)", (rid, n, -1.0 if win else 0.0, json.dumps(z)))
    res = feedback.guard_weights(conn, "PLAT")
    assert res["checked"] and res["reverted"] and db.get_state(conn, "PLAT", "weights") == {}
    assert db.get_state(conn, "GLOBAL", "events")[-1]["type"] == "ROLLBACK"


def test_pmu_dates_use_paris_time():
    # minuit à Paris = 23h UTC la veille (hiver) ou 22h UTC (été) : la course doit être datée du jour LOCAL
    assert pmu._date_iso(1796166000000) == "2026-12-02"       # 2026-12-01T23:00Z
    assert pmu._date_iso(1782943200000) == "2026-07-02"       # 2026-07-01T22:00Z
    assert pmu._date_iso(None) is None


def test_repair_redates_our_race_and_separates_mixed_races(conn):
    """Réparation : notre course réglée datée la veille (bug UTC) est recalée ; une course « mélangée » (deux courses sous le même
    libellé générique) est mise en quarantaine, et chaque cheval rejoint sa vraie course quand on la connaît."""
    from turf import maintenance
    conn.execute("INSERT INTO races(race_id,date,hippodrome,name,discipline,distance,status) VALUES('r','2026-10-21','VINCENNES','PRIX X','ATTELE',2700,'SETTLED')")
    for i, k in enumerate("ABCD"):
        conn.execute("INSERT INTO runners(race_id,num,horse_key,name,status,finish_pos) VALUES('r',?,?,?,'PARTANT',?)", (i + 1, k, k, i + 1))
    _hist(conn, "2026-10-20|VINCENNES|2700|PRIX X", "2026-10-20", "ATTELE", 2700, [("A", 1, None, 73.0, None), ("B", 2, None, 74.0, None)])
    # « GRANDE PISTE » : deux courses du même jour rangées ensemble (deux gagnants, deux 2es)
    _hist(conn, "2026-10-21|VINCENNES|2850|GRANDE PISTE", "2026-10-21", "ATTELE", 2850,
          [("E", 1, None, 72.0, None), ("F", 2, None, 72.5, None), ("G", 1, None, 73.0, None), ("H", 2, None, 73.2, None)])
    _hist(conn, "2026-10-21|VINCENNES|2850|PRIX Y", "2026-10-21", "ATTELE", 2850, [("G", 1, None, None, None), ("H", 2, None, None, None), ("I", 3, None, 73.9, None)])
    out = maintenance.repair_hist(conn)
    assert out["melangees"] == 1
    ids = {r[0]: r[1] for r in conn.execute("SELECT hist_id, date FROM hist_races")}
    assert ids.get("2026-10-20|VINCENNES|2700|PRIX X") == "2026-10-21"          # même course, recalée au bon jour (pas de doublon)
    assert sum(1 for h in ids if "|2700|" in h) == 1
    assert conn.execute("SELECT COUNT(*) FROM hist_results WHERE hist_id='2026-10-20|VINCENNES|2700|PRIX X'").fetchone()[0] == 4
    # G et H ont rejoint leur vraie course (rk repris), E et F restent en quarantaine : jamais de lignes
    assert conn.execute("SELECT rk FROM hist_results WHERE hist_id='2026-10-21|VINCENNES|2850|PRIX Y' AND horse_key='G'").fetchone()[0] == 73.0
    assert {r[0] for r in conn.execute("SELECT horse_key FROM hist_results WHERE hist_id='2026-10-21|VINCENNES|2850|GRANDE PISTE'")} == {"E", "F"}
    race = {"race_id": "t", "date": "2026-11-01", "discipline": "ATTELE", "distance": 2850}
    rn = [{"num": 1, "horse_key": "E", "name": "E"}, {"num": 2, "horse_key": "F", "name": "F"}]
    assert lines.compute_lines(conn, race, rn)["pairs"] == []


def test_store_hist_never_mixes_two_races_with_the_same_label(conn):
    """Deux courses différentes du même jour, même hippodrome, même distance et même libellé (« HANDICAP ») : jamais mélangées."""
    hr = {"hist_id": "2026-11-02|HK-SHA TIN|1200|HANDICAP", "date": "2026-11-02", "hippodrome": "HK-SHA TIN", "name": "HANDICAP",
          "discipline": "PLAT", "distance": 1200, "going": None, "track_type": None, "field_size": 12, "prize": None}
    row = lambda k, p: {"horse_key": k, "name": k, "place": p, "code": "OK", "weight": None, "rk": None, "margin": None}
    h1, a1 = db.store_hist(conn, hr, [row("A", 1), row("B", 2), row("C", 3)])
    h2, a2 = db.store_hist(conn, hr, [row("D", 1), row("E", 2), row("F", 3)])
    assert h1 == hr["hist_id"] and h2 == hr["hist_id"] + "#2" and a1 == a2 == 3
    # la même course relue ailleurs (autre libellé, datée la veille) : complétée, pas recréée
    h3, a3 = db.store_hist(conn, {**hr, "hist_id": "2026-11-01|SHA TIN|1200|PRIX X", "date": "2026-11-01"}, [row("A", 1), row("B", 2), row("C", 3), row("G", 4)])
    assert h3 == h1 and a3 == 1 and conn.execute("SELECT COUNT(*) FROM hist_races").fetchone()[0] == 2


def test_zoneturf_presentation_gives_the_real_prize_name():
    """Le type de course (« Grande piste », « Handicap divisé ») n'est plus pris pour le nom ; un hippodrome « Mont… » n'est pas du monté."""
    from turf.collect import zoneturf
    sp = lambda t: [p.strip() for p in t.split(" - ")]
    assert zoneturf.parse_presentation(sp("06/12/2026 - Vincennes - 2850 m - Grande piste - 17 000€ - Finale du Grand National des Amateurs - Attelé - Corde à gauche - 16 partants")) \
        == ("ATTELE", "Finale du Grand National des Amateurs", 17000)
    assert zoneturf.parse_presentation(sp("02/12/2026 - Deauville - 1900 m - Handicap Divisé - 21 100€ - Prix de la Halle Au Beurre - Plat - Corde à droite - PSF - 13 partants")) \
        == ("PLAT", "Prix de la Halle Au Beurre", 21100)
    assert zoneturf.parse_presentation(sp("05/01/2025 - Cagnes Sur Mer - 4600 m - 154 000€ - Grand Prix de la Ville de Nice - Bernard Secly - Steeple Chase - Corde à gauche - 9 partants")) \
        == ("OBSTACLE", "Grand Prix de la Ville de Nice - Bernard Secly", 154000)
    assert zoneturf.parse_presentation(sp("20/09/2026 - Le Mont Saint Michel - 2675 m - 6 000€ - Prix de Pontorson - Attelé - Corde à droite - 15 partants"))[0] == "ATTELE"
    assert zoneturf.parse_presentation(sp("20/09/2026 - Montauban - 2700 m - 7 000€ - Prix du Tarn - Monté - Corde à gauche - 12 partants"))[0] == "MONTE"


def test_zoneturf_unplaced_zero_is_not_a_place():
    """Rang « 0 » (non classé) : sans place ni écart ; les écarts partent du vainqueur (avant : le non-classé prenait 0 L)."""
    from turf.collect import zoneturf
    html = """<div class="course"><div class="title"><strong>Pau 01/12/2026</strong> - 2400 m</div>
      <p class="visible-smallDevice">01/12/2026 - Pau - 2400 m - 20 000€ - Prix Z - Plat - Corde à droite - 4 partants</p>
      <table><tr><th>Rang</th><th>Cheval</th><th>Poids</th><th>Ecart</th></tr>
      <tr><td>1</td><td><a>Alpha</a></td><td>58</td><td></td></tr><tr><td>2</td><td><a>Beta</a></td><td>57</td><td>1 L</td></tr>
      <tr><td>0</td><td><a>Gamma</a></td><td>56</td><td></td></tr><tr><td>A</td><td><a>Delta</a></td><td>55</td><td></td></tr></table></div>"""
    (hr, rows), = zoneturf.parse_horse(html)
    k = {r["horse_key"]: r for r in rows}
    assert hr["name"] == "PRIX Z" and k["ALPHA"]["margin"] == 0 and k["BETA"]["margin"] == 1.0
    assert k["GAMMA"]["place"] is None and k["GAMMA"]["code"] == "OK" and k["GAMMA"]["margin"] is None
    assert k["DELTA"]["code"] == "ARRET"


def test_kept_prediction_is_the_last_shown_before_start_without_non_runners(conn, tmp_path):
    """Mémoire/bilan/apprentissage : la DERNIÈRE version publiée avant le départ (relevé de cotes compris), sans les non-partants ;
    rien n'est réécrit après le départ."""
    import datetime as _dt
    from turf import maintenance
    synthetic.simulate(conn, "PLAT", days=3, races_per_day=1, predict_from=999, start="2026-11-01")
    rid, date = conn.execute("SELECT race_id, date FROM races ORDER BY date DESC LIMIT 1").fetchone()
    soon = int((_dt.datetime.now(_dt.timezone.utc).timestamp() + 3600) * 1000)
    conn.execute("UPDATE races SET status='SCHEDULED', start_ts=?, odds_at='2026-11-03T10:44:00+00:00' WHERE race_id=?", (soon, rid))
    fin = dict(conn.execute("SELECT num, finish_pos FROM runners WHERE race_id=?", (rid,)).fetchall())
    conn.execute("UPDATE runners SET finish_pos=NULL WHERE race_id=?", (rid,))
    conn.execute("DELETE FROM predictions WHERE race_id=?", (rid,))
    export.export_day(conn, date, out=tmp_path, predict=False)              # relevé de cotes avant le départ : gardé
    top = conn.execute("SELECT num FROM predictions WHERE race_id=? AND rank=1", (rid,)).fetchone()[0]
    assert json.loads((tmp_path / "races" / f"{rid}.json").read_text())["odds_at"] == "2026-11-03T10:44:00+00:00"
    conn.execute("UPDATE runners SET status='NON_PARTANT' WHERE race_id=? AND num=?", (rid, top))
    export.export_day(conn, date, out=tmp_path, predict=False)
    nums = {r[0] for r in conn.execute("SELECT num FROM predictions WHERE race_id=?", (rid,))}
    assert top not in nums and conn.execute("SELECT MIN(rank) FROM predictions WHERE race_id=?", (rid,)).fetchone()[0] == 1
    # un non-partant resté dans un pronostic plus ancien n'est jamais compté (ni n°1, ni perdant)
    preds = [{"num": 98, "rank": 1, "p_win": .5, "role": None}, {"num": 99, "rank": 2, "p_win": .2, "role": None}]
    assert feedback.partant_preds(preds, {99: {}}) == {99: {"num": 99, "rank": 1, "p_win": .2, "role": None}}
    for num, pos in fin.items():
        conn.execute("UPDATE runners SET finish_pos=? WHERE race_id=? AND num=?", (pos if num != top else None, rid, num))
    if not conn.execute("SELECT 1 FROM runners WHERE race_id=? AND finish_pos=1 AND status='PARTANT'", (rid,)).fetchone():
        conn.execute("UPDATE runners SET finish_pos=finish_pos-1 WHERE race_id=? AND finish_pos IS NOT NULL", (rid,))
    feedback.settle_race(conn, rid)
    m = conn.execute("SELECT winner_rank FROM race_metrics WHERE race_id=?", (rid,)).fetchone()
    pr = {r[0]: r[1] for r in conn.execute("SELECT num, rank FROM predictions WHERE race_id=?", (rid,))}
    win = conn.execute("SELECT num FROM runners WHERE race_id=? AND finish_pos=1", (rid,)).fetchone()[0]
    assert m[0] == sorted(pr, key=pr.get).index(win) + 1
    assert maintenance.recompute_metrics(conn)["bilans_recalcules"] >= 1
    export.export_memory(conn, tmp_path)
    mem = json.loads((tmp_path / "memory" / f"{date}.json").read_text())["races"][0]
    assert top not in [p["num"] for p in mem["picks"]] and [p["rank"] for p in mem["picks"]] == [1, 2, 3]
    # après le départ : plus aucune réécriture
    before = conn.execute("SELECT MAX(created_at) FROM predictions WHERE race_id=?", (rid,)).fetchone()[0]
    conn.execute("UPDATE races SET status='SCHEDULED', start_ts=? WHERE race_id=?", (soon - 2 * 3600 * 1000, rid))
    export.export_day(conn, date, out=tmp_path, predict=True)
    assert conn.execute("SELECT MAX(created_at) FROM predictions WHERE race_id=?", (rid,)).fetchone()[0] == before


def test_leak_detector_flags_a_leaky_feature(conn):
    from turf import report
    names = engine.feature_names("PLAT")
    for i in range(120):
        rid = f"L{i}"
        conn.execute("INSERT INTO races(race_id,date,hippodrome,name,discipline,distance,status) VALUES(?,?,?,?,?,?,?)", (rid, "2026-01-01", "X", rid, "PLAT", 1600, "SETTLED"))
        conn.execute("INSERT INTO race_metrics VALUES(?,?,?,?,?,?,?,?)", (rid, "2026-01-01", "PLAT", 1, .2, 0, 1.0, ""))
        for n in range(1, 9):
            z = {f: 0.0 for f in names}; z["h2h_net"] = 2.0 if n == 1 else 0.0           # le gagnant est « révélé » par une variable
            conn.execute("INSERT INTO runners(race_id,num,horse_key,name,status,finish_pos) VALUES(?,?,?,?,?,?)", (rid, n, f"H{n}", f"H{n}", "PARTANT", n))
            conn.execute("INSERT INTO predictions(race_id,num,heur_score,z_json) VALUES(?,?,?,?)", (rid, n, 0.0, json.dumps(z)))
    lk = report.leak_check(conn, "PLAT")
    assert lk["suspect"] and lk["top1"] == 1.0
    assert any(e["type"] == "FUITE_POSSIBLE" for e in report.build(conn)["events"])


def test_per_horse_lines_direct_and_indirect(conn):
    """Lignes d'un cheval : « Bat » / « Derrière » avec dates, et chaîne indirecte A > B > X avec l'intermédiaire nommé."""
    from turf import export
    # course 1 (avril) : A bat B ; course 2 (mai) : C bat A ; course 3 : B bat X (B ne court pas aujourd'hui) ; course 4 : Y bat B
    _hist(conn, "h1", "2026-04-01", "PLAT", 1600, [("A", 1, 58, None, 0.0), ("B", 2, 58, None, 2.0)])
    _hist(conn, "h2", "2026-05-01", "PLAT", 1600, [("C", 1, 58, None, 0.0), ("A", 2, 58, None, 1.0)])
    _hist(conn, "h3", "2026-05-20", "PLAT", 1600, [("Z", 1, 58, None, 0.0), ("X", 2, 58, None, 3.0)])
    _hist(conn, "h4", "2026-06-02", "PLAT", 1600, [("Z", 1, 58, None, 0.0), ("B", 2, 58, None, 1.0)])
    conn.execute("UPDATE hist_results SET name='BRAVO' WHERE horse_key='B'")
    conn.execute("UPDATE hist_results SET name='ZEPHYR' WHERE horse_key='Z'")
    conn.execute("UPDATE hist_races SET hippodrome='LONGCHAMP'")
    race = {"race_id": "r", "date": "2026-07-01", "discipline": "PLAT", "distance": 1600}
    rn = [{"num": 1, "horse_key": "A", "name": "ALPHA", "weight": 58}, {"num": 2, "horse_key": "C", "name": "CHARLIE", "weight": 58},
          {"num": 3, "horse_key": "X", "name": "XENON", "weight": 58}]
    ld = lines.compute_lines(conn, race, rn)
    names = {1: "ALPHA", 2: "CHARLIE", 3: "XENON"}
    a = export.horse_lines(1, ld, names)
    assert a["beat"] == [] or all(b["num"] != 1 for b in a["beat"])
    assert [l["name"] for l in a["lost"]] == ["CHARLIE"] and a["lost"][0]["date"] == "2026-05-01" and a["lost"][0]["place"] == 2
    assert a["lost_count"] == 1 and a["beat_count"] == 0 and a["field"] == 2
    c = export.horse_lines(2, ld, names)
    assert c["beat"][0]["name"] == "ALPHA" and c["beat"][0]["opp_place"] == 2 and c["beat_count"] == 1
    # chaînes : toutes nommées, jamais entre un cheval et lui-même, jamais doublonnées avec une confrontation directe
    assert all(ch["via"] and ch["a"] != ch["x"] for ch in ld["chains"])
    assert not any({ch["a"], ch["x"]} == {p["a"], p["b"]} for ch in ld["chains"] for p in ld["pairs"])


def test_indirect_chain_names_non_runner(conn):
    from turf import export
    _hist(conn, "h1", "2026-04-01", "PLAT", 1600, [("A", 1, 58, None, 0.0), ("B", 2, 58, None, 2.0)])   # A bat B
    _hist(conn, "h2", "2026-05-01", "PLAT", 1600, [("B", 1, 58, None, 0.0), ("X", 2, 58, None, 1.5)])   # B bat X
    conn.execute("UPDATE hist_results SET name='BRAVO' WHERE horse_key='B'")
    race = {"race_id": "r", "date": "2026-07-01", "discipline": "PLAT", "distance": 1600}
    rn = [{"num": 1, "horse_key": "A", "name": "ALPHA", "weight": 58}, {"num": 2, "horse_key": "X", "name": "XENON", "weight": 58}]
    ld = lines.compute_lines(conn, race, rn)
    names = {1: "ALPHA", 2: "XENON"}
    x, a = export.horse_lines(2, ld, names), export.horse_lines(1, ld, names)
    up = x["indirect_up"][0]
    assert (up["a_name"], up["via"], up["x_name"], up["d1"], up["d2"]) == ("ALPHA", "BRAVO", "XENON", "2026-04-01", "2026-05-01")
    assert a["indirect_down"][0]["x"] == 2 and not a["beat"] and not a["lost"]      # jamais rencontrés directement


def test_trainer_context_and_music_tokens(conn):
    from turf import features, music
    assert music.tokens("1a1a(24)0aDa") == ["1a", "1a", "(24)", "0a", "Da"]
    synthetic.simulate(conn, "PLAT", days=12, races_per_day=3, predict_from=999, start="2026-11-01")
    conn.execute("UPDATE races SET reunion=1")
    rid = conn.execute("SELECT race_id FROM races ORDER BY date DESC, race_id DESC LIMIT 1").fetchone()[0]
    race, runners = features.race_inputs(conn, rid)
    ctx = features.trainer_context(conn, race, runners)
    c = next(v for v in ctx.values() if v)
    assert c["today_runs"] >= 1 and c["meeting_runs"] >= 1 and c["today_horses"] >= 1 and c["coverage_days"] >= 5
    assert len(c["today_races"]) == len(set(c["today_races"])) == c["today_runs"]      # courses distinctes, sans doublon
    assert c["stats"]["d75"] is None or c["stats"]["d75"]["runs"] >= c["stats"]["d75"]["wins"]
    runners[0]["trainer"] = None
    assert features.trainer_context(conn, race, runners)[runners[0]["num"]] is None      # champ manquant toléré


def test_export_exposes_horse_detail(conn, tmp_path):
    from turf import export
    synthetic.simulate(conn, "ATTELE", days=15, races_per_day=3, predict_from=999, start="2026-11-01")
    d = conn.execute("SELECT MAX(date) FROM races").fetchone()[0]
    export.export_day(conn, d, out=tmp_path, predict=False)
    idx = json.loads((tmp_path / "index.json").read_text())
    assert "lines_by_horse" not in idx["races"][0] and "music_tokens" not in json.dumps(idx)       # liste légère
    r = json.loads((tmp_path / "races" / f"{idx['races'][0]['race_id']}.json").read_text())
    h = r["runners"][0]
    assert {"music", "music_tokens", "shoes", "trainer", "trainer_ctx"} <= set(h)
    lb = r["lines_by_horse"][str(h["num"])]
    assert {"beat", "lost", "beat_count", "lost_count", "field", "indirect_up", "indirect_down"} <= set(lb)


def test_duplicate_hist_races_merge_and_never_recreate(conn):
    """Même course sous deux libellés d'hippodrome et à 1 jour d'écart (bug UTC) : fusionnée, marges conservées, rien recréé."""
    from turf import maintenance
    ks = ["A", "B", "C", "D"]
    _hist(conn, "2026-11-10|MONS|2300|PRIX T", "2026-11-10", "ATTELE", 2300, [(k, i + 1, None, 75 + i * .5, None) for i, k in enumerate(ks)])
    conn.execute("UPDATE hist_races SET hippodrome='MONS', name='PRIX T' WHERE 1")
    _hist(conn, "2026-11-11|MONS (GHLIN)|2300|PRIX T", "2026-11-11", "ATTELE", 2300, [(k, i + 1, None, None, None) for i, k in enumerate(ks)])
    conn.execute("UPDATE hist_races SET name='PRIX T' WHERE hist_id LIKE '2026-11-11%'")
    assert maintenance.merge_duplicate_hist(conn)["merged_duplicates"] == 1
    rows = conn.execute("SELECT hist_id, date FROM hist_races").fetchall()
    assert [tuple(r) for r in rows] == [("2026-11-11|MONS (GHLIN)|2300|PRIX T", "2026-11-11")]       # la plus récente est conservée
    assert conn.execute("SELECT COUNT(*) FROM hist_results WHERE rk IS NOT NULL").fetchone()[0] == 4  # rk repris de l'autre copie
    assert db.find_equivalent_hist(conn, "2026-11-11", 2300, ks) == "2026-11-11|MONS (GHLIN)|2300|PRIX T"
    assert db.find_equivalent_hist(conn, "2026-11-11", 2300, ["X", "Y", "Z"]) is None        # même libellé, autres chevaux : autre course


def test_export_dedupes_display_lines():
    from turf import export
    p = lambda d: {"a": 1, "b": 2, "a_name": "A", "b_name": "B", "date": d, "hippodrome": "X", "dist": 2300, "place_a": 7, "place_b": 6,
                   "edge_a": 0.5, "unit": "s"}
    ld = {"pairs": [p("2026-11-10"), p("2026-11-11")], "chains": []}
    out = export.horse_lines(1, ld, {1: "A", 2: "B"})
    assert len(out["beat"]) == 1 and out["beat"][0]["date"] == "2026-11-11"


def test_memory_and_favorite_lines_with_real_predictions(conn, tmp_path):
    """Régression : la Mémoire plantait dès qu'un vrai pronostic (avant départ) existait ; la vue course doit porter fav_lines/vs_fav."""
    from turf import export
    synthetic.simulate(conn, "ATTELE", days=12, races_per_day=3, predict_from=2, start="2026-11-01")
    rid = conn.execute("SELECT race_id FROM races WHERE status='SETTLED' AND race_id IN (SELECT race_id FROM predictions) LIMIT 1").fetchone()[0]
    conn.execute("UPDATE races SET start_ts=? WHERE race_id=?", (4102444800000, rid))                # départ lointain
    conn.execute("UPDATE predictions SET created_at='2026-01-01T00:00:00+00:00' WHERE race_id=?", (rid,))   # pronostic antérieur au départ
    conn.commit()
    export.export_stats(conn, out=tmp_path)
    idx = json.loads((tmp_path / "memory" / "index.json").read_text())
    assert sum(d["real"] for d in idx["days"]) >= 1 and all(d["races"] == d["real"] for d in idx["days"])   # seuls les vrais pronostics
    d = conn.execute("SELECT MAX(date) FROM races").fetchone()[0]
    export.export_day(conn, d, out=tmp_path, predict=False)
    race = json.loads((tmp_path / "races" / f"{json.loads((tmp_path / 'index.json').read_text())['races'][0]['race_id']}.json").read_text())
    fl = race["fav_lines"]
    assert fl["ref_kind"] in ("market", "model") and {"by_num", "top"} <= set(fl)
    assert {r["vs_fav"] for r in race["runners"]} <= {"REF", "BEAT_DIRECT", "BEAT_INDIRECT", "LOST_DIRECT", "LOST_INDIRECT", "MET", "NO_DATA", "NONE"}


def test_publish_day_keeps_previous_day_available(conn, tmp_path):
    from turf import export
    synthetic.simulate(conn, "ATTELE", days=6, races_per_day=2, predict_from=999, start="2026-11-01")
    d = conn.execute("SELECT MAX(date) FROM races").fetchone()[0]
    export.publish_day(conn, d, out=tmp_path, predict=False)
    days = json.loads((tmp_path / "days.json").read_text())
    assert days["latest"] == d and len(days["days"]) == 2
    main, prev = (json.loads((tmp_path / f"index-{x}.json").read_text()) for x in days["days"][:2])
    assert json.loads((tmp_path / "index.json").read_text())["date"] == d
    assert all((tmp_path / "races" / f"{r['race_id']}.json").exists() for r in main["races"] + prev["races"])


def test_zeturf_parsers_and_foreign_races_flow(conn, tmp_path):
    """Réunions hors PMU : parsing de la page, stockage, pronostic indicatif sans lignes, jamais de cotes ZEturf."""
    from turf import export
    from turf.collect import zeturf
    html = (FX / "zeturf_race.html").read_text()
    meta, runners, arrival = zeturf.parse_race(html, "2026-12-08", 10, 7)
    assert meta["source"] == "ZETURF" and meta["discipline"] == "PLAT" and meta["distance"] == 1740 and len(runners) >= 3
    assert all(r["odds"] is None for r in runners) and runners[0]["music"] and arrival[:2] == [3, 4]
    assert zeturf.parse_race("<html>rien</html>", "2026-12-08", 10, 7) is None          # page inattendue : ignorée sans erreur
    assert zeturf.zdiscipline("Haies") == "OBSTACLE" and zeturf.zdiscipline("Trot attelé") == "ATTELE" and zeturf.zdiscipline("Quarter") is None
    db.upsert(conn, "races", meta)
    for r in runners:
        db.upsert(conn, "runners", r)
    conn.commit()
    assert export.export_day(conn, "2026-12-08", out=tmp_path, predict=False) == 1
    race = json.loads((tmp_path / "races" / "20261208_R10_C7.json").read_text())
    assert race["source"] == "ZETURF" and len(race["runners"]) == len(runners)


def test_zeturf_history_feeds_lines_for_foreign_races(conn):
    """Arrivées des réunions hors PMU -> historique -> lignes directes (A devant B) ; non classés derrière les classés."""
    from turf import lines
    from turf.collect import zeturf
    html = (FX / "zeturf_race.html").read_text()
    meta, runners, arrival = zeturf.parse_race(html, "2026-12-01", 10, 7)
    for r in runners:
        r["finish_pos"] = {n: i + 1 for i, n in enumerate(arrival)}.get(r["num"])
    zeturf.to_history(conn, meta, runners)
    n = conn.execute("SELECT COUNT(*) FROM hist_results").fetchone()[0]
    assert n == len(runners) and conn.execute("SELECT COUNT(*) FROM hist_races").fetchone()[0] == 1
    zeturf.to_history(conn, meta, runners)                                     # idempotent
    assert conn.execute("SELECT COUNT(*) FROM hist_results").fetchone()[0] == n
    first, second = (r for r in runners if r["finish_pos"] in (1, 2))
    rows = {r["horse_key"]: r for r in db.rows(conn, "SELECT * FROM hist_results")}
    assert lines._ahead(rows[first["horse_key"]], rows[second["horse_key"]], False) is True


def test_refresh_arrivals_shows_result_without_settling(conn, monkeypatch, tmp_path):
    """Dans la journée l'arrivée s'affiche (finish_pos) ; le règlement / l'apprentissage restent faits le soir."""
    from turf import export
    prog, part = json.loads((FX / "programme.json").read_text()), json.loads((FX / "participants.json").read_text())
    monkeypatch.setattr(pmu, "get_json", lambda path: part if path.endswith("/participants") else prog)
    pmu.collect_day(conn, "2026-12-05", history=False)
    conn.execute("UPDATE runners SET finish_pos=NULL WHERE race_id='20261205_R1_C3'"); conn.commit()
    assert pmu.refresh_arrivals(conn, "2026-12-05")["arrivals_refreshed"] == 1
    assert conn.execute("SELECT COUNT(*) FROM runners WHERE race_id='20261205_R1_C3' AND finish_pos=1").fetchone()[0] == 1
    assert conn.execute("SELECT status FROM races WHERE race_id='20261205_R1_C3'").fetchone()[0] != "SETTLED"
    export.export_day(conn, "2026-12-05", out=tmp_path, predict=False)
    idx = json.loads((tmp_path / "index.json").read_text())
    assert any(r["winner"] for r in idx["races"])


def test_zoneturf_full_arrival_completes_partial_pmu_history(conn):
    """La fiche Zone-Turf donne l'arrivée complète : elle complète (sans doublon) une course PMU partielle, même datée de la veille."""
    from turf.collect import zoneturf
    res = zoneturf.parse_horse((FX / "zonet_cheval.html").read_text(), before="2026-12-09")
    assert len(res) == 1
    hr, rows = res[0]
    assert (hr["date"], hr["distance"], hr["discipline"]) == ("2026-04-13", 2875, "ATTELE") and len(rows) >= 8
    k = {r["horse_key"]: r for r in rows}
    assert k["KALINKADUGRENAT"]["place"] == 8 and k["KRICKDECONDE"]["place"] is None and k["KRICKDECONDE"]["code"] == "DQ"
    # le PMU connaissait déjà la course (datée 12/04, seulement Kalinka)
    old = {"hist_id": "2026-04-12|ARGENTAN|2875|" + hr["name"], "date": "2026-04-12", "hippodrome": "ARGENTAN", "name": hr["name"],
           "discipline": "ATTELE", "distance": 2875, "going": None, "track_type": None, "field_size": 6, "prize": None}
    db.upsert(conn, "hist_races", old)
    conn.execute("INSERT INTO hist_results(hist_id,horse_key,place,code,name) VALUES(?,?,?,?,?)", (old["hist_id"], "KALINKADUGRENAT", 8, "OK", "KALINKA DU GRENAT"))
    added = zoneturf.store(conn, hr, rows)
    assert conn.execute("SELECT COUNT(*) FROM hist_races").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM hist_results WHERE hist_id=?", (old["hist_id"],)).fetchone()[0] == len(rows)
    assert added == len(rows) - 1 and zoneturf.store(conn, hr, rows) == 0          # idempotent
    page = '<a href="/cheval/eltyme-2028673/" class="link" title="Eltyme" target="_blank">x</a> <a href="/programmes/r1-vincennes-200492.html?#1">r</a>'
    assert zoneturf.parse_horse_links(page) == {"ELTYME": "/cheval/eltyme-2028673/"}
    assert zoneturf.parse_reunion_links(page) == ["/programmes/r1-vincennes-200492.html"]



# ---------------------------------------------------------------- refactoring : lignes, cotes, « Aucune ligne »
def test_margins_unreadable_gap_is_estimated():
    # B 1 L ; C « ALL » illisible ; D 2 L ; E 1/2 L. Avant : C, D et E perdaient tous leur marge (None).
    m = pmu.accumulate_margins([(1, None), (2, "1 L"), (3, "ALL"), (4, "2 L"), (5, "1/2 L")])
    assert m == [0.0, 1.0, 2.5, 4.5, 5.0]
    # place sautée (6e absent de la liste) : +1,5 L par place manquante ; dead-heat : même marge
    assert pmu.accumulate_margins([(1, None), (2, "1 L"), (2, "nez"), (5, "1 L")]) == [0.0, 1.0, 1.0, 5.0]


def test_pmu_perf_keeps_margins_after_unreadable_gap():
    def part(n, place, gap):
        return {"nomCheval": n, "place": {"place": place}, "distanceAvecPrecedent": gap}
    js = {"participants": [{"coursesCourues": [{"date": 1780000000000, "hippodrome": "X", "distance": 1200, "nomPrix": "P",
          "discipline": "PLAT", "participants": [part("A", 1, None), part("B", 2, "1 L"), part("C", 3, "ALL"), part("D", 4, "2 L")]}]}]}
    _, res = pmu.parse_perf(js, "PLAT")[0]
    assert {x["horse_key"]: x["margin"] for x in res} == {"A": 0.0, "B": 1.0, "C": 2.5, "D": 4.5}


def test_zoneturf_margins_no_longer_cut():
    from turf.collect import zoneturf
    html = (FX / "zonet_cheval.html").read_text(encoding="utf-8")
    for _, rows in zoneturf.parse_horse(html):
        placed = [r for r in rows if r["place"]]
        assert all(r["margin"] is not None for r in placed)            # plus aucun classé sans marge


@pytest.mark.parametrize("txt", ["STEEPLECHASE", "Steeple-Chase", "STEEPLE_CHASE", "steeple chase", "HAIES", "Cross-Country", "CROSSCOUNTRY"])
def test_obstacle_disciplines_recognised(txt):
    from turf.config import norm_discipline
    assert norm_discipline(txt) == "OBSTACLE"


def test_programme_keeps_steeplechase_races():
    js = {"programme": {"reunions": [{"numOfficiel": 2, "hippodrome": {"libelleCourt": "PAU"}, "courses": [
        {"numOrdre": 4, "discipline": "HAIE", "libelle": "PRIX H", "distance": 3500},
        {"numOrdre": 5, "discipline": "STEEPLECHASE", "libelle": "PRIX DU CHATEAU DE PAU", "distance": 4300},
        {"numOrdre": 7, "discipline": "STEEPLECHASE", "libelle": "PRIX ANDRE TOULET", "distance": 4400}]}]}}
    races = pmu.parse_programme(js, "2026-12-09")
    assert [(r["course"], r["discipline"]) for r in races] == [(4, "OBSTACLE"), (5, "OBSTACLE"), (7, "OBSTACLE")]


def test_odds_back_in_the_model(conn):
    from turf import disciplines
    assert all("market" in s["weights"] for s in disciplines.SPECS.values())
    synthetic.simulate(conn, "PLAT", days=6, races_per_day=2, predict_from=99, start="2025-03-01", reunion=1)
    rid = conn.execute("SELECT race_id FROM races ORDER BY date DESC, course LIMIT 1").fetchone()[0]
    conn.execute("UPDATE runners SET odds = 2.0 + num WHERE race_id=?", (rid,))
    a = engine.analyse_race(conn, rid, store=False, use_gbm=False)
    conn.execute("UPDATE runners SET odds = 100.0 / num WHERE race_id=?", (rid,))      # cotes inversées
    b = engine.analyse_race(conn, rid, store=False, use_gbm=False)
    pa, pb = ({d["num"]: d["p_win"] for d in x["runners"]} for x in (a, b))
    assert pa != pytest.approx(pb)                                    # la cote participe de nouveau aux probabilités
    nums = sorted(pa); hi, lo = nums[-1], nums[0]
    assert pb[hi] / pb[lo] > pa[hi] / pa[lo]                          # le cheval devenu favori gagne en probabilité


def test_learned_weight_of_unknown_variable_is_ignored(conn):
    db.set_state(conn, "PLAT", "weights", {"obsolete": 2.0, "form": 0.9, "market": 0.3})
    w = engine.get_weights(conn, "PLAT")
    assert "obsolete" not in w and w["form"] == 0.9 and w["market"] == 0.3


def test_gbm_with_old_feature_count_is_ignored(conn, tmp_path, monkeypatch):
    import gzip, pickle, types
    # modèle entraîné sans la cote (une colonne de moins) : ignoré jusqu'au prochain entraînement
    Old = lambda: types.SimpleNamespace(n_features_in_=len(engine.feature_names("PLAT")) + 2)
    (tmp_path / "models").mkdir(exist_ok=True)
    with gzip.open(tmp_path / "models" / "PLAT.pkl.gz", "wb") as f:
        pickle.dump(Old(), f)
    engine._cache.clear()
    assert engine.load_gbm("PLAT") is None


def _fav(pairs=(), chains=(), meetings=(), with_history=(1, 2, 3, 4)):
    return export.favorite_lines(1, {"pairs": list(pairs), "chains": list(chains), "meetings": list(meetings),
                                     "with_history": list(with_history)}, {1: "REF", 2: "B", 3: "C", 4: "D"}, {})


def test_aucune_ligne_only_when_really_never_met():
    met = {"a": 2, "b": 1, "a_name": "B", "b_name": "REF", "date": "2026-11-01", "hippodrome": "PAU", "dist": 4300,
           "place_a": None, "place_b": None, "code_a": "TOMBE", "code_b": "OK"}
    by = _fav(meetings=[met], with_history=(1, 2, 3))["by_num"]
    assert by["2"]["status"] == "MET" and by["2"]["met"][0]["code"] == "TOMBE"     # croisés, ordre inconnu
    assert by["3"]["status"] == "NONE"                                                # historique des deux, jamais croisés
    assert by["4"]["status"] == "NO_DATA" and by["4"]["no_hist"] == ["self"]          # pas d'historique : on ne conclut pas
    assert _fav(with_history=(2, 3, 4))["by_num"]["3"]["no_hist"] == ["ref"]


def test_meetings_from_lines_when_order_unknown(conn):
    # deux non-classés (ZEturf) et une chute : ils se sont croisés, sans ordre exploitable
    conn.execute("INSERT INTO hist_races(hist_id,date,hippodrome,name,discipline,distance,field_size) VALUES('h','2026-11-01','PAU','P','OBSTACLE',4300,3)")
    for k, place, code in (("A", None, "OK"), ("B", None, "OK"), ("C", None, "TOMBE")):
        conn.execute("INSERT INTO hist_results(hist_id,horse_key,place,code,name) VALUES('h',?,?,?,?)", (k, place, code, k))
    race = {"race_id": "r", "date": "2026-12-09", "discipline": "OBSTACLE", "distance": 4300}
    rn = [{"num": n, "horse_key": k, "name": k, "weight": None} for n, k in ((1, "A"), (2, "B"), (3, "C"), (4, "Z"))]
    res = lines.compute_lines(conn, race, rn)
    assert not res["pairs"] and {frozenset((m["a"], m["b"])) for m in res["meetings"]} == {frozenset(p) for p in ((1, 2), (1, 3), (2, 3))}
    assert res["with_history"] == [1, 2, 3]                       # Z (n°4) n'a aucune course connue
    by = export.favorite_lines(1, res, {n: k for n, k in ((1, "A"), (2, "B"), (3, "C"), (4, "Z"))}, {})["by_num"]
    assert by["2"]["status"] == "MET" and by["3"]["status"] == "MET" and by["4"]["status"] == "NO_DATA"


def test_zoneturf_store_fills_missing_margin(conn):
    from turf.collect import zoneturf
    conn.execute("INSERT INTO hist_races(hist_id,date,hippodrome,name,discipline,distance) VALUES('h','2026-11-01','PAU','PRIX X','OBSTACLE',4300)")
    conn.execute("INSERT INTO hist_results(hist_id,horse_key,place,code,margin) VALUES('h','A',4,'OK',NULL)")
    hr = {"hist_id": "h", "date": "2026-11-01", "hippodrome": "PAU", "name": "PRIX X", "discipline": "OBSTACLE", "distance": 4300,
          "going": None, "track_type": None, "field_size": 8, "prize": None}
    zoneturf.store(conn, hr, [{"horse_key": "A", "name": "A", "place": 4, "code": "OK", "weight": None, "rk": None, "margin": 4.5}])
    assert conn.execute("SELECT margin FROM hist_results WHERE horse_key='A'").fetchone()[0] == 4.5


# ------------------------------------------------------------------ détection d'opportunités (bloc isolé)
from turf import opportunity


def test_cross_compare_common_opponents_plat(conn):
    # C bat O1 de 2 L et O2 de 3 L ; F bat O1 de 0,5 L et O2 de 1 L (mêmes poids) => C meilleur d'environ 1,75 L
    _hist(conn, "c1", "2026-05-01", "PLAT", 1600, [("C", 1, 57, None, 0.0), ("O1", 2, 57, None, 2.0)])
    _hist(conn, "c2", "2026-04-01", "PLAT", 1600, [("C", 1, 57, None, 0.0), ("O2", 2, 57, None, 3.0)])
    _hist(conn, "f1", "2026-05-10", "PLAT", 1600, [("F", 1, 57, None, 0.0), ("O1", 2, 57, None, 0.5)])
    _hist(conn, "f2", "2026-04-10", "PLAT", 1600, [("F", 1, 57, None, 0.0), ("O2", 2, 57, None, 1.0)])
    race = {"race_id": "r", "date": "2026-06-01", "discipline": "PLAT", "distance": 1600}
    rr = [{"num": 1, "horse_key": "F", "name": "F", "weight": 57}, {"num": 2, "horse_key": "C", "name": "C", "weight": 57}]
    c = opportunity.cross_compare(conn, race, rr, 1, [2])["2"]
    assert c["n_common"] == 2 and c["verdict"] == "SUPERIEUR" and 1.2 < c["score"] < 2.3
    # 4 kg de plus aujourd'hui pour C : l'avantage fond
    rr[1]["weight"] = 61
    c2 = opportunity.cross_compare(conn, race, rr, 1, [2])["2"]
    assert c2["score"] == pytest.approx(c["score"] - 4 / lines.kg_per_length(1600), abs=0.01)


def test_cross_compare_trot_recul_and_insufficient(conn):
    _hist(conn, "a", "2026-05-01", "ATTELE", 2700, [("C", 1, None, 72.0, None), ("O", 2, None, 73.0, None)])
    _hist(conn, "b", "2026-05-05", "ATTELE", 2700, [("F", 1, None, 72.5, None), ("O", 2, None, 73.0, None)])
    race = {"race_id": "r", "date": "2026-06-01", "discipline": "ATTELE", "distance": 2700}
    rr = [{"num": 1, "horse_key": "F", "name": "F", "extra_dist": 0}, {"num": 2, "horse_key": "C", "name": "C", "extra_dist": 25}]
    c = opportunity.cross_compare(conn, race, rr, 1, [2])["2"]
    assert c["n_common"] == 1 and c["verdict"] == "INSUFFISANT"          # un seul adversaire commun : pas de verdict
    assert c["score"] == pytest.approx(0.5 - 25 * 75 / 2700, abs=0.01)    # +0,5 s/km moins le recul de 25 m


def test_triggers_deferre_and_driver_change(conn):
    for i, (shoes, jk, pos) in enumerate([("D4", "J1", 1), ("D4", "J1", 2), ("FERRE", "J1", 8), ("FERRE", "J2", 9)]):
        rid = f"p{i}"
        _mk_race(conn, rid, "ATTELE", 2700, date=f"2026-0{i + 1}-10")
        conn.execute("INSERT INTO runners(race_id,num,horse_key,name,shoes,jockey,finish_pos) VALUES(?,?,?,?,?,?,?)", (rid, 1, "H", "H", shoes, jk, pos))
    race = {"race_id": "t", "date": "2026-06-01", "discipline": "ATTELE", "hippodrome": "X"}
    tr = opportunity.triggers(conn, race, [{"num": 1, "horse_key": "H", "name": "H", "shoes": "D4", "jockey": "J1"}])["1"]
    f = next(t for t in tr if t["type"] == "FERRURE")
    j = next(t for t in tr if t["type"] == "JOCKEY")
    assert f["kind"] == "DEFERRE" and f["sign"] == 1 and f["n_same"] == 2 and f["top3_same"] == 2
    assert j["from"] == "J2" and j["to"] == "J1" and j["sign"] == 1 and j["tandem"]["n"] == 3


def test_opportunities_never_change_the_forecast(conn, tmp_path, monkeypatch):
    synthetic.simulate(conn, "PLAT", days=15, races_per_day=3, predict_from=999, start="2026-11-01")
    d = conn.execute("SELECT MAX(date) FROM races").fetchone()[0]
    export.export_day(conn, d, out=tmp_path / "a", predict=False)
    monkeypatch.setattr(opportunity, "analyse", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    export.export_day(conn, d, out=tmp_path / "b", predict=False)          # une panne du bloc ne bloque pas la publication
    ia = json.loads((tmp_path / "a" / "index.json").read_text())
    for rr in ia["races"]:
        ra = json.loads((tmp_path / "a" / "races" / f"{rr['race_id']}.json").read_text())
        rb = json.loads((tmp_path / "b" / "races" / f"{rr['race_id']}.json").read_text())
        key = lambda r: [(x["num"], round(x["p_win"], 9), x["rank"], x["role"]) for x in r["runners"]]
        assert key(ra) == key(rb)                                          # mêmes probabilités, rang et rôles
        assert rb["opportunities"] == {"error": "boom"}
        o = ra["opportunities"]
        assert 0 <= o["vulnerability"]["index"] <= 100 and o["vulnerability"]["level"] in ("solide", "à surveiller", "vulnérable")
        assert o["profile"]["level"] in ("faible", "moyen", "élevé") and len(o["opportunities"]) <= 3
        assert rr["vuln"] == o["vulnerability"]["index"]


def test_value_adj_shrinks_with_risk():
    assert opportunity.value_adj(None, 0.5, 1.0) is None
    assert opportunity.value_adj(1.6, 0.0, 1.0) == pytest.approx(1.6)
    assert opportunity.value_adj(1.6, 1.0, 1.0) == pytest.approx(1.3)
    assert opportunity.value_adj(1.6, 0.0, 1.2) == pytest.approx(1.92)


def test_vulnerability_with_partial_odds():
    # favori du marché connu mais moins de 80 % du lot coté : pas de proba marché, et surtout pas de plantage
    out = [{"num": i, "p_win": p, "rank": i, "odds": (3.0 if i == 2 else None)} for i, p in ((1, 0.4), (2, 0.3), (3, 0.2), (4, 0.1))]
    c, mk = opportunity._market_component(2, out, True)
    assert "p_market" not in mk and 0 <= c <= 1


# ------------------------------------------------------------------ méthode experte (3 favoris + tournoi)
from turf import expert


def test_expert_reference_and_coherence():
    race = {"discipline": "PLAT", "distance": 1600, "hippodrome": "LONGCHAMP", "track_type": "HERBE"}
    h = [{"discipline": "PLAT", "distance": 1800, "hippodrome": "CHANTILLY", "track_type": "HERBE", "place": 2, "code": "OK", "date": "2026-05-01"},
         {"discipline": "PLAT", "distance": 2400, "hippodrome": "LONGCHAMP", "track_type": "HERBE", "place": 1, "code": "OK", "date": "2026-04-01"}]
    r = expert.references(h, race)
    assert r["has_reference"] and r["coherence"] == "équivalent" and r["equivalent"]["top3"] == 1   # 2400 m : hors ±300 m
    h[0]["track_type"] = "PSF"                                       # autre type de piste : plus une référence
    assert not expert.references(h, race)["has_reference"]


def test_bradley_terry_follows_duels():
    prior = {1: 0.25, 2: 0.25, 3: 0.25, 4: 0.25}
    duels = [(1, 2, 0.9), (1, 3, 0.9), (1, 4, 0.9), (2, 3, 0.5), (2, 4, 0.5)]
    p = expert.bradley_terry([1, 2, 3, 4], duels, prior)
    assert abs(sum(p.values()) - 1) < 1e-6 and max(p, key=p.get) == 1


def test_expert_lines_beat_model_and_exclusion(conn):
    synthetic.simulate(conn, "PLAT", days=12, races_per_day=3, predict_from=999, start="2026-11-01")
    rid = conn.execute("SELECT race_id FROM races ORDER BY date DESC, course LIMIT 1").fetchone()[0]
    res = engine.analyse_race(conn, rid, store=False, use_gbm=False)
    from turf.features import race_inputs
    race, rrows = race_inputs(conn, rid)
    for i, d in enumerate(sorted(res["runners"], key=lambda d: d["num"])):
        d["odds"] = 2.0 + i
    e = expert.analyse(conn, race, rrows, res["runners"], {"pairs": [], "chains": []})
    assert [f["num"] for f in e["favorites"]] == sorted(d["num"] for d in res["runners"])[:3]
    assert len(e["top3"]) == 3 and abs(sum(x["p"] for x in e["ranking"]) - 1) < 1e-3
    assert not set(e["top3"]) & {f["num"] for f in e["favorites"] if f["excluded"]}
    # une ligne directe nette donne l'avantage au duel
    a, b = e["favorites"][0]["num"], e["favorites"][1]["num"]
    pl, ev = expert.duel_lines(b, a, {"pairs": [{"a": b, "b": a, "edge_a": 3.0, "unit": "L", "date": race["date"], "hippodrome": "X", "dist": 1600}]}, race["date"])
    assert pl > 0.85 and ev[0]["type"] == "directe"
    # un seul cheval coté : la méthode s'applique avec ce seul favori
    for d in res["runners"]:
        d["odds"] = None
    res["runners"][-1]["odds"] = 1.8
    e1 = expert.analyse(conn, race, rrows, res["runners"], {})
    assert e1["source"] == "market" and [f["num"] for f in e1["favorites"]] == [res["runners"][-1]["num"]] and len(e1["top3"]) == 3
    # aucune cote : nos 3 premiers servent de favoris
    res["runners"][-1]["odds"] = None
    e0 = expert.analyse(conn, race, rrows, res["runners"], {})
    assert e0["source"] == "model" and [f["num"] for f in e0["favorites"]] == [d["num"] for d in sorted(res["runners"], key=lambda d: d["rank"])][:3]


def test_expert_vincennes_lengths_and_synthesis(conn):
    race = {"discipline": "ATTELE", "distance": 2700, "hippodrome": "ENGHIEN", "track_type": None}
    h = [{"discipline": "ATTELE", "distance": 2850, "hippodrome": "VINCENNES", "place": 1, "code": "OK", "date": "2026-05-01"}]
    r = expert.references(h, race)
    assert r["coherence"] == "vincennes" and r["checks"]["distance"] and r["checks"]["surface"] is None
    assert expert.to_lengths(0.36, "s") == 2.0 and expert.to_lengths(-1.25, "L") == -1.2
    # écart vu du favori : il a fini derrière de 0,54 s -> -3 longueurs
    _, ev = expert.duel_lines(1, 2, {"pairs": [{"a": 2, "b": 1, "edge_a": 0.54, "unit": "s", "date": "2026-05-01", "hippodrome": "X", "dist": 2700}]}, "2026-06-01")
    assert ev[0]["edge_L"] == -3.0
    synthetic.simulate(conn, "ATTELE", days=10, races_per_day=3, predict_from=999, start="2026-11-01")
    rid = conn.execute("SELECT race_id FROM races ORDER BY date DESC, course LIMIT 1").fetchone()[0]
    res = engine.analyse_race(conn, rid, store=False, use_gbm=False)
    from turf.features import race_inputs
    race, rrows = race_inputs(conn, rid)
    res["runners"][0]["odds"] = 1.5                                   # un seul grand favori
    for d in res["runners"][1:]:
        d["odds"] = None
    e = expert.analyse(conn, race, rrows, res["runners"], {})
    sy = e["synthesis"]
    assert len(sy["favorites"]) == 1 and sy["favorites"][0]["num"] == res["runners"][0]["num"]
    assert len(sy["podium"]) == 3 and {"distance", "surface", "hippodrome", "human", "beat", "lost", "tournament_rank"} <= set(sy["favorites"][0])
    assert not any(f["excluded"] for f in e["favorites"])            # contrôle affiché, plus d'exclusion


def test_outsider_block_requires_several_signals_and_reports_measured_rates():
    from turf import outsider
    z_good = {"rk_best": 1, "place_rate": 1, "dist_apt": 1, "trainer_rate": 1}
    runners = [{"num": 1, "name": "FAV", "odds": 2.5, "rank": 1, "p_win": .3},
               {"num": 2, "name": "BON OUTSIDER", "odds": 12.0, "rank": 4, "p_win": .12, "odds_trend": "down"},
               {"num": 3, "name": "FAUTIF", "odds": 14.0, "rank": 5, "p_win": .12, "odds_trend": "down"},
               {"num": 4, "name": "PAUVRE", "odds": 20.0, "rank": 9, "p_win": .02}]
    zmap = {2: z_good, 3: {**z_good, "dq_rate": -1.0}, 4: {}}
    calib = {"base": {"8-25": {"n": 100, "placed_rate": .2, "win_rate": .05}}, "by_min": {"8-25|7": {"n": 40, "placed_rate": .3, "lo": .2, "hi": .45, "win_rate": .05}}}
    out = outsider.analyse({}, runners, zmap, {}, None, calib)
    assert out["status"] == "ok" and [c["num"] for c in out["candidates"]] == [2]        # le fautif est écarté (veto), le pauvre manque de signaux
    c = out["candidates"][0]
    assert c["score"] == 7 and c["measured"]["enough"] and c["measured"]["placed_rate"] == .3
    big = [{**runners[1], "num": 5, "name": "A 70 CONTRE 1", "odds": 70.0}]                    # aucun plafond de cote
    assert [c["num"] for c in outsider.analyse({}, runners[:1] + big, {5: z_good}, {}, None, calib)["candidates"]] == [5]
    assert outsider.analyse({}, runners[:1] + big, {5: z_good}, {}, None, calib)["candidates"][0]["band"] == "50+"
    lo, hi = outsider.wilson(30, 100)
    assert 0.2 < lo < 0.3 < hi < 0.4


def test_shoes_parsing_reads_mixed_forms_and_negative_label_is_explicit():
    from turf.collect.pmu import parse_shoes
    from turf.disciplines import NEG_LABELS, LABELS
    assert parse_shoes("DEFERRE_ANTERIEURS_POSTERIEURS") == "D4" and parse_shoes("DEFERRE_ANTERIEURS") == "DA"
    assert parse_shoes("DEFERRE_POSTERIEURS") == "DP"
    assert parse_shoes("DEFERRE_POSTERIEURS_PROTEGE_ANTERIEURS") == "DP_PA"         # déferré derrière + plaqué devant
    assert parse_shoes("PROTEGE_ANTERIEURS_DEFERRE_POSTERIEURS") == "DP_PA"
    assert parse_shoes("PROTEGE_ANTERIEURS_DEFERRRE_POSTERIEURS") == "DP_PA"        # forme réellement envoyée par le PMU (faute de frappe, 3 R)
    assert parse_shoes("DEFERRE_ANTERIEURS_PROTEGE_POSTERIEURS") == "DA_PP" and parse_shoes("PROTEGE_POSTERIEURS") == "PP"
    assert parse_shoes("DEFERRE_ANTERIEURS_PLAQUE_POSTERIEURS") == "DA_PP"
    assert parse_shoes("PROTEGE_ANTERIEURS") == "PA" and parse_shoes("PROTEGE_ANTERIEURS_POSTERIEURS") == "P4"   # plaqué ≠ ferré
    assert parse_shoes(None) == "FERRE" and parse_shoes("SANS") == "FERRE"
    assert LABELS["shoe_d4"] == "déferré 4 pieds" and NEG_LABELS["shoe_d4"] == "pas déferré des 4 pieds"


def test_margin_parser_reads_pmu_dicts_and_short_margins():
    pm = pmu.parse_margin
    assert pm({"knownValue": "ENCOLURE", "rawValue": "Encolure"}) == .3
    assert pm({"knownValue": "INCONNU", "rawValue": "Courte tête"}) == .1 and pm({"knownValue": "INCONNU", "rawValue": "Tête"}) == .2
    assert pm({"knownValue": "UN_NEZ", "rawValue": "Nez"}) == .05 and pm({"knownValue": "INCONNU", "rawValue": "Courte encolure"}) == .25
    assert pm({"knownValue": "UNE_LONGUEUR_ET_DEMIE", "rawValue": "1 L 1/2"}) == 1.5 and pm({"rawValue": "3/4 L"}) == .75
    assert pm({"knownValue": "DEAD_HEAT_ALT", "rawValue": "Dead-heat"}) == 0.0
    assert pm({"knownValue": "LOIN", "rawValue": "Loin"}) is None and pm(None) is None
    assert pm("1 L 1/2") == 1.5 and pm("Tête") == .2 and pm("ALL") is None
    js = {"participants": [{"coursesCourues": [{"date": 1_760_000_000_000, "hippodrome": "X", "distance": 1600, "nomPrix": "P", "discipline": "PLAT",
          "participants": [{"nomCheval": "A", "place": {"place": 1}}, {"nomCheval": "B", "place": {"place": 2}, "distanceAvecPrecedent": {"rawValue": "Tête"}},
                           {"nomCheval": "C", "place": {"place": 3}, "distanceAvecPrecedent": {"rawValue": "1 L"}}]}]}]}
    (hr, rows), = pmu.parse_perf(js, "PLAT")
    m = {r["name"]: r["margin"] for r in rows}
    assert m == {"A": 0.0, "B": .2, "C": 1.2}                      # une tête ne casse plus la chaîne des écarts


def test_backtest_helpers_and_readonly(conn):
    import numpy as np
    from turf import backtest
    rs = []
    for i in range(30):
        p = np.array([0.5, 0.3, 0.2]); m = np.array([0.4, 0.4, 0.2])
        rs.append({"race_id": f"r{i}", "date": f"2026-01-{i % 28 + 1:02d}", "discipline": "plat", "real": True, "p": p, "pub": p, "m": m, "w": i % 3, "top3": {0, 1, 2}})
    rs.sort(key=lambda r: r["date"])
    assert backtest.blend(rs[0], 1.0) == pytest.approx(rs[0]["p"], abs=1e-6)
    assert backtest.blend(rs[0], 0.0) == pytest.approx(rs[0]["m"], abs=1e-6)
    g = backtest.bootstrap_gap(rs)
    assert g["n"] == 30 and g["ci95"][0] <= g["gap"] <= g["ci95"][1]
    assert backtest.metrics(rs)["priced_races"] == 30
    assert backtest.report(conn)["real_races"] == 0          # base vide : aucun plantage, aucune écriture


def test_market_alpha_guardrails(conn, monkeypatch):
    import numpy as np
    from turf import backtest
    rs = []
    for i in range(80):           # le marché a toujours raison, le modèle toujours tort
        rs.append({"race_id": f"r{i}", "date": "2026-01-01", "discipline": "ATTELE", "real": True, "p": np.array([0.2, 0.6, 0.2]),
                   "pub": np.array([0.2, 0.6, 0.2]), "m": np.array([0.7, 0.2, 0.1]), "w": 0, "top3": {0}})
    monkeypatch.setattr(backtest, "load", lambda c, real_only=True: rs)
    db.set_state(conn, "ATTELE", "market_alpha", 0.0)              # état antérieur effondré -> ramené au plancher 0,5
    out = backtest.learn_market_alpha(conn, today="2026-02-01")
    assert out["ATTELE"]["alpha"] == 0.5                          # plancher (80 courses < 300)
    assert out["PLAT"]["alpha"] == 1.0 and out["PLAT"]["kept"] == "échantillon insuffisant"
    again = backtest.learn_market_alpha(conn, today="2026-02-01")  # même jour : pas de 2e mise à jour
    assert again["ATTELE"]["alpha"] == 0.5 and not again["ATTELE"]["updated"]
    db.set_state(conn, "ATTELE", "market_alpha", 1.0); db.set_state(conn, "ATTELE", "market_alpha_date", None)
    assert backtest.learn_market_alpha(conn, today="2026-02-02")["ATTELE"]["alpha"] == 0.9   # pas de 0,10 depuis 1,0
    monkeypatch.setattr(backtest, "load", lambda c, real_only=True: rs[:30])
    assert backtest.learn_market_alpha(conn, today="2026-02-03")["ATTELE"]["kept"] == "échantillon insuffisant"


def test_snapshot_t30_keeps_closest_and_backtest_uses_it(conn):
    import datetime as dt
    from turf import snapshot
    now = dt.datetime(2026, 1, 1, 12, 0, tzinfo=dt.timezone.utc)
    ms = lambda m: (now + dt.timedelta(minutes=m)).timestamp() * 1000
    conn.execute("INSERT INTO races(race_id,date,discipline,status,start_ts) VALUES('R1','2026-01-01','PLAT','SCHEDULED',?)", (ms(80),))
    for n in range(1, 6):
        conn.execute("INSERT INTO runners(race_id,num,horse_key,name,status,odds) VALUES('R1',?,?,?,'PARTANT',?)", (n, f"h{n}", f"H{n}", 2.0 + n))
    conn.commit()
    assert snapshot.take(conn, now)["snapshots"] == 1                       # photo à T-80
    assert snapshot.take(conn, now + dt.timedelta(minutes=50))["snapshots"] == 1   # T-30 : plus proche -> remplace
    assert snapshot.take(conn, now + dt.timedelta(minutes=70))["snapshots"] == 0   # T-10 : plus loin de T-30 que la photo gardée -> ignorée


def test_chain_links_exclude_distant_also_rans():
    from turf import lines
    plat = [{"horse_key": "w", "place": 1, "margin": 0.0}, {"horse_key": "c", "place": 7, "margin": 1.5},
            {"horse_key": "t5", "place": 5, "margin": 6.0}, {"horse_key": "far", "place": 8, "margin": 9.0}]
    assert lines._contenders(plat, False) == {"w", "c", "t5"}          # Top 5, ou à <= 2 L ; le lointain est écarté
    trot = [{"horse_key": "w", "place": 1, "rk": 70.0}, {"horse_key": "c", "place": 8, "rk": 70.3},
            {"horse_key": "far", "place": 9, "rk": 72.0}]
    assert lines._contenders(trot, True) == {"w", "c"}                  # 0,3 s/km du vainqueur : gardé


def test_zeturf_shoes_icons():
    from turf.collect import zeturf
    html = (FX / "zeturf_r2c1.html").read_text()
    meta, runners, _ = zeturf.parse_race(html, "2026-12-14", 2, 1)
    sh = {r["name"]: r["shoes"] for r in runners}
    assert sh["MADONETTE"] == "D4" and sh["MIA CARA BOND"] == "DA" and sh["METALO DU RIF"] == "DP"
    assert sh["MANAPANIS"] == "P4"                       # « Plaqué des 4 » : gardé tel quel, jamais « ferré »
    from bs4 import BeautifulSoup
    tr = BeautifulSoup('<tr><td><span class="deferres generic-inconnue"></span></td></tr>', "html.parser")
    assert zeturf.parse_shoes_zt(tr, True) is None       # icône inconnue : jamais « ferré » par défaut
    assert zeturf.parse_shoes_zt(BeautifulSoup("<tr></tr>", "html.parser"), False) is None   # galop : non suivi


def test_shoe_change_vs_previous_run(conn):
    for rid, d, sh in (("A", "2026-01-01", "FERRE"), ("B", "2026-02-01", "D4")):
        conn.execute("INSERT INTO races(race_id,date,discipline,status) VALUES(?,?,'ATTELE','SETTLED')", (rid, d))
        conn.execute("INSERT INTO runners(race_id,num,horse_key,name,status,shoes) VALUES(?,1,'h','H','PARTANT',?)", (rid, sh))
    conn.commit()
    race = {"discipline": "ATTELE", "date": "2026-02-01"}
    assert export._shoe_change(conn, race, {"horse_key": "h", "shoes": "D4"}) == {"from": "FERRE", "to": "D4", "kind": "DEFERRE", "exact": False}
    assert export._shoe_change(conn, race, {"horse_key": "h", "shoes": "FERRE"}) is None
    assert export._shoe_change(conn, {"discipline": "PLAT", "date": "2026-02-01"}, {"horse_key": "h", "shoes": "D4"}) is None


def test_synthese_sentences(conn):
    from turf import synthese
    conn.execute("INSERT INTO races(race_id,date,discipline,status,hippodrome,distance) VALUES('P1','2026-01-01','MONTE','SETTLED','LE MANS',2700)")
    conn.execute("INSERT INTO runners(race_id,num,horse_key,name,status,shoes,jockey,finish_pos) VALUES('P1',1,'h','H','PARTANT','FERRE','A. DUPONT',1)")
    conn.commit()
    race = {"race_id": "P2", "date": "2026-02-01", "discipline": "MONTE", "hippodrome": "LE MANS", "distance": 2700}
    r = {"horse_key": "h", "num": 1, "jockey": "A. DUPONT", "trainer": "T", "name": "H"}
    d = {"shoe_change": {"from": "FERRE", "to": "D4", "kind": "DEFERRE"}, "odds_trend": "down"}
    text, tone = synthese.one(conn, race, r, d, [], None)
    assert "Déferré des 4 alors qu'il était ferré (ou plaqué) à sa dernière course" in text and tone >= 0   # ancienne lecture : prudence
    assert synthese.one(conn, race, r, {}, [], None)[0].startswith("Pas d'élément marquant")
    out = synthese.build(conn, race, [r], [{"num": 1, **d}])
    assert out[1]["text"] and isinstance(out[1]["tone"], int)


def test_monte_has_shoe_features():
    from turf.engine import feature_names, gbm_names
    assert "shoe_new" in feature_names("MONTE") and "shoe_new" not in gbm_names("MONTE") and "shoe_new" in gbm_names("ATTELE")



def test_shoes_change_never_claims_false_change_on_old_rows():
    from turf import shoes
    # course précédente lue avant le plaqué (inexacte) : « FERRE » pouvait cacher un plaqué -> pas de faux changement
    assert shoes.change("FERRE", False, "PA") is None
    assert shoes.change("FERRE", True, "PA")["kind"] == "DEFERRE"            # lue exactement : ferré -> plaqué = allègement
    c = shoes.change("D4", False, "PA")                                      # cas LADY D'ELFE : déferré des 4 -> plaqué des antérieurs
    assert c["kind"] == "REFERRE" and c["to"] == "PA"
    assert shoes.change("FERRE", False, "DP_PA")["kind"] == "DEFERRE"
    assert shoes.change("DP", False, "DP_PA") is None                         # même partie « déferré » : rien d'affirmé
    assert shoes.d4_level("D4") == 1 and shoes.d4_level("P4") == 0.5 and shoes.d4_level("PA") == 0 and shoes.d4_level("DA_PP") == 0.75


def test_refresh_shoes_rereads_previous_race(conn, monkeypatch):
    from turf.collect import pmu
    conn.execute("INSERT INTO races(race_id,date,discipline,status) VALUES('20261201_R1_C1','2026-12-01','ATTELE','SETTLED')")
    conn.execute("INSERT INTO races(race_id,date,discipline,status) VALUES('20261214_R3_C2','2026-12-14','ATTELE','SCHEDULED')")
    conn.execute("INSERT INTO runners(race_id,num,horse_key,name,status,shoes) VALUES('20261201_R1_C1',8,'h','H','PARTANT','FERRE')")
    conn.execute("INSERT INTO runners(race_id,num,horse_key,name,status,shoes,shoes_raw) VALUES('20261214_R3_C2',8,'h','H','PARTANT','PA','PROTEGE_ANTERIEURS')")
    conn.commit()
    calls = []
    def fake(path):
        calls.append(path)
        return {"participants": [{"numPmu": 8, "deferre": "PROTEGE_ANTERIEURS_POSTERIEURS"}]}
    monkeypatch.setattr(pmu, "get_json", fake)
    out = pmu.refresh_shoes(conn, "2026-12-14")
    assert calls == ["/programme/01122026/R1/C1/participants"] and out["shoes_corrected"] == 1
    assert conn.execute("SELECT shoes, shoes_raw FROM runners WHERE race_id='20261201_R1_C1'").fetchone()[:] == ("P4", "PROTEGE_ANTERIEURS_POSTERIEURS")
    assert pmu.refresh_shoes(conn, "2026-12-14")["shoes_reread_races"] == 0                       # déjà exacte : pas relue
    race = {"discipline": "ATTELE", "date": "2026-12-14"}
    assert export._shoe_change(conn, race, {"horse_key": "h", "shoes": "PA"})["kind"] == "REFERRE"  # plaqué 4 -> plaqué avant (exact)


def test_backfill_shoes_all_old_trot_races(conn, monkeypatch):
    from turf.collect import pmu
    for rid, d, disc in (("20261101_R1_C1", "2026-11-01", "ATTELE"), ("20261102_R2_C3", "2026-11-02", "MONTE"), ("20261102_R3_C1", "2026-11-02", "PLAT")):
        conn.execute("INSERT INTO races(race_id,date,discipline,status) VALUES(?,?,?,'SETTLED')", (rid, d, disc))
        conn.execute("INSERT INTO runners(race_id,num,horse_key,name,status,shoes) VALUES(?,1,'h','H','PARTANT','FERRE')", (rid,))
    conn.commit()
    seen = []
    monkeypatch.setattr(pmu, "get_json", lambda path: seen.append(path) or {"participants": [{"numPmu": 1, "deferre": "PROTEGE_ANTERIEURS"}]})
    out = pmu.backfill_shoes(conn, "2026-12-14")
    assert out["backfill_races"] == 2 and out["shoes_corrected"] == 2 and out["remaining"] == 0     # le plat n'est pas relu
    assert seen == ["/programme/02112026/R2/C3/participants", "/programme/01112026/R1/C1/participants"]   # plus récentes d'abord
    assert {r[0] for r in conn.execute("SELECT shoes FROM runners WHERE race_id<>'20261102_R3_C1'")} == {"PA"}
    assert pmu.backfill_shoes(conn, "2026-12-14")["backfill_races"] == 0                                # rien à refaire


def test_hippo_key_unifies_spellings():
    from turf import db
    assert db.hippo_key("PARIS-VINCENNES") == db.hippo_key("VINCENNES")
    assert db.hippo_key("GB-ASCOT") == db.hippo_key("ASCOT")
    assert db.hippo_key("AGON-COUTAINVILLE") == db.hippo_key("AGON COUTAINVILLE")
    assert db.hippo_key("LONGCHAMP") != db.hippo_key("CHANTILLY")


def test_sentinel_and_absurd_rk_are_ignored():
    from turf import db
    from turf.collect import pmu
    assert db.sane_rk(568.8) is None and db.sane_rk(148.8) is None and db.sane_rk(22.1) is None
    assert db.sane_rk(74.3) == 74.3
    assert pmu._rk_seconds(568800) is None and pmu._rk_seconds(74300) == 74.3


def test_rides_collect_day_keeps_every_status(tmp_path):
    from turf import rides
    from turf.collect import pmu

    prog = {"programme": {"reunions": [{"numOfficiel": 1, "hippodrome": {"libelleCourt": "Vincennes"}, "courses": [
        {"numOrdre": 1, "discipline": "ATTELE", "distance": 2100, "libelle": "PRIX TEST", "nombreDeclaresPartants": 4}]}]}}
    parts = {"participants": [
        {"nom": "ALPHA", "numPmu": 1, "driver": "J1", "entraineur": "T1", "ordreArrivee": 1},
        {"nom": "BETA", "numPmu": 2, "driver": "J2", "entraineur": "T2", "ordreArrivee": 2},
        {"nom": "GAMMA", "numPmu": 3, "driver": "J3", "entraineur": "T3", "incident": "DISQUALIFIE_ALLURE"},
        {"nom": "DELTA", "numPmu": 4, "driver": "J4", "entraineur": "T4", "statut": "NON_PARTANT"},
        {"nom": "EPSILON", "numPmu": 5, "driver": "J5", "entraineur": "T5"}]}

    class FakePMU:
        _ddmmyyyy = staticmethod(pmu._ddmmyyyy)
        parse_programme = staticmethod(pmu.parse_programme)
        parse_participants = staticmethod(pmu.parse_participants)

        @staticmethod
        def get_json(path):
            return parts if path.endswith("/participants") else prog

    c = rides.connect(tmp_path / "r.sqlite")
    nc, nr, ne = rides.collect_day(c, "2023-05-02", pmu=FakePMU)
    assert (nc, nr, ne) == (1, 5, 0)
    st = {r["name"]: (r["status"], r["place"], r["code"]) for r in c.execute("SELECT * FROM rides")}
    assert st["ALPHA"] == ("PARTANT", 1, "OK") and st["BETA"][1] == 2
    assert st["GAMMA"][0] == "PARTANT" and st["GAMMA"][1] is None and st["GAMMA"][2] == "DQ"
    assert st["DELTA"][0] == "NON_PARTANT"
    assert st["EPSILON"] == ("PARTANT", None, "OK")                       # non classé
    assert c.execute("SELECT n_partants, n_places FROM rides_races").fetchone()[:] == (4, 2)
    assert c.execute("SELECT MAX(n_partants) FROM rides").fetchone()[0] == 4
    left = rides.run(c, "2023-05-02", 1, 1, pmu=FakePMU)
    assert left == 0


def test_rides_run_survives_a_failing_day_and_gives_up(tmp_path):
    from turf import rides

    class BadPMU:
        @staticmethod
        def _ddmmyyyy(d):
            return d

        @staticmethod
        def get_json(path):
            raise ValueError("réponse vide")

    c = rides.connect(tmp_path / "r.sqlite")
    left = 1
    for _ in range(3):
        left = rides.run(c, "2023-05-02", 1, 1, pmu=BadPMU)
    assert left == 0                                                     # abandonné après 3 tentatives, la boucle ne tourne pas à l'infini
    assert c.execute("SELECT errors, attempts FROM rides_days").fetchone()[:] == (1, 3)


# ------------------------------------------------------------------------------------------------ mode parallèle (shadow)
def _rides_db(tmp_path, rows):
    """rows : (date, disc, jockey, trainer, place, code, n_partants, status)"""
    from turf import rides
    c = rides.connect(tmp_path / "rd.sqlite")
    for i, (d, disc, j, t, place, code, n, st) in enumerate(rows):
        c.execute("INSERT INTO rides VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (d, 1, i, 1, "X", disc, 2000, f"H{i}", f"H{i}", j, t, st, place, code, n))
    c.commit()
    return c


def test_shadow_snapshot_is_point_in_time_and_documents_denominators(tmp_path):
    from turf import shadow
    rows = [("2026-01-01", "PLAT", "A. MARTIN", "B. DUPONT", 1, "OK", 10, "PARTANT"),         # victoire
            ("2026-01-02", "PLAT", "A. MARTIN", "B. DUPONT", 3, "OK", 10, "PARTANT"),         # podium
            ("2026-01-03", "PLAT", "A. MARTIN", "B. DUPONT", None, "OK", 10, "PARTANT"),      # non classé : compté
            ("2026-01-04", "PLAT", "A. MARTIN", "B. DUPONT", None, "DQ", 10, "PARTANT"),      # disqualifié : donnée brute, hors taux
            ("2026-01-05", "PLAT", "A. MARTIN", "B. DUPONT", None, "OK", 10, "NON_PARTANT"),  # non-partant : jamais compté
            ("2026-01-10", "PLAT", "A. MARTIN", "B. DUPONT", 1, "OK", 10, "PARTANT"),         # le jour même de l'instantané : compté (<= as_of)
            ("2026-01-11", "PLAT", "A. MARTIN", "B. DUPONT", 1, "OK", 10, "PARTANT"),         # FUTUR : jamais compté
            ("2022-01-01", "PLAT", "A. MARTIN", "B. DUPONT", 1, "OK", 10, "PARTANT")]         # hors fenêtre de 3 ans
    rc = _rides_db(tmp_path, rows)
    meta = shadow.build_snapshot(rc, "2026-01-10", tmp_path / "s.sqlite")
    p = shadow.PeopleStats(tmp_path / "s.sqlite")
    n_all, n_inc, n, wins, pod, e1, e3, amb = p.get("J", "PLAT", shadow.nkey("ANTOINE MARTIN"))     # « A. MARTIN » et « ANTOINE MARTIN » = même clé
    assert (n_all, n_inc, n, wins, pod) == (5, 1, 4, 2, 3)
    assert e1 == pytest.approx(0.4) and e3 == pytest.approx(1.2) and meta["as_of"] == "2026-01-10"
    assert p.get("T", "ATTELE", shadow.nkey("B. DUPONT")) is None                              # discipline séparée


def test_shadow_homonyms_are_flagged(tmp_path):
    from turf import shadow
    rows = [("2026-01-01", "PLAT", "JEAN MARTIN", "T. X", 1, "OK", 10, "PARTANT"), ("2026-01-02", "PLAT", "JACQUES MARTIN", "T. X", 2, "OK", 10, "PARTANT"),
            ("2026-01-03", "PLAT", "L. DURAND", "T. X", 2, "OK", 10, "PARTANT"), ("2026-01-04", "PLAT", "LUC DURAND", "T. X", 2, "OK", 10, "PARTANT")]
    shadow.build_snapshot(_rides_db(tmp_path, rows), "2026-02-01", tmp_path / "s.sqlite")
    p = shadow.PeopleStats(tmp_path / "s.sqlite")
    assert p.get("J", "PLAT", shadow.nkey("JEAN MARTIN"))[-1] == 1                             # deux prénoms complets différents, même initiale
    assert p.get("J", "PLAT", shadow.nkey("L. DURAND"))[-1] == 0                               # abrégé + prénom complet compatibles : pas d'alerte


def test_shadow_smoothing_does_not_flatter_small_samples():
    from turf import shadow
    two = shadow.person_features((2, 0, 2, 2, 2, 0.2, 0.6, 0))              # 2 courses, 2 victoires
    big = shadow.person_features((200, 0, 200, 40, 80, 20.0, 60.0, 0))      # 200 courses, 20 % de victoires
    assert two["rate_win"] == 1.0 and two["smooth_win"] < 0.2               # taux brut 100 % mais lissé près du hasard (10 %)
    assert two["excess"] < 0.1 * (2 - 0.6) / 2 and two["excess"] < big["excess"] / 1.5      # 2 courses : moins de 10 % du signal brut
    assert shadow.person_features(None)["excess"] is None
    z = shadow.zscore([None, 0.1, 0.1, 0.3]); assert z[0] == 0 and z[3] > 0 and max(abs(z)) <= 3


def _shadow_setup(conn, tmp_path, snap_as_of="2026-12-30"):
    from turf import shadow
    synthetic.simulate(conn, "PLAT", days=4, races_per_day=1, predict_from=999, start="2026-12-31")
    rid, date = conn.execute("SELECT race_id, date FROM races ORDER BY date DESC LIMIT 1").fetchone()
    names = ["A. MARTIN", "B. DURAND", "C. LEROY", "D. PETIT"]
    for num, in conn.execute("SELECT num FROM runners WHERE race_id=?", (rid,)).fetchall():
        conn.execute("UPDATE runners SET jockey=?, trainer=?, odds=? WHERE race_id=? AND num=?",
                     (names[num % 4], names[(num + 1) % 4], 2.0 + num, rid, num))
    db.set_state(conn, "PLAT", "market_alpha", 0.5)
    conn.commit()
    rows = []
    for i, nm in enumerate(names):                                            # historique : A. MARTIN très bon, D. PETIT mauvais
        for k in range(40):
            place = 1 if (i == 0 and k % 3 == 0) else (2 if i == 0 else (None if i == 3 else 5))
            rows.append(("2026-%02d-%02d" % (6 + k // 28, 1 + k % 28), "PLAT", nm, nm, place, "OK", 10, "PARTANT"))
    rc = _rides_db(tmp_path, rows)
    sd = tmp_path / "shadow"; sd.mkdir()
    shadow.build_snapshot(rc, snap_as_of, sd / "people_stats.sqlite")
    return rid, date, sd


def test_shadow_with_zero_coefficients_reproduces_production(conn, tmp_path):
    import copy
    from turf import shadow
    rid, date, sd = _shadow_setup(conn, tmp_path)
    res = engine.analyse_race(conn, rid, store=False, use_gbm=False)
    snap = copy.deepcopy(res)
    info = {r["num"]: dict(r) for r in conn.execute("SELECT num, jockey, trainer, horse_key FROM runners WHERE race_id=?", (rid,))}
    people = shadow.PeopleStats(sd / "people_stats.sqlite")
    zero = {"PLAT": {"a_jockey": 0.0, "a_trainer": 0.0}}
    head, rows = shadow.compute(res, people, info, zero, res["race"])
    for r, d in zip(rows, res["runners"]):
        assert r["p_win_new"] == pytest.approx(d["p_win"], abs=1e-9) and r["p_pub_new"] == pytest.approx(d["p_pub"], abs=1e-9)
    assert head["all_priced"] == 1 and head["market_alpha"] == 0.5
    head, rows = shadow.compute(res, people, info, {"PLAT": {"a_jockey": 0.3, "a_trainer": 0.1}}, res["race"])
    assert sum(r["p_pub_new"] for r in rows) == pytest.approx(1.0) and any(abs(r["p_pub_new"] - r["p_pub_cur"]) > 1e-4 for r in rows)
    assert res == snap                                                         # le résultat de production n'a pas bougé d'un octet
    good = next(r for r in rows if r["j_key"] == shadow.nkey("A. MARTIN") and r["j_n"] == 40)
    assert good["j_rate_podium"] == 1.0 and good["j_smooth_podium"] < 1.0 and good["j_excess"] > 0   # lissage : jamais le taux brut


def test_shadow_record_writes_only_its_own_base_and_guards_leak_and_start(conn, tmp_path, monkeypatch):
    from turf import shadow
    rid, date, sd = _shadow_setup(conn, tmp_path)
    res = engine.analyse_race(conn, rid, store=False, use_gbm=False)
    before_pred = conn.execute("SELECT COUNT(*) FROM predictions").fetchone()[0]
    assert shadow.record(conn, res, rid, now_ms=1, shadow_dir=sd) == "ok"
    sc = shadow.connect(sd / "shadow.sqlite")
    h = sc.execute("SELECT * FROM shadow_races WHERE race_id=?", (rid,)).fetchone()
    assert h["stats_as_of"] < h["date"] and h["shadow_version"] == shadow.SHADOW_VERSION and h["engine_version"] and h["calc_ts"]
    n = sc.execute("SELECT COUNT(*) FROM shadow_runners WHERE race_id=?", (rid,)).fetchone()[0]
    assert n == len(res["runners"]) and conn.execute("SELECT COUNT(*) FROM predictions").fetchone()[0] == before_pred
    assert shadow.record(conn, res, rid, now_ms=1, shadow_dir=sd) == "ok"      # republié : la ligne est remplacée, pas dupliquée
    assert sc.execute("SELECT COUNT(*) FROM shadow_races").fetchone()[0] == 1
    # garde anti-fuite : instantané daté du jour de la course (ou après) => rien n'est enregistré
    from turf import shadow as sh
    rc2 = _rides_db(tmp_path / "x" if (tmp_path / "x").mkdir() is None else tmp_path, [("2026-12-31", "PLAT", "A. MARTIN", "B. DURAND", 1, "OK", 10, "PARTANT")])
    sd2 = tmp_path / "shadow2"; sd2.mkdir()
    sh.build_snapshot(rc2, date, sd2 / "people_stats.sqlite")
    assert "non antérieur" in sh.record(conn, res, rid, now_ms=1, shadow_dir=sd2)
    assert not (sd2 / "shadow.sqlite").exists()
    # course commencée : rien n'est enregistré
    res2 = dict(res); res2["race"] = {**res["race"], "start_ts": 1000}
    assert "commencée" in sh.record(conn, res2, rid, now_ms=2000, shadow_dir=sd)
    assert sh.record(conn, res, rid, shadow_dir=None) == "inactif"
    # discipline hors périmètre : jamais d'obstacle ni de monté
    res3 = dict(res); res3["race"] = {**res["race"], "discipline": "MONTE"}
    assert sh.record(conn, res3, rid, now_ms=1, shadow_dir=sd) == "hors périmètre"


def test_shadow_hook_leaves_published_files_identical(conn, tmp_path, monkeypatch):
    import datetime as _dt
    from turf import shadow
    rid, date, sd = _shadow_setup(conn, tmp_path, snap_as_of="2026-12-30")
    soon = int((_dt.datetime.now(_dt.timezone.utc).timestamp() + 3600) * 1000)
    conn.execute("UPDATE races SET status='SCHEDULED', start_ts=?", (soon,))
    conn.execute("UPDATE runners SET finish_pos=NULL")
    conn.execute("DELETE FROM predictions"); conn.commit()
    monkeypatch.delenv("TURF_SHADOW_DIR", raising=False)
    export.export_day(conn, date, out=tmp_path / "a", predict=True)
    pa = conn.execute("SELECT race_id,num,p_win,p_pub,rank,heur_score,z_json FROM predictions ORDER BY race_id,num").fetchall()
    conn.execute("DELETE FROM predictions"); conn.commit()
    monkeypatch.setenv("TURF_SHADOW_DIR", str(sd))
    export.export_day(conn, date, out=tmp_path / "b", predict=True)
    pb = conn.execute("SELECT race_id,num,p_win,p_pub,rank,heur_score,z_json FROM predictions ORDER BY race_id,num").fetchall()
    assert [tuple(r) for r in pa] == [tuple(r) for r in pb]
    fa = sorted((tmp_path / "a" / "races").glob("*.json")); fb = sorted((tmp_path / "b" / "races").glob("*.json"))
    assert [f.name for f in fa] == [f.name for f in fb] and fa
    assert all(x.read_bytes() == y.read_bytes() for x, y in zip(fa, fb))       # publication identique à l'octet près
    assert shadow.connect(sd / "shadow.sqlite").execute("SELECT COUNT(*) FROM shadow_races").fetchone()[0] >= 1
    # une panne de l'ombre ne bloque jamais la publication
    monkeypatch.setattr(shadow, "record", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("panne")))
    export.export_day(conn, date, out=tmp_path / "c", predict=True)
    assert (tmp_path / "c" / "races" / f"{rid}.json").read_bytes() == (tmp_path / "a" / "races" / f"{rid}.json").read_bytes()


def test_shadow_report_metrics_and_verdict(tmp_path):
    from turf import shadow_report as sr
    rng = __import__("random").Random(4)
    races = []
    for i in range(120):
        n = 8; w = rng.randrange(n)
        base = [1.0] * n; base[w] = 2.0
        cur = [x / sum(base) for x in base]
        sharp = [3.0 if j == w else 1.0 for j in range(n)]
        new = [x / sum(sharp) for x in sharp]
        pos = [1 if j == w else (j + 2 if j < w else j + 1) for j in range(n)]
        rows = [{"p_pub_cur": cur[j], "p_pub_new": new[j], "p_win_cur": cur[j], "p_win_new": new[j]} for j in range(n)]
        races.append({"rid": f"r{i}", "rows": rows, "pos": pos})
    same = [{**r, "rows": [{**x, "p_pub_new": x["p_pub_cur"], "p_win_new": x["p_win_cur"]} for x in r["rows"]]} for r in races]
    c0 = sr.compare(same, "p_pub")
    assert all(abs(m["gain"]) < 1e-12 for m in c0["metrics"].values())             # mêmes probabilités => gain nul exact
    c1 = sr.compare(races, "p_pub")
    assert c1["metrics"]["ll"]["gain"] > 0 and c1["metrics"]["ll"]["ic95"][0] > 0
    assert sr.verdict(c1, 120).startswith("EN COURS")                              # sous 300 courses : jamais de conclusion
    assert sr.verdict(c1, 300).startswith("AMÉLIORATION CONFIRMÉE")
    assert sr.verdict(c0, 300).startswith("NON CONFIRMÉE")


def test_shadow_independent_verification_matches_snapshot(tmp_path):
    from turf import shadow, shadow_report as sr
    rows = [("2026-03-%02d" % (1 + k), "PLAT", "A. MARTIN", "B. DUPONT", 1 if k % 4 == 0 else (None if k % 5 == 0 else 6), "DQ" if k % 5 == 0 and k % 4 else "OK", 10, "PARTANT") for k in range(20)]
    rc = _rides_db(tmp_path, rows)
    shadow.build_snapshot(rc, "2026-03-15", tmp_path / "s.sqlite")
    rec = shadow.PeopleStats(tmp_path / "s.sqlite")
    n_all, n_inc, n, w, pod = rec.get("J", "PLAT", shadow.nkey("A. MARTIN"))[:5]
    row = {"num": 1, "j_key": shadow.nkey("A. MARTIN"), "t_key": shadow.nkey("B. DUPONT"), "j_n_all": n_all, "j_n_inc": n_inc, "j_n": n, "j_wins": w, "j_podiums": pod,
           "t_n_all": n_all, "t_n_inc": n_inc, "t_n": n, "t_wins": w, "t_podiums": pod}
    race = {"rid": "r", "disc": "PLAT", "date": "2026-03-16", "row": {"stats_as_of": "2026-03-15"}, "rows": [row]}
    assert sr._verify([race], tmp_path / "rd.sqlite")["ecarts"] == 0
    race["rows"] = [{**row, "j_wins": w + 1}]                                       # un cumul falsifié est détecté
    assert sr._verify([race], tmp_path / "rd.sqlite")["ecarts"] == 1


# ------------------------------------------------------------------------------------------------ case « déjà gagné ici avec ce jockey »
def test_combos_block_counts_only_past_wins_and_flags_shoes(conn, tmp_path):
    from turf import combos
    synthetic.simulate(conn, "ATTELE", days=2, races_per_day=1, predict_from=999, start="2026-12-20")
    rid, date = conn.execute("SELECT race_id, date FROM races ORDER BY date DESC LIMIT 1").fetchone()
    conn.execute("UPDATE races SET hippodrome='PARIS-VINCENNES', distance=2700 WHERE race_id=?", (rid,))
    nums = [r[0] for r in conn.execute("SELECT num FROM runners WHERE race_id=? ORDER BY num", (rid,))]
    hk = {n: conn.execute("SELECT horse_key FROM runners WHERE race_id=? AND num=?", (rid, n)).fetchone()[0] for n in nums}
    conn.execute("UPDATE runners SET jockey='A. MARTIN', trainer='B. DURAND', shoes='D4' WHERE race_id=? AND num=?", (rid, nums[0]))
    conn.execute("UPDATE runners SET jockey='C. LEROY', trainer='D. PETIT', shoes='FERRE' WHERE race_id=? AND num=?", (rid, nums[1]))
    # nos propres données : la victoire du cheval 1 ici, ferré à l'époque
    conn.execute("INSERT INTO races(race_id,date,hippodrome,name,discipline,distance,status) VALUES('old','2026-06-01','VINCENNES','X','ATTELE',2700,'SETTLED')")
    conn.execute("INSERT INTO runners(race_id,num,horse_key,name,jockey,shoes,status,finish_pos) VALUES('old',1,?,?,?,?,?,?)", (hk[nums[0]], "H", "ANTOINE MARTIN", "FERRE", "PARTANT", 1))
    conn.commit()
    R = lambda d, h, j, t, hip, dist, place, code="OK": (d, h, j, t, hip, dist, place, code)
    rows = [R("2026-06-01", hk[nums[0]], "A. MARTIN", "B. DURAND", "VINCENNES", 2700, 1), R("2026-07-01", hk[nums[0]], "A. MARTIN", "B. DURAND", "PARIS-VINCENNES", 2100, 4),
            R("2026-08-01", hk[nums[0]], "A. MARTIN", "B. DURAND", "VINCENNES", 2700, None, "DQ"),            # incident : ni victoire ni course comptée
            R(date, hk[nums[0]], "A. MARTIN", "B. DURAND", "VINCENNES", 2700, 1),                          # le jour même : jamais compté
            R("2026-12-30", hk[nums[0]], "A. MARTIN", "B. DURAND", "VINCENNES", 2700, 1),                  # futur : jamais compté
            R("2026-05-01", hk[nums[1]], "Z. AUTRE", "D. PETIT", "VINCENNES", 2100, 1)]                    # a gagné ici mais avec un autre jockey
    rc = _rides_db(tmp_path, [(d, "ATTELE", j, t, p, c, 10, "PARTANT") for d, h, j, t, hip, dist, p, c in rows])
    for i, (d, h, j, t, hip, dist, p, c) in enumerate(rows):
        rc.execute("UPDATE rides SET horse_key=?, hippodrome=?, distance=? WHERE course=?", (h, hip, dist, i))
    rc.commit()
    meta = combos.build(rc, tmp_path / "c.sqlite")
    res = engine.analyse_race(conn, rid, store=False, use_gbm=False)
    for d in res["runners"]:
        d["shoe_change"] = None
    from turf.features import race_inputs
    race, rn = race_inputs(conn, rid)
    b = combos.analyse(conn, race, rn, res["runners"], path=tmp_path / "c.sqlite")
    assert b["status"] == "ok" and [e["num"] for e in b["top3"]] == [nums[0]]
    j = b["top3"][0]["jockey_here"]
    assert (j["n"], j["wins"], j["podiums"], j["wins_same_dist"], j["last_win"]) == (2, 1, 1, 1, "2026-06-01")      # 2 courses sans incident, 1 victoire avant le jour
    assert b["top3"][0]["trainer_here"]["wins"] == 1 and b["top3"][0]["any_jockey_here"]["wins"] == 1
    t = b["track"][0]
    assert (t["num"], t["n"], t["podiums"], t["wins"]) == (nums[0], 2, 1, 1) and t["shoe"]["today"] == "D4"
    sh = b["top3"][0]["shoe"]
    assert sh["today"] == "D4" and sh["at_win"] == "FERRE" and sh["at_win_label"] == "ferré"          # déferré aujourd'hui, ferré lors de la victoire
    conn.execute("UPDATE runners SET shoes='D4' WHERE race_id='old'")            # placé ici seulement déferré…
    conn.execute("UPDATE runners SET shoes='FERRE' WHERE race_id=? AND num=?", (rid, nums[0]))   # …et ferré aujourd'hui : écarté
    race2, rn2 = race_inputs(conn, rid)
    assert combos.analyse(conn, race2, rn2, res["runners"], path=tmp_path / "c.sqlite")["track"] == []
    conn.execute("UPDATE runners SET shoes='FERRE' WHERE race_id='old'")         # placé ici ferré, déferré aujourd'hui : prioritaire
    conn.execute("UPDATE runners SET shoes='D4' WHERE race_id=? AND num=?", (rid, nums[0]))
    race3, rn3 = race_inputs(conn, rid)
    assert combos.analyse(conn, race3, rn3, res["runners"], path=tmp_path / "c.sqlite")["track"][0]["priority"] is True
    import os                                                               # ancienne ferrure inconnue chez nous, lue sur ZEturf pour la même date : en tête
    from turf import horspmu
    conn.execute("UPDATE runners SET shoes=NULL WHERE race_id='old'")
    assert combos.analyse(conn, race3, rn3, res["runners"], path=tmp_path / "c.sqlite")["track"][0]["priority"] is False
    zp = horspmu.connect(tmp_path / "p.sqlite")
    zp.execute("INSERT INTO zrides VALUES(?,?,?,?,?,?,?,?,?,?)", ("2026-06-01", "VINCENNES", 1, 1, "ATTELE", 2700, hk[nums[0]], "Martin Dupont Ant.", 1, "FERRE"))
    zp.commit()
    os.environ["TURF_HORSPMU"] = str(tmp_path / "p.sqlite")
    try:
        t1 = combos.analyse(conn, race3, rn3, res["runners"], path=tmp_path / "c.sqlite")["track"][0]
    finally:
        del os.environ["TURF_HORSPMU"]
    assert t1["priority"] is True and (t1["n"], t1["podiums"]) == (2, 1)      # même course : jamais comptée deux fois
    conn.execute("UPDATE runners SET shoes='FERRE' WHERE race_id='old'")
    hp_db = tmp_path / "h.sqlite"                                              # une place hors PMU s'ajoute au compte, une date déjà PMU jamais deux fois
    from turf import horspmu
    zc = horspmu.connect(hp_db)
    zc.executemany("INSERT INTO zrides VALUES(?,?,?,?,?,?,?,?,?,?)", [(d, "VINCENNES", 1, 1, "ATTELE", 2700, hk[nums[0]], "Martin Dupont Ant.", 3, "FERRE")
                                                                    for d in ("2026-05-15", "2026-06-01")])
    zc.commit()
    import os
    os.environ["TURF_HORSPMU"] = str(hp_db)
    try:
        t2 = combos.analyse(conn, race, rn, res["runners"], path=tmp_path / "c.sqlite")["track"][0]
    finally:
        del os.environ["TURF_HORSPMU"]
    assert (t2["n"], t2["podiums"], t2["wins"]) == (3, 2, 1)
    assert b["duos"] == []                                              # base non antérieure au jour (as_of = futur) : aucun duo affiché, jamais de fuite
    combos.build(rc, tmp_path / "d.sqlite", as_of="2026-12-20")        # as_of strictement avant le jour : ni le jour même ni le futur
    b2 = combos.analyse(conn, race, rn, res["runners"], path=tmp_path / "d.sqlite")
    assert all(e["all"]["pod_rate"] >= 0.45 for e in b2["duos"]) and len(b2["duos"]) <= 5
    d1 = {e["num"]: e for e in b2["duos"]}[nums[0]]["all"]
    assert (d1["n"], d1["wins"], d1["podiums"]) == (2, 1, 1)           # 3 courses dont 1 incident écarté
    assert abs(d1["win_smooth"] - (1 + 30 * d1["win_expected"]) / 32) < 1e-9 and d1["win_smooth"] < d1["win_rate"]   # lissage vers le taux normal
    assert {e["num"]: e for e in b2["duos"]}[nums[0]]["here"]["n"] == 2
    assert combos.analyse(conn, race, rn, res["runners"], path=tmp_path / "absent.sqlite") == {"status": "absent"}
    snap = json.dumps(res["runners"], default=str)
    combos.analyse(conn, race, rn, res["runners"], path=tmp_path / "c.sqlite")
    assert json.dumps(res["runners"], default=str) == snap                                             # lecture seule


def test_combos_block_does_not_change_the_prediction_files(conn, tmp_path, monkeypatch):
    import datetime as _dt
    from turf import combos
    synthetic.simulate(conn, "PLAT", days=2, races_per_day=1, predict_from=999, start="2026-12-20")
    rid, date = conn.execute("SELECT race_id, date FROM races ORDER BY date DESC LIMIT 1").fetchone()
    conn.execute("UPDATE races SET status='SCHEDULED', start_ts=?", (int((_dt.datetime.now(_dt.timezone.utc).timestamp() + 3600) * 1000),))
    conn.execute("UPDATE runners SET finish_pos=NULL"); conn.execute("DELETE FROM predictions"); conn.commit()
    export.export_day(conn, date, out=tmp_path / "a", predict=True)
    monkeypatch.setattr(combos, "analyse", lambda *a, **k: {"status": "ok", "top3": [], "others": [], "as_of": "x"})
    conn.execute("DELETE FROM predictions"); conn.commit()
    export.export_day(conn, date, out=tmp_path / "b", predict=True)
    a = json.loads((tmp_path / "a" / "races" / f"{rid}.json").read_text()); b = json.loads((tmp_path / "b" / "races" / f"{rid}.json").read_text())
    assert "combos" in a and "combos" in b
    a.pop("combos"); b.pop("combos")
    assert a == b                                                                                      # tout le reste (pronostic, probabilités, classements) identique
    monkeypatch.setattr(combos, "analyse", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("panne")))
    export.export_day(conn, date, out=tmp_path / "c", predict=True)                                    # une panne du bloc ne bloque pas la publication
    assert json.loads((tmp_path / "c" / "races" / f"{rid}.json").read_text())["combos"]["status"] == "error"


def test_bilan_counts_only_french_races_from_2026_12_22(conn, tmp_path):
    from turf import report
    synthetic.simulate(conn, "PLAT", days=4, races_per_day=2, predict_from=0, start="2026-12-19")
    conn.execute("UPDATE races SET status='SETTLED'"); conn.commit()
    ids = [r[0] for r in conn.execute("SELECT race_id FROM races ORDER BY date, race_id")]
    old = [r[0] for r in conn.execute("SELECT race_id FROM races WHERE date<'2026-12-22'")]
    new = [r[0] for r in conn.execute("SELECT race_id FROM races WHERE date>='2026-12-22'")]
    assert old and len(new) >= 2
    conn.execute("UPDATE races SET country='ARG'"); conn.commit()                       # tout étranger
    ex = db.bilan_excluded(conn)
    assert ex == set(new)                                                                # avant le 22/12 : rien n'est écarté
    conn.execute("UPDATE races SET country='FRA' WHERE race_id=?", (new[0],))
    conn.execute("UPDATE races SET country=NULL WHERE race_id=?", (new[1],)); conn.commit()
    assert db.bilan_excluded(conn) == set(new[2:])                                       # FRA et pays inconnu conservés
    out = report.build(conn)                                                             # ne plante pas, filtre appliqué
    assert isinstance(out["disciplines"], dict)
    n_all = conn.execute("SELECT COUNT(*) FROM race_metrics").fetchone()[0]
    n_rep = sum(d["races_scored"] for d in out["disciplines"].values())
    assert n_rep == n_all - conn.execute("SELECT COUNT(*) FROM race_metrics WHERE race_id IN %s" % db.BILAN_EXCL_SQL).fetchone()[0]
    p = pmu.parse_programme({"programme": {"reunions": [{"numOfficiel": 1, "pays": {"code": "arg"}, "hippodrome": {"libelleCourt": "X"},
         "courses": [{"numOrdre": 1, "discipline": "PLAT", "distance": 1400}]}]}}, "2026-12-22")
    assert p[0]["country"] == "ARG"


def test_horspmu_same_driver_is_strict():
    from turf.horspmu import same_driver
    assert same_driver("J. BENNASAR R.", "Bennasar Riera Jos.") and same_driver("G. ANDREU", "Andreu Adrover G.")
    assert same_driver("M. MESTRE", "Mestre Suner M.") and same_driver("S. POCOVI", "Pocovi Mme S.")
    assert same_driver("J. MESTRE", "Mestre Rossello Juan")
    assert not same_driver("F. BENNASAR", "Bennasar Riera Jos.") and not same_driver("G. ANDREU", "Andreu Adrover Mme Fra.")
    assert not same_driver("J. BENNASAR M.", "Bennasar Riera Jos.") and not same_driver("", "Bennasar Riera Jos.")


def test_horspmu_collects_only_non_pmu_finished_races(tmp_path, monkeypatch):
    import sqlite3, datetime as dt
    from turf import horspmu
    from turf.collect import zeturf as Z
    day = "2026-11-22"
    rc = sqlite3.connect(":memory:")
    rc.execute("CREATE TABLE rides_races(date TEXT, hippodrome TEXT, course INTEGER)")
    rc.executemany("INSERT INTO rides_races VALUES(?,?,?)", [("2026-01-01", "SON PARDO", 1), (day, "SON PARDO", 2)])
    pages = {f"/fr/resultats-et-rapports-du-jour/{day}": f'"/fr/reunion-du-jour/{day}/R5-son-pardo" "/fr/reunion-du-jour/{day}/R6-inconnu"',
             f"/fr/reunion-du-jour/{day}/R5-son-pardo": f'"/fr/course-du-jour/{day}/R5C1-a" "/fr/course-du-jour/{day}/R5C2-b"',
             f"/fr/course-du-jour/{day}/R5C1-a": "page"}
    runners = [{"num": n, "horse_key": f"H{n}", "jockey": "Bennasar Riera Jos.", "shoes": "FERRE"} for n in (1, 2, 3)]
    runners[2]["shoes"] = "D4"
    monkeypatch.setattr(Z, "parse_race", lambda html, d, r, c: ({"discipline": "ATTELE", "distance": 2150}, runners, [2, 1]) if html else None)
    c = horspmu.connect(tmp_path / "h.sqlite")
    got = horspmu.run(c, rc, 1, end=dt.date.fromisoformat(day), get=lambda p: pages.get(p, ""))
    assert got["courses"] == 1                                   # page de la course 2 vide ; la piste inconnue est ignorée
    assert horspmu.rides_for(tmp_path / "h.sqlite", "H1", "SONPARDO", "2026-12-22", "J. BENNASAR R.") == [(day, 2, "FERRE")]
    assert horspmu.rides_for(tmp_path / "h.sqlite", "H1", "SONPARDO", day, "J. BENNASAR R.") == []          # jamais le jour même
    assert c.execute("SELECT done FROM zdays WHERE date=?", (day,)).fetchone() == (1,)


def test_horspmu_page_without_any_icon_gives_unknown_shoes(tmp_path, monkeypatch):
    import sqlite3
    from turf import horspmu
    from turf.collect import zeturf as Z
    day = "2026-11-22"
    rc = sqlite3.connect(":memory:")
    rc.execute("CREATE TABLE rides_races(date TEXT, hippodrome TEXT, course INTEGER)")
    rc.execute("INSERT INTO rides_races VALUES(?,?,?)", (day, "SON PARDO", 1))           # course déjà au PMU : lue quand même, pour la ferrure
    pages = {f"/fr/resultats-et-rapports-du-jour/{day}": f'"/fr/reunion-du-jour/{day}/R5-son-pardo"',
             f"/fr/reunion-du-jour/{day}/R5-son-pardo": f'"/fr/course-du-jour/{day}/R5C1-a"', f"/fr/course-du-jour/{day}/R5C1-a": "page"}
    runners = [{"num": 1, "horse_key": "H1", "jockey": "Bennasar Riera Jos.", "shoes": "FERRE"}]
    monkeypatch.setattr(Z, "parse_race", lambda html, d, r, c: ({"discipline": "ATTELE", "distance": 2150}, runners, [1]))
    c = horspmu.connect(tmp_path / "h.sqlite")
    assert horspmu.collect_day(c, rc, day, lambda p: pages.get(p, "")) == (1, True)
    assert horspmu.rides_for(tmp_path / "h.sqlite", "H1", "SONPARDO", "2026-12-22", "J. BENNASAR R.") == [(day, 1, None)]


def test_hippo_alias_applies_to_plat_only(conn):
    from turf import features
    assert db.HIPPO_ALIAS_DISCS == ("PLAT",)
    assert db.track_key("TOULOUSE", "PLAT") == db.track_key("LA CEPIERE", "PLAT")
    assert db.track_key("CAGNES-SUR-MER", "PLAT") == db.track_key("CAGNES/MER", "PLAT")
    for d in ("ATTELE", "MONTE", "OBSTACLE", None):                                       # ailleurs : calcul inchangé
        assert db.track_key("TOULOUSE", d) == db.hippo_key("TOULOUSE") != db.track_key("LA CEPIERE", d)
    assert db.track_key("DEAUVILLE-CLAIREFONTAINE", "PLAT") != db.track_key("DEAUVILLE", "PLAT")   # deux pistes différentes
    alias = db._HIPPO_ALIAS
    assert not set(alias.values()) & set(alias)                                           # jamais de chaîne d'alias
    assert all(db.hippo_key(k) == k for k in alias) and all(db.hippo_key(v) == v for v in alias.values())
    # la variable « affinité hippodrome » retrouve l'historique écrit autrement, en plat seulement ; jamais le jour même
    for disc, found in (("PLAT", True), ("ATTELE", False)):
        rid = f"r_{disc}"
        conn.execute("INSERT INTO races(race_id,date,hippodrome,name,discipline,distance,status) VALUES(?,?,?,?,?,?,'SCHEDULED')", (rid, "2026-12-20", "LA CEPIERE", "X", disc, 2000))
        for n in (1, 2, 3):
            conn.execute("INSERT INTO runners(race_id,num,horse_key,name,status) VALUES(?,?,?,?,'PARTANT')", (rid, n, f"{disc}{n}", f"H{n}"))
        for day in ("2026-10-01", "2026-12-20"):
            db.store_hist(conn, {"hist_id": f"{disc}|{day}", "date": day, "hippodrome": "TOULOUSE", "name": f"P{day}", "discipline": disc, "distance": 2000, "field_size": 10},
                          [{"horse_key": f"{disc}{n}", "place": n, "code": "OK"} for n in (1, 2)])
        conn.commit()
        race, rn = features.race_inputs(conn, rid)
        raw, lines_ = features.build_raw(conn, race, rn)
        assert (raw[1]["track_apt"] is not None) is found and raw[3]["track_apt"] is None
        if disc == "PLAT":
            assert {m["date"] for m in lines_["direct"]} <= {"2026-10-01"}


@pytest.mark.parametrize("cmd", ["morning", "odds"])
def test_late_arrivals_of_previous_day_are_fetched(conn, monkeypatch, tmp_path, cmd):
    """Réunions américaines finies après minuit (Paris) : l'arrivée de la VEILLE est encore demandée, sans toucher au pronostic gardé."""
    import datetime as dt
    from zoneinfo import ZoneInfo
    from turf import cli, config
    from turf.collect import sources, zeturf
    today = dt.datetime.now(ZoneInfo("Europe/Paris")).date()
    yest = (today - dt.timedelta(days=1)).isoformat()
    rid = yest.replace("-", "") + "_R11_C12"
    conn.execute("INSERT INTO races(race_id,date,reunion,course,hippodrome,name,discipline,distance,status,source,start_ts) "
                 "VALUES(?,?,11,12,'VALPARAISO','PREMIO','PLAT',1100,'SCHEDULED','ZETURF',?)", (rid, yest, int((dt.datetime.now().timestamp() - 7200) * 1000)))
    for n in (1, 2, 3):
        conn.execute("INSERT INTO runners(race_id,num,horse_key,name,status) VALUES(?,?,?,?,'PARTANT')", (rid, n, f"H{n}", f"H{n}"))
        conn.execute("INSERT INTO predictions(race_id,num,p_win,rank) VALUES(?,?,?,?)", (rid, n, 0.5 / n, n))
    conn.commit()
    before = [tuple(r) for r in conn.execute("SELECT * FROM predictions")]
    asked = []
    def fake_day(c, date, history=True, store=True, wanted=None):
        asked.append((date, wanted))
        for n, pos in ((3, 1), (1, 2), (2, 3)):
            c.execute("UPDATE runners SET finish_pos=? WHERE race_id=? AND num=?", (pos, rid, n))
        c.commit(); return {}
    monkeypatch.setattr(zeturf, "collect_day", fake_day)
    monkeypatch.setattr(sources, "collect_all", lambda c, d, history=True: {})
    for f in ("collect_results", "collect_day", "refresh_shoes", "refresh_arrivals"):
        monkeypatch.setattr(pmu, f, lambda *a, **k: {})
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "t.sqlite")
    monkeypatch.setattr(config, "EXPORT_DIR", tmp_path / "out")
    cli.main([cmd])
    assert asked == [(yest, {rid})]
    race = json.loads((tmp_path / "out" / "races" / f"{rid}.json").read_text())
    assert {r["num"]: r["finish_pos"] for r in race["runners"]} == {1: 2, 2: 3, 3: 1}
    assert [tuple(r) for r in conn.execute("SELECT * FROM predictions")] == before


def test_watch_is_information_only():
    """« À surveiller » : attelé seulement, cote 8-25, 7e ou plus loin, 3 signaux au moins ; ne modifie rien des chevaux reçus."""
    import copy
    from turf import outsider
    good = {"place_rate": 1.0, "dist_apt": 1.0, "trainer_rate": 1.0}
    rn = [{"num": n, "name": f"H{n}", "rank": n, "odds": o, "role": role, "p_win": 0.02, "odds_trend": None}
          for n, o, role in ((1, 3.0, "BASE"), (6, 12.0, None), (7, 17.0, None), (8, 24.9, "TOCARD"), (9, 25.0, None), (10, 7.9, None), (11, 15.0, "OUTSIDER"), (12, 15.0, None), (13, 15.0, None), (14, None, None))]
    z = {d["num"]: dict(good) for d in rn}
    z[12] = {"place_rate": 1.0, "dist_apt": 1.0}                                       # 2 signaux : non
    z[13]["dq_rate"] = -1.0                                                            # fautes fréquentes : écarté
    info = {d["num"]: {"nb_races": 9} for d in rn}
    before = copy.deepcopy((rn, z, info))
    w = outsider.watch({"discipline": "ATTELE"}, rn, z, info)
    assert w["status"] == "ok" and [c["num"] for c in w["candidates"]] == [7, 8] and len(w["candidates"][0]["signals"]) == 3
    assert (rn, z, info) == before
    for d in ("PLAT", "MONTE", "OBSTACLE"):
        assert outsider.watch({"discipline": d}, rn, z, info) is None
    assert outsider.watch({"discipline": "ATTELE"}, [{**d, "odds": None} for d in rn], z, info) == {"status": "no_odds", "candidates": []}


def test_foreign_odds_are_display_only(conn, tmp_path):
    """Cotes ZEturf (Canalturf) des courses hors PMU : bonnes courses, bons chevaux, et aucune influence sur ce qui est publié par ailleurs."""
    import datetime as dt, json
    from turf import export, db
    from turf.collect import canalturf as ct, zeturf
    meta, runners, _ = zeturf.parse_race((FX / "zeturf_race.html").read_text(), "2026-12-08", 10, 7)
    now = dt.datetime(2026, 12, 8, 15, 0, tzinfo=dt.timezone.utc)
    meta["start_ts"] = int((now + dt.timedelta(hours=2)).timestamp() * 1000)
    late = {**meta, "race_id": "20261208_R10_C8", "course": 8, "start_ts": int((now + dt.timedelta(hours=5)).timestamp() * 1000)}
    db.upsert(conn, "races", meta); db.upsert(conn, "races", late)
    for r in runners:
        db.upsert(conn, "runners", r); db.upsert(conn, "runners", {**r, "race_id": late["race_id"]})
    conn.commit()
    row = lambda c: (f'<a class="x" href="https://www.canalturf.com/pronostics-PMU/2026-12-08/h/42{c}_prix-x.html"><div class="row"><div class="col-xs-2">'
                     f'<span class="badge badge-primary">{c}</span></div></div></a>')
    listing = f'<h2>Réunion 1 - PAU</h2>{row(7)}<h2>Réunion 10 - CHILE</h2>{row(7).replace("427_", "999_")}{row(8)}'
    assert ct.parse_day(listing, "2026-12-08")[(10, 7)] == "cotes/2026-12-08/h/999_prix-x.html"
    n = len(runners)
    page = lambda o, nm=lambda s: s: "".join(f'<span class="badge badge-primary">{r["num"]}</span><strong> {nm(r["name"])}</strong></p><p><strong>Cote à 00h00 :</strong><br/>'
                                           f'PMU : 2.0<br/>ZEturf : {o}<br/></p>' for r in runners)
    asked = []

    class Site:
        headers = {}
        def __init__(self, odds): self.odds = odds
        def get(self, url, timeout=None):
            asked.append(url)
            text = listing if "liste_pronostics" in url else self.odds
            return type("R", (), {"text": text, "raise_for_status": lambda s: None})()
    out = lambda d: json.loads((tmp_path / d / "races" / f"{meta['race_id']}.json").read_text())
    export.export_day(conn, "2026-12-08", out=tmp_path / "a", predict=False)
    assert out("a")["ze_odds"] is None
    assert ct.refresh(conn, now, Site(page("300.0")), 0)["no_market"] == 1                       # personne n'a misé : rien d'affiché
    assert ct.refresh(conn, now, Site(page(round(n * 0.8, 1), lambda s: "AUTRE " + s)), 0)["ze_odds"] == 0   # chevaux différents : écarté
    asked.clear()
    assert ct.refresh(conn, now, Site(page(round(n * 0.8, 1))), 0) == {"ze_odds": 1, "wanted": 1, "no_market": 0}
    assert len(asked) == 2 and asked[1].endswith("999_prix-x.html")                              # la course qui part dans 5 h n'est pas demandée
    before = [tuple(r) for r in conn.execute("SELECT * FROM runners")]
    export.export_day(conn, "2026-12-08", out=tmp_path / "b", predict=False)
    a, b = out("a"), out("b")
    z = b.pop("ze_odds"); a.pop("ze_odds")
    assert z["odds"] == {str(r["num"]): round(n * 0.8, 1) for r in runners} and z["at"].startswith("2026-12-08T15:00")
    assert a == b and all(r["odds"] is None for r in b["runners"])                               # rien d'autre ne change
    assert [tuple(r) for r in conn.execute("SELECT * FROM runners")] == before


def test_expert_tournament_includes_horses_that_beat_the_favourite(conn):
    """Tournoi : les chevaux qui ont battu le 1er favori (direct ou indirect) y jouent tous leurs duels et restent tous visibles ; sens des lignes exact."""
    import copy
    from turf import export
    from turf.features import race_inputs
    synthetic.simulate(conn, "ATTELE", days=10, races_per_day=3, predict_from=999, start="2026-11-01")
    rid = conn.execute("SELECT race_id FROM races ORDER BY date DESC, course LIMIT 1").fetchone()[0]
    res = engine.analyse_race(conn, rid, store=False, use_gbm=False)
    race, rrows = race_inputs(conn, rid)
    R = res["runners"]
    for i, d in enumerate(R):
        d["odds"] = 2.0 + i
    fav, last, mid, both = R[0]["num"], R[-1]["num"], R[-2]["num"], R[-3]["num"]
    pair = lambda a, b: {"a": a, "b": b, "a_name": str(a), "b_name": str(b), "edge_a": 0.36, "unit": "s", "date": "2026-10-01", "hippodrome": "X", "dist": 2700, "place_a": 1, "place_b": 2}
    chain = lambda a, x: {"a": a, "x": x, "via": "Maillon", "via_num": None, "d1": "2026-10-01", "h1": "X", "dist1": 2700, "d2": "2026-09-01", "h2": "Y", "dist2": 2700}
    ld = {"pairs": [pair(last, fav)], "chains": [chain(mid, fav), chain(both, fav), chain(fav, both)]}
    before = copy.deepcopy((R, rrows))
    e = expert.analyse(conn, race, rrows, R, ld)
    assert (R, rrows) == before                                                    # lecture seule : aucun pronostic touché
    ch = {c["num"]: c for c in e["challengers"]}
    fl = export.favorite_lines(fav, ld, {d["num"]: d["name"] for d in R}, {d["num"]: d["p_win"] for d in R})["by_num"]
    assert set(ch) == {int(n) for n, v in fl.items() if v["status"].startswith("BEAT")} == {last, mid, both}   # les mêmes que « À retenir »
    assert ch[last]["line"] == "directe" and ch[mid]["line"] == "indirecte"
    assert all(c["duels"] == len(R) - 1 and len(e["duels"][str(n)]) == len(R) - 1 for n, c in ch.items())     # ils jouent tout le tournoi
    ls = e["favorites"][0]["line_summary"]
    assert {x["vs"]: x["ahead"] for x in ls["indirect"]} == {mid: False, both: None} and ls["direct"][0]["ahead"] is False
    assert (ls["beat"], ls["lost"]) == (0, 2)                                       # avant : le favori était dit « devant » ceux qui l'ont battu
    no = expert.analyse(conn, race, rrows, R, {})
    assert no["challengers"] == []
    rank = lambda x, n: next(i for i, r in enumerate(x["ranking"]) if r["num"] == n)
    assert rank(e, last) < rank(no, last)                                          # avoir battu le favori fait remonter dans le tournoi
    c = expert.choice_data(conn, race, rrows, R, ld)
    assert c["beaten_by"][str(fav)] == {str(last): "directe", str(mid): "indirecte", str(both): "indirecte"}


def test_horse_lines_lists_every_opponent_met():
    """Les numéros rencontrés sont complets même quand le détail affiché est tronqué à 12 confrontations."""
    from turf import export
    pair = lambda a, b, i: {"a": a, "b": b, "a_name": str(a), "b_name": str(b), "edge_a": 0.3, "unit": "s", "date": f"2026-{i % 12 + 1:02d}-01",
                            "hippodrome": "X", "dist": 2100, "place_a": 1, "place_b": 2}
    ld = {"pairs": [pair(1, b, b) for b in range(2, 17)] + [pair(2, 1, 3)], "chains": []}
    L = export.horse_lines(1, ld, {n: str(n) for n in range(1, 17)})
    assert len(L["beat"]) == 12 and L["beat_nums"] == list(range(2, 17)) and L["lost_nums"] == [2]


def test_vincennes_only_for_expert_lines():
    """À Vincennes, seule la méthode experte se limite aux lignes de Vincennes ; le pronostic garde tous les hippodromes."""
    from turf import lines as L
    r = {"discipline": "ATTELE", "hippodrome": "PARIS-VINCENNES"}
    assert L.line_hippo(r) is None
    assert L.line_hippo({**r, "expert_lines": True}) == "PARIS-VINCENNES"
    assert L.line_hippo({**r, "discipline": "MONTE", "expert_lines": True}) == "PARIS-VINCENNES"
    assert L.line_hippo({"discipline": "ATTELE", "hippodrome": "ENGHIEN", "expert_lines": True}) is None


# ------------------------------------------------------------ surfaces (code unique) et places payées
@pytest.mark.parametrize("going,track,disc,code", [
    ("PSF STANDARD", "GAZON", "PLAT", "PSF"),        # le type de piste de la source est faux : le libellé gagne
    ("psf rapide", None, "PLAT", "PSF"), ("PSF", None, "PLAT", "PSF"), ("", "PSF", "PLAT", "PSF"),
    ("Très souple", "HERBE", "OBSTACLE", "GAZON"), ("Bon-Souple", None, "PLAT", "GAZON"), ("", "HERBE", "PLAT", "GAZON"),
    ("Bon", "POUZZOLANE", "ATTELE", "POUZZOLANE"), ("Bon", None, "ATTELE", "INCONNUE"), ("", "SABLE", "ATTELE", "SABLE"),
    ("", "GAZON", "PLAT", "INCONNUE"), ("Standard", None, "PLAT", "INCONNUE"), ("", None, "PLAT", "INCONNUE"),
    (None, None, None, "INCONNUE")])
def test_surface_code(going, track, disc, code):
    from turf.collect.surfaces import surface_code
    assert surface_code(going, track, disc) == code


def test_surface_collectee_et_migration(tmp_path):
    import sqlite3
    races = pmu.parse_programme(json.loads((FX / "programme.json").read_text()), "2026-12-05")
    assert all(r["surface"] for r in races)
    old = sqlite3.connect(tmp_path / "old.sqlite")                     # base d'avant la colonne
    schema = db.SCHEMA.read_text().replace("field_size INTEGER, prize INTEGER, surface TEXT);", "field_size INTEGER, prize INTEGER);")
    old.executescript(schema)
    old.execute("INSERT INTO hist_races(hist_id,date,hippodrome,discipline,going,track_type) VALUES('a','2026-01-05','CHANTILLY','PLAT','PSF STANDARD','GAZON')")
    old.execute("INSERT INTO hist_races(hist_id,date,hippodrome,discipline,going) VALUES('b','2026-01-05','DEAUVILLE','PLAT',NULL)")
    old.commit(); old.close()
    for _ in range(2):                                                 # deux ouvertures : migration sans effet la 2e fois
        c = db.connect(tmp_path / "old.sqlite")
        assert [tuple(r) for r in c.execute("SELECT hist_id, surface FROM hist_races ORDER BY 1")] == [("a", "PSF"), ("b", "INCONNUE")]
        c.close()


def test_places_payees_et_top2():
    import itertools
    assert [engine.places_payees(n) for n in (4, 7, 8, 16)] == [2, 2, 3, 3]
    p = [0.4, 0.25, 0.15, 0.1, 0.1]
    exact = [0.0] * len(p)
    for i, j in itertools.permutations(range(len(p)), 2):              # vérification par énumération des deux premiers
        pr = p[i] * p[j] / (1 - p[i])
        exact[i] += pr; exact[j] += pr
    assert engine.top2_probs(p) == pytest.approx(exact)
    assert sum(engine.top2_probs(p)) == pytest.approx(2.0)


@pytest.mark.parametrize("n,places", [(5, 2), (7, 2), (8, 3), (12, 3)])
def test_analyse_places(conn, n, places):
    db.upsert(conn, "races", {"race_id": "r", "date": "2026-12-20", "hippodrome": "PAU", "discipline": "PLAT", "distance": 2000})
    for i in range(1, n + 1):
        db.upsert(conn, "runners", {"race_id": "r", "num": i, "horse_key": f"H{i}", "name": f"H{i}", "status": "PARTANT", "odds": 1.5 + i})
    res = engine.analyse_race(conn, "r", use_gbm=False)["runners"]
    assert {x["places"] for x in res} == {places}
    assert sum(x["p_place"] for x in res) == pytest.approx(places, abs=1e-6)
    for x in res:
        assert x["confidence"] <= min(95.0, 100 * x["p_place"]) + 1e-9
    assert [r[0] for r in conn.execute("SELECT DISTINCT places FROM predictions")] == [places]


@pytest.mark.parametrize("disc", ["PLAT", "ATTELE"])
@pytest.mark.parametrize("inscrits,retraits,places", [(6, (2,), 2), (7, (1, 4), 2), (8, (8,), 3), (8, (1, 2, 3), 3), (12, (3, 5, 7, 9, 11), 3)])
def test_non_partants(conn, disc, inscrits, retraits, places):
    """Après un retrait : places fixées par les inscrits, probabilités refaites sur les partants restants, rien d'ancien gardé."""
    db.upsert(conn, "races", {"race_id": "r", "date": "2026-12-20", "hippodrome": "PAU", "discipline": disc, "distance": 2000})
    for i in range(1, inscrits + 1):
        db.upsert(conn, "runners", {"race_id": "r", "num": i, "horse_key": f"H{i}", "name": f"H{i}", "status": "PARTANT", "odds": 1.5 + i})
    avant = engine.analyse_race(conn, "r", use_gbm=False)["runners"]
    assert len(avant) == inscrits
    for i in retraits:
        conn.execute("UPDATE runners SET status='NON_PARTANT' WHERE race_id='r' AND num=?", (i,))
    apres = engine.analyse_race(conn, "r", use_gbm=False)["runners"]
    restants = set(range(1, inscrits + 1)) - set(retraits)
    assert {x["num"] for x in apres} == restants and {x["places"] for x in apres} == {places}
    assert sum(x["p_pub"] for x in apres) == pytest.approx(1.0)
    assert sum(x["p_place"] for x in apres) == pytest.approx(places, abs=1e-6)
    gardes = {n: (p, k) for n, p, k in conn.execute("SELECT num, p_place, places FROM predictions WHERE race_id='r'")}
    assert set(gardes) == restants
    for x in apres:
        assert gardes[x["num"]] == (pytest.approx(x["p_place"]), places)
        assert x["confidence"] <= min(95.0, 100 * x["p_place"]) + 1e-9


# ------------------------------------------------------------ prudence sur les places au trot
def _places_brutes(p, places, a, b):
    import itertools
    out = [0.0] * len(p)
    for ordre in itertools.permutations(range(len(p)), places):
        pr, pris = 1.0, []
        for rang, i in enumerate(ordre):
            w = [x ** (1, a, b)[rang] for x in p]
            pr *= w[i] / sum(v for j, v in enumerate(w) if j not in pris)
            pris.append(i)
        for i in ordre:
            out[i] += pr
    return out


@pytest.mark.parametrize("places", [2, 3])
@pytest.mark.parametrize("a,b", [(1.0, 1.0), (0.83, 0.86), (0.62, 0.57)])
def test_place_probs(places, a, b):
    p = [0.4, 0.22, 0.14, 0.1, 0.08, 0.06]
    r = engine.place_probs(p, places, a, b)
    assert r == pytest.approx(_places_brutes(p, places, a, b))
    assert sum(r) == pytest.approx(places)
    assert list(r) == sorted(r, reverse=True)                          # l'ordre des chevaux ne change pas
    if a < 1:
        assert r[0] < engine.place_probs(p, places, 1, 1)[0]           # le favori est annoncé moins haut


@pytest.mark.parametrize("disc", ["PLAT", "ATTELE", "MONTE", "OBSTACLE"])
def test_prudence_seulement_au_trot(conn, disc):
    db.upsert(conn, "races", {"race_id": "r", "date": "2026-12-20", "hippodrome": "PAU", "discipline": disc, "distance": 2000})
    for i in range(1, 11):
        db.upsert(conn, "runners", {"race_id": "r", "num": i, "horse_key": f"H{i}", "name": f"H{i}", "status": "PARTANT", "odds": 1.5 + i})
    res = engine.analyse_race(conn, "r", use_gbm=False)
    trot = disc in ("ATTELE", "MONTE")
    assert bool(res["model"]["place_exp"]) == trot
    assert sum(x["p_place"] for x in res["runners"]) == pytest.approx(3, abs=1e-6)
    top = res["runners"][0]
    if trot:
        assert top["p_place"] < top["p_top3"]
    else:
        assert top["p_place"] == top["p_top3"]


# ------------------------------------------------------------ gel : le moteur ne se modifie plus
def test_gel_en_production():
    import re
    src = (pathlib.Path(__file__).resolve().parents[1] / "turf" / "config.py").read_text()
    assert re.search(r"^APPRENTISSAGE_AUTO = False$", src, re.M)


def test_gel_base_sans_effet(conn, monkeypatch):
    from turf import config, backtest
    monkeypatch.setattr(config, "APPRENTISSAGE_AUTO", True)
    db.set_state(conn, "ATTELE", "weights", {"form": 9.9}); db.set_state(conn, "ATTELE", "temperature", 7.0)
    db.set_state(conn, "ATTELE", "market_alpha", 0.0); db.set_state(conn, "ATTELE", "gbm_alpha", 0.7)
    avant = [tuple(r) for r in conn.execute("SELECT * FROM model_state ORDER BY 1, 2")]
    monkeypatch.setattr(config, "APPRENTISSAGE_AUTO", False)
    fige = json.loads((pathlib.Path(db.__file__).with_name("reglages_figes.json")).read_text())["disciplines"]["ATTELE"]
    assert engine.get_weights(conn, "ATTELE")["form"] == fige["weights"]["form"] != 9.9
    assert engine.get_T(conn, "ATTELE") == fige["temperature"]
    assert db.get_state(conn, "ATTELE", "market_alpha", 1.0) == fige["market_alpha"]
    for d in ("PLAT", "ATTELE"):
        db.set_state(conn, d, "weights", {}); db.set_state(conn, d, "temperature", 1.0)
        assert feedback.recalibrate_temperature(conn, d)["fige"] and feedback.guard_weights(conn, d)["fige"]
        assert not training.train(conn, d)["trained"]
    backtest.learn_market_alpha(conn)
    assert [tuple(r) for r in conn.execute("SELECT * FROM model_state ORDER BY 1, 2")] == avant


def test_gel_arrivee_ne_change_rien(conn, monkeypatch):
    from turf import config
    monkeypatch.setattr(config, "APPRENTISSAGE_AUTO", False)
    db.upsert(conn, "races", {"race_id": "r", "date": "2026-12-20", "hippodrome": "PAU", "discipline": "PLAT", "distance": 2000})
    for i in range(1, 9):
        db.upsert(conn, "runners", {"race_id": "r", "num": i, "horse_key": f"H{i}", "name": f"H{i}", "status": "PARTANT", "odds": 1.5 + i})
    engine.analyse_race(conn, "r", use_gbm=False)
    conn.execute("UPDATE runners SET finish_pos = 9 - num")
    poids = engine.get_weights(conn, "PLAT")
    assert feedback.settle_race(conn, "r")["scored"]                     # le bilan de la course est toujours mesuré
    assert engine.get_weights(conn, "PLAT") == poids
    assert conn.execute("SELECT COUNT(*) FROM model_state").fetchone()[0] == 0


# ------------------------------------------------------------ audit A : un pronostic réécrit après le départ n'est pas « réel »
def test_real_ignore_ligne_ancienne_non_partant(conn):
    import datetime as dt
    ts = int(dt.datetime(2026, 12, 13, 14, 0, tzinfo=dt.timezone.utc).timestamp() * 1000)
    for rid, tard in (("reecrite", "2026-12-13T19:44:00+00:00"), ("honnete", "2026-12-13T13:00:00+00:00")):
        db.upsert(conn, "races", {"race_id": rid, "date": "2026-12-13", "discipline": "PLAT", "start_ts": ts, "status": "SETTLED"})
        for num, statut, heure in ((1, "NON_PARTANT", "2026-12-13T08:00:00+00:00"), (2, "PARTANT", tard), (3, "PARTANT", tard)):
            db.upsert(conn, "runners", {"race_id": rid, "num": num, "name": f"H{num}", "horse_key": f"H{num}", "status": statut})
            db.upsert(conn, "predictions", {"race_id": rid, "num": num, "created_at": heure, "rank": num})
    assert export.real_race_ids(conn) == {"honnete"}


# ------------------------------------------------------------ audit I : ex æquo pour la victoire
def test_metrique_ex_aequo():
    import math
    race = {"race_id": "r", "date": "2026-12-20", "discipline": "PLAT"}
    preds = {1: {"rank": 1, "p_win": 0.5, "role": None}, 2: {"rank": 2, "p_win": 0.3, "role": None}, 3: {"rank": 3, "p_win": 0.2, "role": None}}
    for ordre in ((3, 2, 1), (2, 3, 1)):                                # le résultat ne dépend pas de l'ordre de lecture
        runners = [{"num": n, "finish_pos": 1 if n in (2, 3) else 3} for n in ordre]
        m = feedback.metric_row(race, runners, preds)
        assert m["winner_rank"] == 2 and m["winner_p"] == pytest.approx(0.25)
        assert m["logloss"] == pytest.approx(-(math.log(0.3) + math.log(0.2)) / 2)
    seul = feedback.metric_row(race, [{"num": 1, "finish_pos": 1}, {"num": 2, "finish_pos": 2}], preds)
    assert seul["winner_rank"] == 1 and seul["logloss"] == pytest.approx(-math.log(0.5))


# ------------------------------------------------------------ audit H : « à distance » n'est pas une faute d'allure
@pytest.mark.parametrize("texte,faute", [
    ("A terminé à distance.", False), ("A fini à nette distance du peloton.", False), ("Parcours à distance.", False),
    ("A été distancé.", True), ("A été distancée à mi-ligne droite.", True), ("Rang après distancement.", True),
    ("A commis une faute.", True)])
def test_distance_et_faute(texte, faute):
    tags = feedback._diagnose({"discipline": "ATTELE", "going_score": None}, {"finish_code": "OK", "comment": texte}, {}, None)
    assert ("FAUTE_ALLURE" in tags) == faute


# ------------------------------------------------------------ audit J : plus d'erreur avalée en silence
def test_erreur_signalee_sans_bloquer(conn, monkeypatch, capsys, tmp_path):
    from turf import alertes, outsider
    alertes.COMPTE.clear()
    db.upsert(conn, "races", {"race_id": "r", "date": "2026-12-20", "hippodrome": "PAU", "discipline": "PLAT", "distance": 2000})
    for i in range(1, 9):
        db.upsert(conn, "runners", {"race_id": "r", "num": i, "horse_key": f"H{i}", "name": f"H{i}", "status": "PARTANT", "odds": 1.5 + i})
    def panne(*a, **k):
        raise RuntimeError("panne fabriquée")
    monkeypatch.setattr(outsider, "calibration", panne)
    monkeypatch.setattr(outsider, "analyse", panne)
    assert export.export_day(conn, "2026-12-20", out=tmp_path) == 1          # la publication continue
    assert any("calib" in k for k in alertes.COMPTE) and any("outs" in k for k in alertes.COMPTE)
    assert "::warning::" in capsys.readouterr().out and alertes.bilan()
    alertes.COMPTE.clear()


def test_aucune_exception_muette_dans_la_publication():
    import re
    src = (pathlib.Path(__file__).resolve().parents[1] / "turf" / "export.py").read_text().split("\n")
    for i, l in enumerate(src):
        if re.match(r"\s*except", l):
            assert "alertes.signaler" in src[i + 1], f"ligne {i + 1}"


def test_rapport_parallele_cree_son_dossier_avant_tee():
    y = (pathlib.Path(__file__).resolve().parents[2] / ".github" / "workflows" / "shadow-report.yml").read_text()
    assert y.index('mkdir -p "$TURF_REPORT_DIR"') < y.index("| tee")


# ------------------------------------------------------------ corrections de données (éteintes par défaut)
def test_corrections_eteintes_par_defaut():
    assert (config.LIGNES_PAR_SURFACE, config.MARGES_SANS_ESTIMATION, config.GAINS_ZERO_REELS) == (False, False, False)


def test_abreviations_d_ecart():
    assert [pmu.parse_margin(s) for s in ("CTE ENC.", "CTE TETE", "Ex-Aequo")] == [0.25, 0.1, 0.0]
    assert pmu.parse_margin("LOIN") is None


def test_marges_sans_estimation():
    rows = [(1, None), (2, "1 L"), (3, "Loin"), (4, "Nez")]
    assert pmu.accumulate_margins(rows, estimer=True) == [0.0, 1.0, 2.5, 2.55]
    assert pmu.accumulate_margins(rows, estimer=False) == [0.0, 1.0, None, None]
    assert pmu.accumulate_margins([(1, None), (2, "1 L"), (7, "1 L")], estimer=False) == [0.0, 1.0, None]   # 3e à 6e absents
    assert pmu.accumulate_margins([(1, None), (1, None), (3, "2 L")], estimer=False) == [0.0, 0.0, 2.0]     # ex æquo en tête
    assert pmu.accumulate_margins([(2, None), (3, "1 L")], estimer=False) == [None, None]


def test_marges_absurdes():
    a = lines.sane_margins([{"place": 1, "margin": 64719.5}, {"place": 2, "margin": 1.0}])
    assert [r["margin"] for r in a] == [None, None]
    b = lines.sane_margins([{"place": 1, "margin": 0.0}, {"place": 2, "margin": 60.0}, {"place": 3, "margin": 900.0}])
    assert [r["margin"] for r in b] == [0.0, 60.0, None]


@pytest.mark.parametrize("hippo,surface,attendu", [
    ("PAU", "GAZON", {"ASCOT"}), ("PAU", "PSF", {"DEAUVILLE"}), ("PAU", "INCONNUE", set()),
    ("DEAUVILLE", "PSF", {"DEAUVILLE"}), ("CHANTILLY", "PSF", {"DEAUVILLE"}), ("DEAUVILLE", "GAZON", {"ASCOT"}),
    ("VINCENNES", "INCONNUE", {"VINCENNES"})])
def test_lignes_par_surface(conn, monkeypatch, hippo, surface, attendu):
    monkeypatch.setattr(config, "LIGNES_PAR_SURFACE", True)
    trot = hippo == "VINCENNES"
    disc = "ATTELE" if trot else "PLAT"
    for hid, hp, surf, d in (("g", "ASCOT", "GAZON", disc), ("p", "DEAUVILLE", "PSF", disc), ("u", "LYON", None, disc),
                             ("v", "VINCENNES", "INCONNUE", disc), ("o", "PAU", "GAZON", "OBSTACLE")):
        db.upsert(conn, "hist_races", {"hist_id": hid, "date": "2026-11-01", "hippodrome": hp, "discipline": d, "distance": 2000, "surface": surf})
        for i, k in enumerate(("A", "B")):
            db.upsert(conn, "hist_results", {"hist_id": hid, "horse_key": k, "place": i + 1, "margin": float(i), "rk": 72.0 + i, "code": "OK"})
    race = {"discipline": disc, "date": "2026-12-20", "distance": 2000, "hippodrome": hippo, "surface": surface}
    runners = [{"num": 1, "horse_key": "A", "name": "A"}, {"num": 2, "horse_key": "B", "name": "B"}]
    res = lines.compute_lines(conn, race, runners)
    assert {d["hippodrome"] for d in res["direct"]} == attendu


def test_surface_completee_a_la_collecte(conn):
    hr = {"hist_id": "2026-11-01|PAU|2000|X", "date": "2026-11-01", "hippodrome": "PAU", "discipline": "PLAT", "distance": 2000, "surface": "INCONNUE"}
    rows = [{"horse_key": k, "place": i + 1, "margin": float(i)} for i, k in enumerate("ABC")]
    hid, _ = db.store_hist(conn, hr, rows)
    db.store_hist(conn, {**hr, "surface": "GAZON"}, rows)
    db.store_hist(conn, {**hr, "surface": "PSF"}, rows)
    assert conn.execute("SELECT surface FROM hist_races WHERE hist_id=?", (hid,)).fetchone()[0] == "GAZON"


def test_gains_zero(conn, monkeypatch):
    db.upsert(conn, "races", {"race_id": "r", "date": "2026-12-20", "hippodrome": "PAU", "discipline": "PLAT", "distance": 2000})
    for i, (nb, gains) in enumerate(((5, None), (5, 100.0), (0, None), (5, 5000.0)), 1):
        db.upsert(conn, "runners", {"race_id": "r", "num": i, "horse_key": f"H{i}", "name": f"H{i}", "nb_races": nb, "earnings": gains, "status": "PARTANT"})
    race, runners = features.race_inputs(conn, "r")
    lire = lambda: {n: features.build_raw(conn, race, runners)[0][n]["earn_start"] for n in (1, 3)}
    assert lire() == {1: None, 3: None}
    monkeypatch.setattr(config, "GAINS_ZERO_REELS", True)
    assert lire() == {1: 0.0, 3: None}


def test_reprise_officielle(conn):
    db.store_hist(conn, {"hist_id": "h", "date": "2026-11-01", "hippodrome": "PAU", "discipline": "PLAT", "distance": 2000, "surface": "INCONNUE"},
                  [{"horse_key": horse_key(n), "name": n, "place": p, "margin": m} for n, p, m in (("Un", 1, 0.0), ("Deux", 2, 1.5), ("Six", 6, 9.0))])
    fiche = {"date": "2026-11-01", "dist": 2000, "pen": "Bon souple", "tp": None, "p": [
        ["UN", 1, None, "PARTANT"], ["DEUX", 2, "TETE", "PARTANT"], ["TROIS", 3, "LOIN", "PARTANT"], ["SIX", 4, "1 L", "PARTANT"]]}
    n = reprise.corriger(conn, [fiche])
    assert n["rapprochees"] == 1
    assert conn.execute("SELECT surface FROM hist_races").fetchone()[0] == "GAZON"
    assert dict(conn.execute("SELECT horse_key, margin FROM hist_results")) == {
        horse_key("Un"): 0.0, horse_key("Deux"): 0.2, horse_key("Six"): None}
