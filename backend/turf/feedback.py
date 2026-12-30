"""Boucle de rétroaction post-course : règlement, diagnostic des écarts, ré-apprentissage des poids."""
from __future__ import annotations
import json, math, re, unicodedata
import numpy as np
from . import config
from . import db
from .disciplines import SPECS
from .engine import feature_names, get_weights, get_T, softmax, DEFAULT_T

PODIUM_W = (1.0, 0.5, 0.25)   # poids des places 1, 2, 3 dans l'apprentissage. Mesuré hors échantillon (validation chronologique, 2 026 courses) : mieux que « gagnant seul » dans les 4 disciplines (voir CHANGELOG_MOTEUR.md)
LR = 0.04          # pas d'apprentissage des poids
L2 = 0.15          # rappel vers les poids experts (évite la dérive)
EXCUSED = {"MALCHANCE", "FAUTE_ALLURE", "CHUTE", "INCIDENT_COURSE"}   # incidents non informatifs sur la valeur du cheval

KEYWORDS = [  # (tag, regex sur le commentaire d'après-course normalisé)
    ("MALCHANCE", r"enferme|gene|barre|bloque|boite|ecarte|mal parti|n.a pas eu de chance|coince|manque de place|handicape"),
    ("FAUTE_ALLURE", r"faute|galop|irregulier|disqualif|ete distancee?\b|distancement|decroche.*allure|rompu"),
    ("CHUTE", r"tombe|chute|desarconne|unseated"),
    ("TERRAIN", r"terrain|lourd|collant|souple|n.a pas apprecie le sol"),
    ("TACTIQUE", r"tactique|trop attentiste|mene|rythme|train lent|course lente|position|n.a pas ete ?pousse|ménagé|menage"),
]


def plackett_luce_grad(Z, wv, T, podium, clean):
    """Gradient de la log-vraisemblance Plackett-Luce du podium (1er, puis 2e parmi les restants, puis 3e), moyenné sur les places.
    Le gagnant seul donnait 1 signal par course ; le podium en donne jusqu'à 3 (les 2e/3e sont plus bruités : poids décroissant)."""
    grad, remaining, tot = np.zeros(Z.shape[1]), list(clean), 0.0
    for rank, k in enumerate(podium):
        idx = [clean.index(j) for j in remaining]
        pk = softmax(Z[idx] @ wv, T)
        yk = np.array([1.0 if j == k else 0.0 for j in remaining])
        wt = PODIUM_W[rank] if rank < len(PODIUM_W) else 0.0
        grad += wt * (Z[idx].T @ (yk - pk) / T); tot += wt
        remaining.remove(k)
    return grad / max(tot, 1e-9)


def _norm(s):
    return unicodedata.normalize("NFKD", str(s or "")).encode("ascii", "ignore").decode().lower()


def _diagnose(race, r, pr, going_apt_z):
    """Étiquettes d'erreur pour un partant dont le résultat s'écarte du pronostic."""
    tags = []
    code = r.get("finish_code") or "OK"
    if code == "TOMBE":
        tags.append("CHUTE")
    elif code in ("DQ", "ARRET"):       # « faute d'allure » n'a de sens qu'au trot ; au galop c'est un incident de course
        tags.append("FAUTE_ALLURE" if race["discipline"] in ("ATTELE", "MONTE") else "INCIDENT_COURSE")
    txt = _norm(r.get("comment"))
    for tag, rx in KEYWORDS:
        if tag == "FAUTE_ALLURE" and race["discipline"] not in ("ATTELE", "MONTE"):
            continue                    # « galop » est normal au plat
        if txt and re.search(rx, txt) and tag not in tags:
            tags.append(tag)
    gs = race.get("going_score")
    if gs is not None and gs >= 0.6 and going_apt_z is not None and going_apt_z < -0.3 and "TERRAIN" not in tags:
        tags.append("TERRAIN")
    return tags


