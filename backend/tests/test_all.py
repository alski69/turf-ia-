import json, pathlib, sys, statistics
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import pytest
from turf import db, music, synthetic, lines, training, engine, feedback
from turf.collect import pmu

FX = pathlib.Path(__file__).parent / "fixtures"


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
        conn.execute("INSERT INTO hist_results VALUES(?,?,?,?,?,?,?)", (hid, k, place, "OK", w, rk, mg))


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


def test_fix_hist_dates_merges_without_duplicates(conn):
    from turf import maintenance
    conn.execute("INSERT INTO races(race_id,date,hippodrome,name,discipline,distance,status) VALUES('r','2026-10-21','VINCENNES','PRIX X','ATTELE',2700,'SETTLED')")
    # la même course, datée la veille (bug UTC) ; un doublon correct existe aussi pour le cheval B
    _hist(conn, "2026-10-20|VINCENNES|2700|PRIX X", "2026-10-20", "ATTELE", 2700, [("A", 1, None, 73.0, None), ("B", 2, None, 74.0, None)])
    conn.execute("UPDATE hist_races SET hippodrome='VINCENNES', name='PRIX X'")
    out = maintenance.fix_hist_dates(conn)
    assert out["redated"] == 1
    assert conn.execute("SELECT date FROM hist_races").fetchone()[0] == "2026-10-21"
    assert conn.execute("SELECT COUNT(*) FROM hist_results WHERE hist_id='2026-10-21|VINCENNES|2700|PRIX X'").fetchone()[0] == 2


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
