"""CLI : python -m turf.cli {collect,predict,results,train,export,daily,nightly,backfill,demo}"""
from __future__ import annotations
import argparse, datetime as dt, json, logging, os, pathlib, sys, time
from zoneinfo import ZoneInfo
from . import alertes, db, config, engine, export, feedback, training

TODAY = lambda: dt.datetime.now(ZoneInfo("Europe/Paris")).date().isoformat()


def target_day():
    """Jour à publier : à partir de 21h (Paris) on montre le lendemain, sinon le jour même."""
    now = dt.datetime.now(ZoneInfo("Europe/Paris"))
    return (now.date() + dt.timedelta(days=1 if now.hour >= 21 else 0)).isoformat()


def main(argv=None):
    ap = argparse.ArgumentParser(prog="turf")
    ap.add_argument("cmd", choices=["collect", "predict", "results", "train", "export", "daily", "nightly", "evening", "morning", "odds", "zebackfill", "ztlines", "diag", "backtest", "reshoe", "backfill", "replay", "repair", "fixhist", "rehist", "pmuhist", "ridehist", "shadowstats", "shadowreport", "horspmu", "demo"])
    ap.add_argument("--date", default=None)
    ap.add_argument("--days", type=int, default=30)
    ap.add_argument("--no-history", action="store_true")
    ap.add_argument("--limit", type=int, default=None)
    ap.add_argument("--minutes", type=int, default=40)
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    conn = db.connect()
    day = a.date or TODAY()

    def pmu():
        from .collect import pmu as m
        return m

    def collect_all(d, history=True):
        from .collect import sources
        return sources.collect_all(conn, d, history)

    def foreign_odds():
        """Cotes des courses hors PMU : affichage seul, table à part ; jamais bloquant."""
        try:
            from .collect import canalturf
            print(canalturf.refresh(conn))
        except Exception as e:
            print({"ze_odds": "indisponible", "error": str(e)})

    if a.cmd == "collect":
        print(collect_all(day, history=not a.no_history))
    elif a.cmd == "predict" or a.cmd == "export":
        print({"races_exported": export.publish_day(conn, a.date or target_day())}); export.export_stats(conn)
    elif a.cmd == "results":
        print(pmu().collect_results(conn, day))
    elif a.cmd == "train":
        for d in config.DISCIPLINES:
            print(training.train(conn, d))
    elif a.cmd == "daily":                       # matin : programme -> pronostics -> JSON
        print(collect_all(day)); print({"races_exported": export.publish_day(conn, day)}); export.export_stats(conn)
    elif a.cmd == "nightly":                     # soir : arrivées -> auto-correction -> ré-entraînement
        for d in (day, (dt.date.fromisoformat(day) - dt.timedelta(days=1)).isoformat()):
            print(pmu().collect_results(conn, d))
        for d in config.DISCIPLINES:
            print(feedback.recalibrate_temperature(conn, d))
        if dt.date.fromisoformat(day).weekday() == 6:   # ré-entraînement GBM le dimanche
            for d in config.DISCIPLINES:
                print(training.train(conn, d))
        export.publish_day(conn, day); export.export_stats(conn)
    elif a.cmd == "fixhist":                     # nettoyage léger de l'historique (dates décalées, doublons), sans toucher à l'apprentissage
        from . import maintenance
        print(maintenance.repair_hist(conn))
        pub = a.date or target_day()
        print({"date": pub, "races_exported": export.publish_day(conn, pub, predict=False)}); export.export_stats(conn)
    elif a.cmd == "rehist":                      # une fois : courses d'historique mélangées séparées / mises en quarantaine, bilans sans non-partants
        from . import maintenance
        print(maintenance.repair_hist(conn)); print(maintenance.recompute_metrics(conn))
        pub = a.date or target_day()
        print({"date": pub, "races_exported": export.publish_day(conn, pub, predict=False)}); export.export_stats(conn)
    elif a.cmd == "repair":                      # répare les dates d'historique, remet l'apprentissage à zéro, rejoue proprement
        from . import maintenance, replay
        print(maintenance.repair_hist(conn)); maintenance.reset_learning(conn)
        print(replay.replay(conn))
        for d in config.DISCIPLINES:
            print(training.train(conn, d))
        pub = a.date or target_day()
        print({"date": pub, "races_exported": export.publish_day(conn, pub)}); export.export_stats(conn)
    elif a.cmd == "replay":                      # rattrapage : l'app « rejoue » et apprend de l'historique déjà couru
        from . import replay
        print(replay.replay(conn, limit=a.limit))
        for d in config.DISCIPLINES:
            print(training.train(conn, d))
        pub = a.date or target_day()
        print({"date": pub, "races_exported": export.publish_day(conn, pub)}); export.export_stats(conn)
    elif a.cmd == "evening":                     # 21h Paris : arrivées du jour -> apprentissage -> pronostics de DEMAIN
        if a.date:                               # date explicite : le lendemain de cette date
            day = a.date
            tomorrow = (dt.date.fromisoformat(day) + dt.timedelta(days=1)).isoformat()
        else:                                    # jour publié : demain à partir de 21h, sinon aujourd'hui (relance après minuit)
            tomorrow = target_day()
            day = (dt.date.fromisoformat(tomorrow) - dt.timedelta(days=1)).isoformat()
        for d in (day, (dt.date.fromisoformat(day) - dt.timedelta(days=1)).isoformat()):
            print(pmu().collect_results(conn, d))
        for d in config.DISCIPLINES:
            print(feedback.recalibrate_temperature(conn, d)); print(feedback.guard_weights(conn, d))
        from . import backtest
        print({"market_alpha": backtest.learn_market_alpha(conn)})     # poids du marché, appris hors échantillon avec garde-fous
        if dt.date.fromisoformat(day).weekday() == 6:   # ré-entraînement GBM le dimanche
            for d in config.DISCIPLINES:
                print(training.train(conn, d))
        try:                                     # réunions hors PMU du jour qui s'achève : programme + arrivées, pour la consultation de la veille
            from .collect import zeturf
            print(zeturf.collect_day(conn, day))
        except Exception as e:
            print({"zeturf_today": "indisponible", "error": str(e)})
        foreign_odds()                           # dernières courses de la nuit (Amériques), encore affichées dans « Hier »
        print(collect_all(tomorrow))
        try:
            print(pmu().refresh_shoes(conn, tomorrow))        # ferrure exacte (plaqué compris) de la course précédente des partants
        except Exception as e:
            print({"refresh_shoes": "indisponible", "error": str(e)})
        print({"date": tomorrow, "races_exported": export.publish_day(conn, tomorrow)}); export.export_stats(conn)
    elif a.cmd == "zebackfill":                  # rattrapage de l'historique des réunions hors PMU (lignes) ; ne touche pas aux courses PMU
        from .collect import zeturf
        for d, r in zeturf.backfill(conn, a.days):
            print(d, r)
        pub = target_day()                       # le site est redéployé à chaque exécution : on republie le jour courant
        print({"date": pub, "races_exported": export.publish_day(conn, pub, predict=False)}); export.export_stats(conn)
    elif a.cmd == "ridehist":                    # collecte historique PMU (jockey/entraîneur/résultat) dans la base SÉPARÉE rides.sqlite
        from . import rides
        rc = rides.connect()
        end = a.date or (dt.date.fromisoformat(TODAY()) - dt.timedelta(days=1)).isoformat()
        left = rides.run(rc, end, a.days, a.minutes)
        n = rc.execute("SELECT COUNT(*) FROM rides").fetchone()[0]
        print({"rides": n, "jours_restants": left})
        pathlib_p = __import__("pathlib").Path("data/rides_left.txt"); pathlib_p.parent.mkdir(parents=True, exist_ok=True); pathlib_p.write_text(str(left))
    elif a.cmd == "horspmu":                     # courses hors PMU pour la seule case cheval + driver (base SÉPARÉE horspmu.sqlite)
        from . import rides, horspmu
        print(horspmu.run(horspmu.connect(), rides.connect(), a.minutes))
    elif a.cmd == "shadowstats":                 # mode parallèle : met à jour la base rides (jours récents) puis fige l'instantané « statistiques au jour J »
        from . import rides, shadow
        rc = rides.connect()
        yest = dt.date.fromisoformat(TODAY()) - dt.timedelta(days=1)
        left = rides.run(rc, yest.isoformat(), min(a.days, 30), a.minutes)
        ok = {r[0] for r in rc.execute("SELECT date FROM rides_days WHERE errors=0")}
        d = yest
        while d.isoformat() not in ok and (yest - d).days < 14:
            d -= dt.timedelta(days=1)
        if d.isoformat() not in ok:
            raise SystemExit("aucun jour récent complet : instantané non mis à jour")
        out = pathlib.Path(os.environ.get("TURF_SHADOW_DIR") or "data/shadow") / "people_stats.sqlite"
        print({"jours_restants": left, **shadow.build_snapshot(rc, d.isoformat(), out)})
        from . import combos
        print({"combos": combos.build(rc, out.with_name("combos.sqlite"), d.isoformat())})      # repères « déjà gagné ici avec ce jockey » (case d'information)
    elif a.cmd == "shadowreport":                # mode parallèle : rapports de validation (lecture seule) par discipline
        from . import shadow_report, shadow
        sd = pathlib.Path(os.environ.get("TURF_SHADOW_DIR") or "data/shadow")
        outd = pathlib.Path(os.environ.get("TURF_REPORT_DIR") or "data/shadow_report"); outd.mkdir(parents=True, exist_ok=True)
        rides_p = os.environ.get("TURF_RIDES_DB")
        rep = shadow_report.build(config.DB_PATH, sd / "shadow.sqlite", rides_p)
        (outd / "report.json").write_text(json.dumps(rep, ensure_ascii=False, indent=1, default=float))
        for disc in shadow.DISCS:
            (outd / f"report_{disc}.md").write_text(shadow_report.render(rep, disc))
        print({d: (v["n_evaluables"], v["verdict"]) for d, v in rep["disciplines"].items()})
    elif a.cmd == "pmuhist":                     # diagnostic en LECTURE SEULE : le PMU donne-t-il jockey / entraîneur / arrivée pour les courses passées, et jusqu'où ?
        t0 = dt.date.fromisoformat(day)
        for back in (1, 7, 30, 90, 180, 365, 730, 1095, 1460, 1825, 2555, 3650):
            d = (t0 - dt.timedelta(days=back)).isoformat()
            out = {"date": d, "back_days": back}
            try:
                base = f"/programme/{pmu()._ddmmyyyy(d)}"
                t = time.time()
                races = pmu().parse_programme(pmu().get_json(base), d)
                out["courses"] = len(races)
                out["disciplines"] = sorted({r["discipline"] for r in races})
                if races:
                    r = next((x for x in races if x["discipline"] in ("ATTELE", "PLAT")), races[0])
                    js = pmu().get_json(f"{base}/R{r['reunion']}/C{r['course']}/participants") or {}
                    ps = js.get("participants") or []
                    out["sample"] = f"R{r['reunion']}C{r['course']} {r['discipline']}"
                    out["participants"] = len(ps)
                    out["avec_jockey"] = sum(bool(p.get("driver") or p.get("jockey")) for p in ps)
                    out["avec_entraineur"] = sum(bool(p.get("entraineur")) for p in ps)
                    out["avec_arrivee"] = sum(bool(p.get("ordreArrivee")) for p in ps)
                    ph = pmu().get_json(f"{base}/R{r['reunion']}/C{r['course']}/performances-detaillees/pretty") or {}
                    cc = next((c for hp in (ph.get("participants") or []) for c in (hp.get("coursesCourues") or [])), None)
                    pp = (cc or {}).get("participants") or []
                    out["perf_detaillees_courses"] = sum(len(hp.get("coursesCourues") or []) for hp in (ph.get("participants") or []))
                    out["perf_cles_participant"] = sorted(pp[0].keys())[:40] if pp else None
                    out["perf_avec_jockey"] = sum(bool(p.get("nomJockey") or p.get("jockey") or p.get("driver")) for p in pp)
                    out["secondes"] = round(time.time() - t, 1)
            except Exception as e:
                out["erreur"] = str(e)[:200]
            print("PMUHIST", json.dumps(out, ensure_ascii=False))
    elif a.cmd == "diag":                        # diagnostic en lecture seule : valeurs brutes de ferrure envoyées par le PMU
        import collections
        base = f"/programme/{pmu()._ddmmyyyy(day)}"
        cnt, sample = collections.Counter(), {}
        for r in pmu().parse_programme(pmu().get_json(base), day):
            if r["discipline"] not in ("ATTELE", "MONTE"):
                continue
            js = pmu().get_json(f"{base}/R{r['reunion']}/C{r['course']}/participants") or {}
            for p in js.get("participants") or []:
                keys = {k: v for k, v in p.items() if any(w in k.lower() for w in ("ferr", "plaq", "prot", "equip"))}
                cnt[json.dumps(keys, sort_keys=True)] += 1
        for k, v in cnt.most_common(30):
            print("DIAG", v, k)
        gaps, bad = collections.Counter(), collections.Counter()           # longueurs d'écart (plat) : formats envoyés et formats non lus
        for r in pmu().parse_programme(pmu().get_json(base), day):
            if r["discipline"] != "PLAT":
                continue
            js = pmu().get_json(f"{base}/R{r['reunion']}/C{r['course']}/performances-detaillees/pretty") or {}
            for hp in js.get("participants") or []:
                for cc in hp.get("coursesCourues") or []:
                    for p in cc.get("participants") or []:
                        if (p.get("place") or {}).get("place", 0) and (p["place"]["place"] or 0) > 1:
                            g = p.get("distanceAvecPrecedent")
                            gaps[str(g)] += 1
                            if pmu().parse_margin(g) is None:
                                bad[str(g)] += 1
        print("DIAG2 écarts les plus fréquents", gaps.most_common(25))
        print("DIAG2 écarts NON lus", bad.most_common(25), "sur", sum(gaps.values()))
    elif a.cmd == "ztlines":                     # historique complet (Zone-Turf) des partants du jour/de demain -> lignes directes/indirectes
        from .collect import zoneturf
        paris = dt.datetime.now(ZoneInfo("Europe/Paris")).date().isoformat()
        t_end = time.time() + a.minutes * 60
        for d in dict.fromkeys([target_day(), paris]):          # demain d'abord s'il est publié, puis aujourd'hui
            left = max(1, int((t_end - time.time()) / 60))
            try:
                print(zoneturf.collect_lines(conn, d, left))
            except Exception as e:
                print({"date": d, "zoneturf": "indisponible", "error": str(e)})
        from . import maintenance                                # l'historique Zone-Turf (dates exactes) ne doit pas recréer de doublons
        print(maintenance.merge_duplicate_hist(conn))
        pub = target_day()
        print({"date": pub, "races_exported": export.publish_day(conn, pub, predict=False)}); export.export_stats(conn)
    elif a.cmd == "reshoe":                      # une fois : ferrure exacte (plaqué compris) partout : historique du trot + courses du jour/de demain
        from .collect import zeturf
        today = dt.datetime.now(ZoneInfo("Europe/Paris")).date().isoformat()
        pub = target_day()
        print(pmu().backfill_shoes(conn, today, limit=a.limit or 2500))
        for d in sorted({today, pub}):
            print(pmu().collect_day(conn, d, history=False))        # courses non réglées : relues avec la nouvelle lecture
            for f in (lambda: pmu().refresh_arrivals(conn, d), lambda: zeturf.refresh_shoes(conn, d)):
                try:
                    print(f())
                except Exception as e:
                    print({"reshoe": "étape ignorée", "error": str(e)})
        for d in sorted({today, pub}):
            print({"date": d, "races_exported": export.publish_day(conn, d, predict=False)})
        export.export_stats(conn)
    elif a.cmd == "backtest":                    # banc d'essai hors échantillon (lecture seule) : rien n'est modifié ni publié
        from . import backtest
        print(json.dumps(backtest.report(conn, window_days=a.days, stability=a.limit or 0), ensure_ascii=False, indent=1))
    elif a.cmd == "odds":                        # journée : rafraîchit les cotes PMU et republie (pronostic gardé = dernier affiché avant le départ)
        day = target_day()
        try:
            print(pmu().collect_day(conn, day, history=False))
            for d in {day, dt.datetime.now(ZoneInfo("Europe/Paris")).date().isoformat()}:
                print(pmu().refresh_shoes(conn, d))           # ferrure exacte (plaqué compris) de la course précédente des partants
            from . import snapshot
            print(snapshot.take(conn))                    # photo des cotes ~T-30 (mesure uniquement, rien d'affiché)
            for d in {day, dt.datetime.now(ZoneInfo("Europe/Paris")).date().isoformat()}:     # + aujourd'hui si on publie déjà demain
                print(pmu().refresh_arrivals(conn, d))        # arrivées PMU affichées dès qu'elles tombent
        except Exception as e:                   # PMU momentanément indisponible : on republie l'existant sans erreur
            print({"odds_refresh": "indisponible", "error": str(e)})
        try:
            from .collect import zeturf
            paris = dt.datetime.now(ZoneInfo("Europe/Paris")).date()
            # + la veille : les réunions américaines finissent après minuit (Paris), leur arrivée n'était plus jamais demandée
            for d in sorted({day, paris.isoformat(), (paris - dt.timedelta(days=1)).isoformat()}):
                print(zeturf.refresh_arrivals(conn, d))       # idem pour les réunions hors PMU
        except Exception as e:
            print({"zeturf_arrivals": "indisponible", "error": str(e)})
        foreign_odds()
        print({"date": day, "races_exported": export.publish_day(conn, day, predict=False)}); export.export_stats(conn)
    elif a.cmd == "morning":                     # matin : derniers règlements + rafraîchit le jour (non-partants, cotes)
        yest = (dt.date.fromisoformat(day) - dt.timedelta(days=1)).isoformat()
        print(pmu().collect_results(conn, yest)); print(collect_all(day))
        try:
            from .collect import zeturf
            print(zeturf.refresh_arrivals(conn, yest))        # arrivées hors PMU tombées après minuit
        except Exception as e:
            print({"zeturf_arrivals": "indisponible", "error": str(e)})
        try:
            print(pmu().refresh_shoes(conn, day))
        except Exception as e:
            print({"refresh_shoes": "indisponible", "error": str(e)})
        foreign_odds()
        print({"date": day, "races_exported": export.publish_day(conn, day)}); export.export_stats(conn)
    elif a.cmd == "backfill":                    # amorçage : N derniers jours (résultats + historiques)
        for i in range(a.days, 0, -1):
            d = (dt.date.fromisoformat(day) - dt.timedelta(days=i)).isoformat()
            print(collect_all(d, history=not a.no_history)); print(len(pmu().collect_results(conn, d)))
    elif a.cmd == "demo":                        # données fictives pour voir l'app sans réseau
        from . import synthetic
        for i, disc in enumerate(config.DISCIPLINES, 1):
            synthetic.simulate(conn, disc, days=40, races_per_day=3, predict_from=30, start="2025-03-01", reunion=i)
        d = conn.execute("SELECT MAX(date) FROM races").fetchone()[0]
        print({"demo_date": d, "races": export.publish_day(conn, d, predict=False)}); export.export_stats(conn)

    alertes.bilan()


if __name__ == "__main__":
    main()
