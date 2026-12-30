"""Export JSON statique consommé par la PWA (hébergée gratuitement sur GitHub Pages)."""
from __future__ import annotations
import json, os, pathlib, datetime as dt
from . import alertes, db, engine, config, music, opportunity, expert, outsider, synthese, shoes, combos
from .lines import compute_lines
from .features import trainer_context, race_inputs


def _write(path: pathlib.Path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, ensure_ascii=False, separators=(",", ":")))


def _opp(p, num):
    """Une confrontation vue du cheval `num` : adversaire, course passée, places, avantage recalculé pour aujourd'hui."""
    mine = p["a"] == num                                   # a = celui qui a fini devant
    edge = p.get("edge_a")
    return {"num": p["b"] if mine else p["a"], "name": p["b_name"] if mine else p["a_name"],
            "date": p["date"], "hippodrome": p["hippodrome"], "dist": p["dist"],
            "place": p["place_a"] if mine else p["place_b"], "opp_place": p["place_b"] if mine else p["place_a"],
            "edge": None if edge is None else (edge if mine else -edge), "unit": p.get("unit")}


def _dedupe(items, key, date_keys):
    """Garde la ligne la plus récente quand deux enregistrements décrivent la même course à ±1 jour."""
    out = {}
    for it in sorted(items, key=lambda i: max(i[k] for k in date_keys), reverse=True):
        out.setdefault(key(it), it)
    return list(out.values())


def horse_lines(num, line_data, names):
    """Lignes d'UN cheval : directes (battus / battants + décompte) et indirectes (A > B > X). Valeurs vides si pas de données."""
    pairs, chains = line_data.get("pairs", []), line_data.get("chains", [])
    k = lambda o: (o["num"], o["dist"], o["place"], o["opp_place"], (o["date"] or "")[:7])
    beat = _dedupe([_opp(p, num) for p in pairs if p["a"] == num], k, ("date",))
    lost = _dedupe([_opp(p, num) for p in pairs if p["b"] == num], k, ("date",))
    chains = _dedupe(chains, lambda c: (c["a"], c["x"], c["via"], c["dist1"], c["dist2"], c["d1"][:7], c["d2"][:7]), ("d1", "d2"))
    mk = lambda c: {"a": c["a"], "a_name": names.get(c["a"]), "x": c["x"], "x_name": names.get(c["x"]), "via": c["via"],
                    "via_num": c.get("via_num"), "d1": c["d1"], "h1": c["h1"], "dist1": c["dist1"],
                    "d2": c["d2"], "h2": c["h2"], "dist2": c["dist2"]}
    return {"beat": beat[:12], "lost": lost[:12], "beat_count": len({b["num"] for b in beat}),
            "lost_count": len({b["num"] for b in lost}),
            "beat_nums": sorted({b["num"] for b in beat}), "lost_nums": sorted({b["num"] for b in lost}), "field": max(len(names) - 1, 0),
            "indirect_up": [mk(c) for c in chains if c["x"] == num][:6],        # A > B > ce cheval
            "indirect_down": [mk(c) for c in chains if c["a"] == num][:6]}      # ce cheval > B > X