def settle_race(conn, race_id):
    """À appeler quand l'arrivée officielle est en base. Retourne un résumé ou None."""
    race = db.rows(conn, "SELECT * FROM races WHERE race_id=?", (race_id,))[0]
    runners = db.rows(conn, "SELECT * FROM runners WHERE race_id=? AND status='PARTANT'", (race_id,))
    if not any(r["finish_pos"] == 1 for r in runners):
        return None
    _to_history(conn, race, runners)
    by_num = {r["num"]: r for r in runners}
    preds = partant_preds(db.rows(conn, "SELECT * FROM predictions WHERE race_id=?", (race_id,)), by_num)
    conn.execute("UPDATE races SET status='SETTLED' WHERE race_id=?", (race_id,))
    winner = next(r for r in runners if r["finish_pos"] == 1)
    if len(preds) < 3 or winner["num"] not in preds:
        conn.commit(); return {"race_id": race_id, "scored": False}
    disc, n = race["discipline"], len(runners)
    names = feature_names(disc)
    db.upsert(conn, "race_metrics", metric_row(race, runners, preds))

    # --- diagnostic par partant ---
    excused, tag_set = set(), set()
    for num, r in by_num.items():
        p = preds.get(num)
        if not p:
            continue
        pos = r["finish_pos"] or (n + 1)
        surprise_down = p["rank"] <= max(3, n // 3) and pos > max(n * 0.6, 4)
        surprise_up = pos <= 3 and p["rank"] > max(n * 0.6, 4)
        bad_code = (r.get("finish_code") or "OK") != "OK"
        if not (surprise_down or surprise_up or bad_code):
            continue
        z = json.loads(p["z_json"] or "{}")
        tags = _diagnose(race, r, p, z.get("going_apt"))
        if surprise_up and not tags:
            tags = ["SURPRISE_NON_EXPLIQUEE"]
        if surprise_down and not tags:
            tags = ["DECEPTION_NON_EXPLIQUEE"]
        if set(tags) & EXCUSED:
            excused.add(num)
        tag_set |= set(tags)
        db.upsert(conn, "post_mortem", {"race_id": race_id, "num": num, "pred_rank": p["rank"],
                  "actual_pos": r["finish_pos"], "tags": ",".join(tags),
                  "note": (r.get("comment") or "")[:200]})

    # --- mise à jour listwise des poids sur le lot « nettoyé » des incidents ---
    clean = [k for k in preds if k not in excused]
    if config.APPRENTISSAGE_AUTO and winner["num"] in clean and len(clean) >= 3:
        Z = np.array([[json.loads(preds[k]["z_json"]).get(f, 0.0) for f in names] for k in clean])
        W = get_weights(conn, disc); w0 = SPECS[disc]["weights"]
        wv = np.array([W[f] for f in names]); T = get_T(conn, disc)
        grad = plackett_luce_grad(Z, wv, T, [k for k in sorted(clean, key=lambda k: by_num[k]["finish_pos"] or 99)
                                               if by_num[k]["finish_pos"] and by_num[k]["finish_pos"] <= 3], clean)
        mult = np.ones(len(names))
        for i, f in enumerate(names):
            if "TERRAIN" in tag_set and f in SPECS[disc]["going_features"]:
                mult[i] = 3.0
            if "FAUTE_ALLURE" in tag_set and f in ("dq_rate", "gait_fault"):
                mult[i] = 2.0
        base = np.array([w0[f] for f in names])
        wv = wv + LR * mult * grad - LR * L2 * (wv - base)
        wv = np.clip(wv, np.minimum(0.0, base * 3), np.maximum(0.0, base * 3))
        db.set_state(conn, disc, "weights", {f: float(v) for f, v in zip(names, wv)})
        db.set_state(conn, disc, "n_updates", db.get_state(conn, disc, "n_updates", 0) + 1)
    conn.commit()
    return {"race_id": race_id, "scored": True, "winner_rank": preds[winner["num"]]["rank"],
            "tags": sorted(tag_set), "excused": len(excused)}


def partant_preds(preds, by_num):
    """Le pronostic tel que le joueur l'a vu, SANS les non-partants (un non-partant n'a jamais couru : ni perdant, ni gagnant).
    Rangs recalculés parmi les partants (1, 2, 3...) dans l'ordre du pronostic gardé."""
    ps = sorted((p for p in preds if p["num"] in by_num), key=lambda p: (p["rank"] or 99, p["num"]))
    return {p["num"]: {**p, "rank": i + 1} for i, p in enumerate(ps)}


def metric_row(race, runners, preds):
    """Ligne de race_metrics d'une course réglée (partants seulement ; probabilité du gagnant ramenée aux seuls partants)."""
    winners = [r for r in runners if r["finish_pos"] == 1 and r["num"] in preds]       # plusieurs en cas d'ex æquo
    winner = min(winners, key=lambda r: preds[r["num"]]["rank"])                           # le mieux classé donne le rang
    actual_top3 = {r["num"] for r in runners if r["finish_pos"] and r["finish_pos"] <= 3}
    pred_top3 = {k for k, p in preds.items() if p["rank"] <= 3}
    tot = sum(p["p_win"] or 0 for p in preds.values()) or 1.0
    wps = [(preds[w["num"]]["p_win"] or 0) / tot for w in winners]
    wp = sum(wps) / len(wps)
    role_hit = ",".join(sorted({preds[w["num"]]["role"] for w in runners
                                if w["finish_pos"] and w["finish_pos"] <= 3 and preds.get(w["num"], {}).get("role")}))
    return {"race_id": race["race_id"], "date": race["date"], "discipline": race["discipline"],
            "winner_rank": preds[winner["num"]]["rank"], "winner_p": wp, "top3_hits": len(actual_top3 & pred_top3),
            "logloss": sum(-math.log(max(v, 1e-4)) for v in wps) / len(wps), "role_hit": role_hit}


def _to_history(conn, race, runners):
    """Verse la course réglée dans l'historique (pour les futures lignes / aptitudes). Même course déjà connue (mêmes chevaux,
    autre source) : complétée ; une autre course au même libellé (« HANDICAP » à l'étranger) n'est jamais mélangée (db.store_hist)."""
    hid = f"{race['date']}|{(race['hippodrome'] or '').upper()}|{race['distance']}|{race['name']}"
    db.store_hist(conn, {"hist_id": hid, "date": race["date"], "hippodrome": (race["hippodrome"] or "").upper(),
                         "name": race["name"], "discipline": race["discipline"], "distance": race["distance"],
                         "going": race["going"], "track_type": race["track_type"], "field_size": len(runners),
                         "prize": race["prize"]},
                  [{"horse_key": r["horse_key"], "place": r["finish_pos"], "code": r.get("finish_code") or "OK",
                    "weight": r.get("weight"), "rk": (r["rk_ms"] / 1000.0) if r.get("rk_ms") else None, "margin": None,
                    "name": r.get("name")} for r in runners])


def recalibrate_temperature(conn, disc, last=400):
    """Cherche la température qui minimise la log-loss du vainqueur sur les dernières courses."""
    if not config.APPRENTISSAGE_AUTO:
        return {"discipline": disc, "fige": True}
    names = feature_names(disc)
    ids = db.rows(conn, """SELECT race_id FROM race_metrics WHERE discipline=? ORDER BY date DESC LIMIT ?""", (disc, last))
    data = []
    for r in ids:
        preds = db.rows(conn, "SELECT p.num, z_json, finish_pos FROM predictions p JOIN runners USING(race_id,num) "
                              "WHERE p.race_id=? AND runners.status='PARTANT'", (r["race_id"],))
        if any(p["finish_pos"] == 1 for p in preds):
            data.append((np.array([[json.loads(p["z_json"]).get(f, 0.0) for f in names] for p in preds]),
                         np.array([1 if p["finish_pos"] == 1 else 0 for p in preds])))
    if len(data) < 40:
        return None
    wv = np.array([get_weights(conn, disc)[f] for f in names])
    best = min(((np.mean([-math.log(max(softmax(Z @ wv, T)[y == 1][0], 1e-4)) for Z, y in data]), T)
                for T in np.arange(0.6, 8.01, 0.2)))
    db.set_state(conn, disc, "temperature", float(best[1]))
    conn.commit()
    return {"temperature": float(best[1]), "logloss": float(best[0]), "races": len(data)}


GUARD_MIN_RACES, GUARD_MARGIN = 80, 0.03


def guard_weights(conn, disc, last=200):
    """Garde-fou : compare la heuristique APPRISE (scores réellement émis avant chaque course, donc hors-échantillon)
    à la heuristique EXPERTE de départ rejouée sur les mêmes courses. Si l'apprentissage fait pire, retour aux poids experts."""
    if not config.APPRENTISSAGE_AUTO:
        return {"discipline": disc, "fige": True}
    names = feature_names(disc)
    w0 = np.array([SPECS[disc]["weights"][f] for f in names])
    T = get_T(conn, disc)
    rids = [r["race_id"] for r in db.rows(conn, "SELECT race_id FROM race_metrics WHERE discipline=? ORDER BY date DESC LIMIT ?", (disc, last))]
    on, base = [], []
    for rid in rids:
        ps = db.rows(conn, "SELECT p.heur_score, p.z_json, r.finish_pos FROM predictions p JOIN runners r USING(race_id,num) "
                           "WHERE p.race_id=? AND r.status='PARTANT'", (rid,))
        if len(ps) < 3 or not any(p["finish_pos"] == 1 for p in ps):
            continue
        y = np.array([p["finish_pos"] == 1 for p in ps])
        zs = np.array([[json.loads(p["z_json"]).get(f, 0.0) for f in names] for p in ps])
        on.append(-math.log(max(softmax([p["heur_score"] for p in ps], T)[y][0], 1e-4)))
        base.append(-math.log(max(softmax(zs @ w0, T)[y][0], 1e-4)))
    if len(on) < GUARD_MIN_RACES:
        return {"discipline": disc, "checked": False, "races": len(on)}
    a, b = float(np.mean(on)), float(np.mean(base))
    reverted = a > b + GUARD_MARGIN
    if reverted:
        db.set_state(conn, disc, "weights", {})                     # retour aux poids experts
        ev = db.get_state(conn, "GLOBAL", "events", [])
        ev.append({"date": __import__("datetime").date.today().isoformat(), "discipline": disc, "type": "ROLLBACK",
                   "text": f"{disc} : l'apprentissage faisait moins bien que les poids experts ({a:.3f} vs {b:.3f}) -> retour aux poids experts"})
        db.set_state(conn, "GLOBAL", "events", ev[-30:])
    conn.commit()
    return {"discipline": disc, "checked": True, "races": len(on), "learned_ll": a, "expert_ll": b, "reverted": reverted}