def favorite_lines(ref, line_data, names, pwin):
    """Position de chaque partant face à la référence `ref` (favori du marché), d'après les confrontations déjà calculées.
    Statuts, dans cet ordre de priorité :
      BEAT_DIRECT (a battu la référence en course), BEAT_INDIRECT (X > B > réf.), LOST_DIRECT, LOST_INDIRECT,
      MET      : se sont croisés mais sans ordre exploitable (non-classés, incident) -> pas une ligne, mais pas « Aucune ligne » ;
      NO_DATA  : l'un des deux n'a aucune course connue chez nous -> on ne peut rien conclure ;
      NONE     : « Aucune ligne », uniquement si les deux ont un historique et ne se sont jamais croisés, ni directement ni indirectement.
    Lecture seule des lignes : n'influence aucun calcul de pronostic."""
    pairs, chains = line_data.get("pairs", []), line_data.get("chains", [])
    meetings = line_data.get("meetings", [])
    hist = line_data.get("with_history")
    hist = None if hist is None else set(hist)                   # None : ancienne donnée, on ne sait pas -> comportement d'avant
    key = lambda o: (o["dist"], o["place"], o["opp_place"], (o["date"] or "")[:7])
    ckey = lambda c: (c["via"], c["dist1"], c["dist2"], c["d1"][:7], c["d2"][:7])
    mk = lambda c: {"a": c["a"], "a_name": names.get(c["a"]), "x": c["x"], "x_name": names.get(c["x"]), "via": c["via"],
                    "via_num": c.get("via_num"), "d1": c["d1"], "h1": c["h1"], "dist1": c["dist1"],
                    "d2": c["d2"], "h2": c["h2"], "dist2": c["dist2"]}
    by = {}
    for n in names:
        if n == ref:
            continue
        bd = _dedupe([_opp(p, n) for p in pairs if p["a"] == n and p["b"] == ref], key, ("date",))
        ld = _dedupe([_opp(p, n) for p in pairs if p["a"] == ref and p["b"] == n], key, ("date",))
        bi = _dedupe([c for c in chains if c["a"] == n and c["x"] == ref], ckey, ("d1", "d2"))
        li = _dedupe([c for c in chains if c["a"] == ref and c["x"] == n], ckey, ("d1", "d2"))
        mt = [m for m in meetings if {m["a"], m["b"]} == {n, ref}]
        no_hist = None if hist is None else [w for w, k in (("self", n), ("ref", ref)) if k not in hist]
        st = ("BEAT_DIRECT" if bd else "BEAT_INDIRECT" if bi else "LOST_DIRECT" if ld else "LOST_INDIRECT" if li
              else "MET" if mt else "NO_DATA" if no_hist else "NONE")
        mine = lambda m: {"date": m["date"], "hippodrome": m["hippodrome"], "dist": m["dist"],
                          "place": m["place_a"] if m["a"] == n else m["place_b"], "opp_place": m["place_b"] if m["a"] == n else m["place_a"],
                          "code": m["code_a"] if m["a"] == n else m["code_b"], "opp_code": m["code_b"] if m["a"] == n else m["code_a"]}
        by[str(n)] = {"status": st, "direct": (bd or ld)[:3], "indirect": [mk(c) for c in (bi or li)[:3]],
                      "n_direct": len(bd or ld), "n_indirect": len(bi or li),
                      "met": [mine(m) for m in mt][:3] if st == "MET" else [], "no_hist": no_hist if st == "NO_DATA" else None}
    order = {"BEAT_DIRECT": 0, "BEAT_INDIRECT": 1}
    top = sorted((int(n) for n, v in by.items() if v["status"] in order), key=lambda n: (order[by[str(n)]["status"]], -(pwin.get(n) or 0)))[:3]
    return {"by_num": by, "top": top}


def _shoe_change(conn, race, x):
    """Changement de ferrure par rapport à la DERNIÈRE course connue du cheval (trot seulement), plaqué compris.
    Course précédente lue avant la prise en compte du plaqué : seule la partie « déferré » est comparée (aucun faux changement)."""
    if race.get("discipline") not in ("ATTELE", "MONTE") or not x.get("horse_key"):
        return None
    last = opportunity._last_run(conn, x["horse_key"], race["date"]) or {}
    return shoes.change(last.get("shoes"), last.get("shoes_raw") is not None, x.get("shoes"))


def pick_history(conn, rid, res, info, record):
    """Historique de « Notre pronostic » : les 3 premiers à chaque calcul fait AVANT le départ, avec son heure.
    Écrit dans sa propre table, lue par personne d'autre que l'affichage ; ne change aucun calcul."""
    conn.execute("CREATE TABLE IF NOT EXISTS pick_history (race_id TEXT, at TEXT, picks_json TEXT, PRIMARY KEY (race_id, at))")
    if record:
        picks = [{"num": t["num"], "name": t["name"], "odds": info.get(t["num"], {}).get("odds")} for t in res["runners"][:3]]
        conn.execute("INSERT OR REPLACE INTO pick_history VALUES (?,?,?)",
                     (rid, dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"), json.dumps(picks, ensure_ascii=False)))
        conn.commit()
    return [{"at": r["at"], "picks": json.loads(r["picks_json"])}
            for r in db.rows(conn, "SELECT at, picks_json FROM pick_history WHERE race_id=? ORDER BY at", (rid,))]


def export_day(conn, date_iso, out=None, predict=True, main=True, only=None, record=True):
    out = pathlib.Path(out or config.EXPORT_DIR)
    ids = db.rows(conn, "SELECT race_id FROM races WHERE date=? ORDER BY reunion, course", (date_iso,))
    if only is not None:
        ids = [r for r in ids if r["race_id"] in only]
    summary = []
    try:
        calib = outsider.calibration(conn, real_race_ids(conn))
    except Exception as e:
        alertes.signaler("export.export_day.calib", e)
        calib = {"base": {"n": 0}, "by_min": {}}
    for r in ids:
        rid = r["race_id"]
        n = conn.execute("SELECT COUNT(*) FROM runners WHERE race_id=? AND status='PARTANT'", (rid,)).fetchone()[0]
        if n < 3:
            continue
        status, start_ts = conn.execute("SELECT status, start_ts FROM races WHERE race_id=?", (rid,)).fetchone()
        # Le pronostic gardé (Mémoire, bilan, apprentissage) est la DERNIÈRE version affichée avant le départ : chaque publication
        # antérieure au départ l'enregistre (relevés de cotes compris). Jamais après le départ, jamais une course réglée.
        if start_ts:
            store = status != "SETTLED" and _now_ms() < start_ts
        else:
            store = predict and status != "SETTLED"
        if not record:                                            # variante de lecture (application bis) : n'enregistre jamais rien
            store = False
        res = engine.analyse_race(conn, rid, store=store)
        if res is None:
            continue
        if store and os.environ.get("TURF_SHADOW_DIR"):          # mode parallèle : enregistre À PART la version « ombre » ; ne modifie rien ici, ne lève jamais
            try:
                from . import shadow
                shadow.record(conn, res, rid)
            except Exception as e:
                alertes.signaler("export.export_day.ombre", e)
        race = res["race"]
        actual = {x["num"]: x["finish_pos"] for x in db.rows(conn, "SELECT num, finish_pos FROM runners WHERE race_id=?", (rid,))}
        pm = {x["num"]: x["tags"] for x in db.rows(conn, "SELECT num, tags FROM post_mortem WHERE race_id=?", (rid,))}
        _, all_rows = race_inputs(conn, rid)
        absent = res.get("long_absent") or {}
        rrows = all_rows
        info = {x["num"]: x for x in rrows}
        trainers = trainer_context(conn, race, rrows)
        names = {x["num"]: x["name"] for x in rrows}
        line_data = res.get("line_data") or {}
        zmap = {d["num"]: dict(d.get("z") or {}) for d in res["runners"]}
        for d in res["runners"]:
            d["finish_pos"] = actual.get(d["num"]); d["post_mortem"] = pm.get(d["num"])
            d.pop("z", None)
            x = info.get(d["num"], {})
            d.update({"music": x.get("music") or "", "music_tokens": music.tokens(x.get("music")),
                      "shoes": x.get("shoes"), "blinkers": bool(x.get("blinkers")), "unraced": bool(x.get("unraced")),
                      "age": x.get("age"), "sex": x.get("sex"), "nb_races": x.get("nb_races"), "nb_wins": x.get("nb_wins"),
                      "weight": x.get("weight"), "draw": x.get("draw"), "extra_dist": x.get("extra_dist") or 0,
                      "handicap_value": x.get("handicap_value"), "trainer": x.get("trainer"),
                      "trainer_ctx": trainers.get(d["num"]), "shoe_change": _shoe_change(conn, race, x)})
        # cotes (PMU) : favori du marché = plus petite cote ; strictement informatif, jamais utilisé pour calculer nos pronostics ici
        priced = sorted((d["odds"], d["num"]) for d in res["runners"] if d.get("odds"))
        favs = {n: i + 1 for i, (_, n) in enumerate(priced)}
        if race.get("source") == "ZETURF":                 # pronostic indicatif : pas de rôle Base/Outsider/Tocard (trop peu de données)
            for d in res["runners"]:
                d["role"] = None
        for d in res["runners"]:
            ref = info.get(d["num"], {}).get("odds_ref")
            d["odds_ref"] = ref
            d["odds_trend"] = (None if not (d.get("odds") and ref) else "down" if d["odds"] < ref * 0.9 else "up" if d["odds"] > ref * 1.1 else "flat")
            d["fav_rank"] = favs.get(d["num"])
        syn = synthese.build(conn, race, rrows, res["runners"])
        for d in res["runners"]:
            d["synthese"] = syn.get(d["num"])
        fav = next(({"num": n, "name": names.get(n), "odds": o} for o, n in priced[:1]), None)
        # référence des lignes : favori du marché (cotes PMU) ; à défaut, tête de notre propre pronostic (indiqué comme tel)
        ref_kind, ref_num = ("market", fav["num"]) if fav else ("model", res["runners"][0]["num"] if res["runners"] else None)
        fav_lines = None
        if ref_num is not None:
            fl = favorite_lines(ref_num, line_data, names, {d["num"]: d["p_win"] for d in res["runners"]})
            fav_lines = {"ref_num": ref_num, "ref_name": names.get(ref_num), "ref_kind": ref_kind,
                         "ref_odds": fav["odds"] if fav else None, **fl}
            for d in res["runners"]:
                d["vs_fav"] = "REF" if d["num"] == ref_num else (fl["by_num"].get(str(d["num"])) or {}).get("status")
        # détection d'opportunités : bloc isolé, en lecture seule (n'altère ni probabilités, ni classement, ni rôles)
        try:
            opp = opportunity.analyse(conn, race, rrows, res["runners"], fav_lines)
        except Exception as e:                                    # jamais bloquant pour la publication
            alertes.signaler("export.export_day.opp", e)
            opp = {"error": str(e)}
        try:                                                      # méthode experte : bloc séparé, lecture seule
            # à Vincennes, la méthode experte a ses propres lignes (Vincennes seul) ; le pronostic et les autres blocs ne changent pas
            erace, elines, eopp = race, line_data, opp
            if "VINCENNES" in (race.get("hippodrome") or "").upper():
                erace = {**race, "expert_lines": True}
                elines = compute_lines(conn, erace, rrows)
                eopp = opportunity.analyse(conn, erace, rrows, res["runners"], fav_lines and
                    {**fav_lines, **favorite_lines(ref_num, elines, names, {d["num"]: d["p_win"] for d in res["runners"]})})
            ref = (eopp.get("ref") or {}).get("num")          # « meilleurs face aux adversaires communs » : seulement si même référence (le favori)
            better = [c["num"] for c in (eopp.get("cross") or {}).values() if c.get("verdict") == "SUPERIEUR"] if fav and ref == fav["num"] else []
            crossed = None                                # meilleurs face aux adversaires communs, contre CHACUN des 3 favoris
            if priced:
                crossed = set()
                for _, n in priced[:3]:
                    o = eopp if n == ref else opportunity.analyse(conn, erace, rrows, res["runners"],
                        {"ref_num": n, "ref_name": names.get(n), "ref_kind": "market", "ref_odds": info.get(n, {}).get("odds"),
                         **favorite_lines(n, elines, names, {d["num"]: d["p_win"] for d in res["runners"]})})
                    crossed |= {c["num"] for c in (o.get("cross") or {}).values() if c.get("verdict") == "SUPERIEUR"}
            exp = expert.analyse(conn, erace, rrows, res["runners"], elines, better, crossed)
        except Exception as e:
            alertes.signaler("export.export_day.exp", e)
            exp = {"error": str(e)}
        choice = None
        if race.get("source") == "ZETURF":                        # étranger : données pour l'analyse des favoris saisis à la main
            try:
                choice = expert.choice_data(conn, race, rrows, res["runners"], line_data)
            except Exception as e:
                alertes.signaler("export.export_day.choice", e)
                choice = None
        try:                                                      # outsiders : bloc séparé, lecture seule, taux MESURÉS sur nos courses réelles
            outs = outsider.analyse(race, res["runners"], zmap, info, fav_lines, calib)
        except Exception as e:
            alertes.signaler("export.export_day.outs", e)
            outs = {"status": "error", "error": str(e)}
        try:                                                      # « À surveiller » (attelé) : information à part, lecture seule
            wat = outsider.watch(race, res["runners"], zmap, info)
        except Exception as e:
            alertes.signaler("export.export_day.wat", e)
            wat = {"status": "error", "error": str(e)}
        try:                                                      # repères cheval × jockey × entraîneur × hippodrome : bloc séparé, lecture seule
            cmb = combos.analyse(conn, race, rrows, res["runners"])
        except Exception as e:
            alertes.signaler("export.export_day.cmb", e)
            cmb = {"status": "error", "error": str(e)}
        ze = None
        if race.get("source") == "ZETURF" or not priced:          # hors PMU, ou PMU sans aucune cote : affichage seul, lues APRÈS tous les calculs, dans une table à part
            try:
                from .collect import canalturf
                ze = canalturf.latest(conn, rid)
            except Exception as e:
                alertes.signaler("export.export_day.ze", e)
                ze = None
        try:                                                      # historique du pronostic : jamais bloquant
            history = pick_history(conn, rid, res, info, store and bool(start_ts)) if record else []
        except Exception as e:
            alertes.signaler("export.export_day.historique", e)
            print({"pick_history": "indisponible", "error": str(e)})
            history = []
        meta = {k: race[k] for k in ("race_id", "date", "reunion", "course", "hippodrome", "name", "discipline", "distance",
                                    "track_type", "going", "corde", "start_mode", "prize", "start_ts", "status", "source")}
        meta["weather"] = json.loads(race["weather_json"]) if race.get("weather_json") else None
        lines_by_horse = {str(n): horse_lines(n, line_data, names) for n in names}      # détail ; absent de la vue liste
        meta["long_absent"] = [{"num": x["num"], "name": x["name"], "days": absent[x["num"]]} for x in all_rows if x["num"] in absent]
        meta["favorite"] = fav
        meta["odds_count"] = len(priced)
        meta["odds_at"] = race.get("odds_at")                    # heure (UTC) du dernier relevé des cotes : « cotes de 11:44 »
        _write(out / "races" / f"{rid}.json", {**meta, "runners": res["runners"], "lines_by_horse": lines_by_horse,
                                                "fav_lines": fav_lines, "opportunities": opp, "expert": exp, "expert_choice": choice, "ze_odds": ze, "pick_history": history, "alt_bis": bool(record and db.psf_group(race)), "outsiders": outs, "watch": wat, "combos": cmb,
                                                "lines": [],           # compat. anciennes versions de l'app (ne plus l'utiliser)
                                                "model": res["model"]})
        top = res["runners"][:3]
        summary.append({**meta, "n": len(res["runners"]), "picks": [{"num": t["num"], "name": t["name"], "role": t["role"],
                         "confidence": round(t["confidence"], 1),
                         "odds": info.get(t["num"], {}).get("odds")} for t in top],
                        "vuln": (opp or {}).get("vulnerability", {}).get("index") if isinstance(opp, dict) else None,
                        "winner": next((d["num"] for d in res["runners"] if d["finish_pos"] == 1), None)})
    if not record:
        return len(summary)
    if summary:
        idx = {"date": date_iso, "generated": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"), "races": summary}
        _write(out / f"index-{date_iso}.json", idx)               # un index par jour : les anciens écrans ne perdent plus leurs courses
        if main:
            _write(out / "index.json", idx)                       # jour courant (compat. anciennes versions)
    days = sorted((f.stem[6:] for f in out.glob("index-*.json")), reverse=True)[:3]
    if days:
        _write(out / "days.json", {"latest": days[0], "days": days})
    return len(summary)


def publish_day(conn, date_iso, out=None, predict=True):
    """Publie `date_iso` ET la veille (arrivées, lignes, résultats restent consultables, y compris sur un écran resté ouvert)."""
    n = export_day(conn, date_iso, out=out, predict=predict)
    prev = (dt.date.fromisoformat(date_iso) - dt.timedelta(days=1)).isoformat()
    try:
        export_day(conn, prev, out=out, predict=False, main=(n == 0))     # jour cible vide (panne de collecte) : la veille reste la page d'accueil
    except Exception as e:                                        # la veille est un bonus : jamais bloquant
        alertes.signaler("export.publish_day.11", e)
        print({"prev_day_export": "échec", "error": str(e)})
    for d in (date_iso, prev):
        try:
            export_bis(conn, d, out=out)
        except Exception as e:                                    # la bis retombe alors sur les données principales
            alertes.signaler("export.publish_day.12", e)
            print({"bis_export": "échec", "error": str(e)})
    return n


def export_bis(conn, date_iso, out=None):
    """Application bis : pour les courses touchées par le regroupement PSF, publie À PART (bis/races/) l'ancien calcul,
    « même hippodrome seulement ». Lecture seule : rien n'est enregistré, l'application principale n'est pas modifiée."""
    ids = {r["race_id"] for r in db.rows(conn, "SELECT * FROM races WHERE date=?", (date_iso,)) if db.psf_group(r)}
    if not ids:
        return 0
    groups = db.PSF_GROUPS
    db.PSF_GROUPS = ()
    try:
        return export_day(conn, date_iso, out=pathlib.Path(out or config.EXPORT_DIR) / "bis", predict=False, main=False,
                          only=ids, record=False)
    finally:
        db.PSF_GROUPS = groups


def _now_ms():
    return dt.datetime.now(dt.timezone.utc).timestamp() * 1000


def real_race_ids(conn):
    """Courses dont le pronostic a été produit AVANT le départ (les rejeux sur le passé sont exclus de tout affichage de réussite)."""
    ids = set()
    # le DERNIER enregistrement d'un partant doit précéder le départ : une seule ligne ancienne (cheval devenu non-partant)
    # ne suffit plus à valider un pronostic réécrit après coup (15 courses du 13/12).
    for r in db.rows(conn, """SELECT r.race_id, r.start_ts, MAX(p.created_at) c FROM races r JOIN predictions p USING(race_id)
                              JOIN runners ru ON ru.race_id=p.race_id AND ru.num=p.num
                              WHERE r.status='SETTLED' AND ru.status='PARTANT' GROUP BY r.race_id"""):
        try:
            if r["start_ts"] and dt.datetime.fromisoformat(r["c"]).timestamp() * 1000 < r["start_ts"]:
                ids.add(r["race_id"])
        except Exception as e:
            alertes.signaler("export.real_race_ids.13", e)
    return ids


def export_stats(conn, out=None):
    out = pathlib.Path(out or config.EXPORT_DIR)
    real = real_race_ids(conn) - db.bilan_excluded(conn)     # Bilan : courses françaises uniquement à partir du 22/12/2026
    per = {}
    for disc in config.DISCIPLINES:
        m = [x for x in db.rows(conn, "SELECT * FROM race_metrics WHERE discipline=? ORDER BY date DESC LIMIT 300", (disc,)) if x["race_id"] in real]
        if not m:
            continue
        n = len(m)
        per[disc] = {"races": n,
                     "winner_is_top1": round(sum(x["winner_rank"] == 1 for x in m) / n, 3),
                     "winner_in_top3": round(sum(x["winner_rank"] <= 3 for x in m) / n, 3),
                     "avg_winner_rank": round(sum(x["winner_rank"] for x in m) / n, 2),
                     "avg_top3_hits": round(sum(x["top3_hits"] for x in m) / n, 2),
                     "logloss": round(sum(x["logloss"] for x in m) / n, 3),
                     "updates": db.get_state(conn, disc, "n_updates", 0),
                     "temperature": db.get_state(conn, disc, "temperature", engine.DEFAULT_T),
                     "gbm_alpha": db.get_state(conn, disc, "gbm_alpha", 0.0)}
    bins = {}
    for x in db.rows(conn, """SELECT p.race_id, p.confidence c, r.finish_pos f, COALESCE(p.places, 3) k FROM predictions p
                              JOIN runners r USING(race_id,num) WHERE r.finish_pos IS NOT NULL"""):
        if x["race_id"] in real:
            b = bins.setdefault(int(min(x["c"] or 0, 79.9) / 10) * 10, [0, 0]); b[0] += 1; b[1] += x["f"] <= x["k"]          # réussite = place payée (2 ou 3 selon le pronostic)
    cal = [{"bin": k, "n": v[0], "hit": v[1] / v[0]} for k, v in sorted(bins.items())]
    excl = db.bilan_excluded(conn)
    tags = [x for x in db.rows(conn, """SELECT pm.tags, pm.race_id FROM post_mortem pm WHERE pm.tags<>''""") if x["race_id"] not in excl]
    cnt = {}
    for x in tags:
        cnt[x["tags"]] = cnt.get(x["tags"], 0) + 1
    tags = [{"tags": k, "n": v} for k, v in sorted(cnt.items(), key=lambda t: -t[1])[:12]]
    from . import report
    export_memory(conn, out)
    _write(out / "learning.json", report.build(conn))
    _write(out / "stats.json", {"per_discipline": per, "calibration": cal, "error_causes": tags})


def export_memory(conn, out=None, days=90):
    """Mémoire : pour chaque jour passé, nos pronostics figés face aux arrivées réelles (fichier par jour, index léger)."""
    out = pathlib.Path(out or config.EXPORT_DIR)
    real = real_race_ids(conn)
    dates = [d["date"] for d in db.rows(conn, """SELECT DISTINCT r.date FROM races r JOIN predictions p USING(race_id)
             WHERE r.status='SETTLED' ORDER BY r.date DESC LIMIT ?""", (days,))]
    index = []
    for date in dates:
        races = []
        for r in db.rows(conn, """SELECT race_id, reunion, course, hippodrome, name, discipline, distance, start_ts FROM races
                                  WHERE date=? AND status='SETTLED' ORDER BY reunion, course""", (date,)):
            rid = r["race_id"]
            if rid not in real:                       # les simulations sur le passé ne sont jamais affichées
                continue
            rn = {x["num"]: x for x in db.rows(conn, "SELECT num, name, odds, finish_pos, status FROM runners WHERE race_id=?", (rid,))}
            pr = db.rows(conn, "SELECT num, rank, role, confidence, p_win, created_at FROM predictions WHERE race_id=? ORDER BY rank", (rid,))
            pr = [p for p in pr if (rn.get(p["num"]) or {}).get("status") == "PARTANT"]   # un non-partant n'a jamais couru
            if not pr:
                continue
            picks = [{"num": p["num"], "name": (rn.get(p["num"]) or {}).get("name"), "rank": i + 1, "role": p["role"],
                      "confidence": round(p["confidence"] or 0, 1), "odds": (rn.get(p["num"]) or {}).get("odds"),
                      "finish_pos": (rn.get(p["num"]) or {}).get("finish_pos")} for i, p in enumerate(pr[:3])]
            arr = sorted((x for x in rn.values() if x["finish_pos"] and x["status"] == "PARTANT"), key=lambda x: x["finish_pos"])[:5]
            win = arr[0]["num"] if arr else None
            # « réel » = pronostic produit AVANT le départ ; sinon simulation rétroactive (rattrapage d'apprentissage sur le passé)
            try:
                made = max(dt.datetime.fromisoformat(x["created_at"]).timestamp() for x in pr) * 1000
                is_real = bool(r["start_ts"]) and made < r["start_ts"]
            except Exception as e:
                alertes.signaler("export.export_memory.is_real", e)
                is_real = False
            r = {k: v for k, v in r.items() if k != "start_ts"}
            races.append({**r, "real": is_real, "picks": picks, "arrival": [{"pos": a["finish_pos"], "num": a["num"], "name": a["name"], "odds": a["odds"]} for a in arr],
                          "winner_found": bool(win and picks and picks[0]["num"] == win),
                          "winner_in_top3": bool(win and win in [p["num"] for p in picks]),
                          "top3_hits": len({p["num"] for p in picks} & {a["num"] for a in arr[:3]})})
        if not races:
            continue
        _write(out / "memory" / f"{date}.json", {"date": date, "races": races})
        n = len(races)
        nr = sum(x["real"] for x in races)
        index.append({"date": date, "races": n, "real": nr,
                      "real_top1": sum(x["winner_found"] for x in races if x["real"]),
                      "real_top3": sum(x["winner_in_top3"] for x in races if x["real"]), "winner_top1": sum(x["winner_found"] for x in races),
                      "winner_top3": sum(x["winner_in_top3"] for x in races),
                      "top3_hits": sum(x["top3_hits"] for x in races)})
    _write(out / "memory" / "index.json", {"days": index})
    return len(index)
