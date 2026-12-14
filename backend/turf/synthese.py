"""Synthèse en une phrase par partant : ce qui change et ce qui compte pour CE cheval aujourd'hui, avec des chiffres mesurés
(jamais de promesse). Aucune IA générative : des règles et des seuils fixes sur la base de courses.

Chaque élément a un poids d'importance ; on garde les 3 plus importants. Ton : « + » (favorable), « − » (défavorable), « · » (info)."""
from __future__ import annotations
import logging
from datetime import date
from .expert import human, references, _rate
from .features import _history, trainer_context
from . import opportunity
from .shoes import label as shoe_label

MIN_N = 3          # échantillon minimal pour citer un taux


def _pct(k, n):
    return f"{k} placé{'s' if k > 1 else ''} sur {n}"


def _good(k, n, hi=0.6, lo=0.15):
    r = k / n
    return 1 if r >= hi else -1 if r <= lo else 0


def one(conn, race, r, d, hist, tctx):
    """-> (texte, ton) pour un partant. r : ligne partant (base), d : partant exporté (shoe_change, odds_trend…), hist : historique du cheval."""
    bits = []                                             # (importance, signe, texte)
    disc = race["discipline"]
    trot = disc in ("ATTELE", "MONTE")
    # 1. ferrure (trot) : changement par rapport à la dernière course
    ch = d.get("shoe_change")
    if ch:
        to, old = shoe_label(ch["to"]), shoe_label(ch["from"])
        if not ch.get("exact") and ch["from"] == "FERRE":
            old = "ferré (ou plaqué)"                      # course précédente lue avant la prise en compte du plaqué
        n, p = (lambda q: (q["n"], q["top3"]))(_rate(conn, "horse_key=? AND shoes=? AND date<?", (r["horse_key"], ch["to"], race["date"])))
        hist_txt = f" (déjà {_pct(p, n)} ainsi)" if n >= MIN_N else " (peu ou pas d'historique ainsi)" if n == 0 else ""
        if ch["kind"] == "DEFERRE":
            bits.append((10, 1 if n < MIN_N or p / n >= 0.3 else 0, f"{to.capitalize()} alors qu'il était {old} à sa dernière course{hist_txt}"))
        elif ch["kind"] == "REFERRE":
            msg = ("Redevient ferré" if ch["to"] == "FERRE" else f"Moins allégé : {to}")
            bits.append((9, 0, f"{msg} (il était {old} à sa dernière course)"))
        else:
            bits.append((9, 0, f"Ferrure modifiée : {to} (il était {old} à sa dernière course)"))
    elif disc in ("ATTELE", "MONTE") and r.get("shoes") and r["shoes"] != "FERRE":
        bits.append((2, 0, f"{shoe_label(r['shoes']).capitalize()} (pas de changement de ferrure relevé)"))
    # 2. jockey : changement / retrouvailles / entente
    hum = human(conn, race, r)
    last = opportunity._last_run(conn, r["horse_key"], race["date"])
    j, lj = r.get("jockey"), (last or {}).get("jockey")
    tn = hum["tandem"]
    if j and lj and j != lj:
        if tn and tn["n"] >= MIN_N and tn["top3"] / tn["n"] >= 0.5:
            bits.append((9, 1, f"Retrouve son jockey {j} ({_pct(tn['top3'], tn['n'])}{', ' + str(tn['wins']) + ' victoire' + ('s' if tn['wins'] > 1 else '') if tn['wins'] else ''})"))
        else:
            bits.append((5, 0, f"Change de jockey : {j} remplace {lj}"))
    elif tn and tn["n"] >= MIN_N and _good(tn["top3"], tn["n"]):
        g = _good(tn["top3"], tn["n"])
        bits.append((7, g, f"{'Bon' if g > 0 else 'Mauvais'} duo avec {j} ({_pct(tn['top3'], tn['n'])})"))
    # 3. entraîneur : réussite avec le cheval, forme récente, duo jockey/entraîneur
    ht = hum["horse_trainer"]
    if ht and ht["n"] >= MIN_N and _good(ht["top3"], ht["n"]) > 0:
        bits.append((6, 1, f"Réussit avec son entraîneur ({_pct(ht['top3'], ht['n'])})"))
    st = ((tctx or {}).get("stats") or {}).get("d75")
    if st and st["runs"] >= 10:
        rate = st["places"] / st["runs"]
        if rate >= 0.45:
            bits.append((5, 1, f"Entraîneur en forme ({round(100 * rate)}% placés sur {st['runs']} courses/75 j)"))
        elif rate <= 0.12:
            bits.append((5, -1, f"Entraîneur en méforme ({round(100 * rate)}% placés sur {st['runs']} courses/75 j)"))
    jt = hum["jockey_trainer"]
    if jt and jt["n"] >= 8 and jt["top3"] / jt["n"] >= 0.5:
        bits.append((4, 1, f"Duo jockey/entraîneur performant ({round(100 * jt['top3'] / jt['n'])}% placés sur {jt['n']} courses)"))
    # 4. hippodrome et distance
    ref = references(hist, race)
    tr_ = ref["same_track"]
    if tr_["n"] >= 2:
        g = _good(tr_["top3"], tr_["n"], 0.6, 0.0 if tr_["n"] < 4 else 0.15)
        if g:
            bits.append((8 if g > 0 else 5, g, f"{'À l’aise' if g > 0 else 'Jamais placé'} sur cet hippodrome ({_pct(tr_['top3'], tr_['n'])})"
                         if g > 0 else f"Jamais placé sur cet hippodrome ({tr_['n']} courses)"))
    ds = ref["distance_runs"]
    if ds["n"] >= MIN_N and _good(ds["top3"], ds["n"]) > 0:
        bits.append((4, 1, f"À l’aise sur la distance ({_pct(ds['top3'], ds['n'])})"))
    # 5. fraîcheur et marché
    if hist:
        rest = (date.fromisoformat(race["date"]) - date.fromisoformat(hist[0]["date"])).days
        if rest >= 75:
            bits.append((4, 0, f"Revient après {rest} jours d'absence"))
        elif hist[0].get("place") == 1 and (hist[0].get("code") or "OK") == "OK":
            bits.append((3, 1, f"Sur une victoire (dernière course il y a {rest} j)"))
    elif r.get("unraced"):
        bits.append((6, 0, "Inédit : aucune référence"))
    if d.get("odds_trend") == "down":
        bits.append((5, 1, "Cote en baisse (soutenu par le marché)"))
    elif d.get("odds_trend") == "up":
        bits.append((3, -1, "Cote en hausse"))
    if not bits:
        return "Pas d'élément marquant : profil dans la moyenne du lot.", 0
    bits.sort(key=lambda b: -b[0])
    top = bits[:3]
    score = sum(b[1] for b in top)
    return " ; ".join(b[2] for b in top) + ".", (1 if score > 0 else -1 if score < 0 else 0)


def build(conn, race, rrows, out_runners):
    """{num: {"text", "tone"}} pour tous les partants de la course."""
    try:
        by = {x["num"]: x for x in out_runners}
        hist = _history(conn, [r["horse_key"] for r in rrows], race["date"])
        out = {}
        for r in rrows:
            d = by.get(r["num"], {})
            text, tone = one(conn, race, r, d, hist.get(r["horse_key"], []), d.get("trainer_ctx"))
            out[r["num"]] = {"text": text, "tone": tone}
        return out
    except Exception:                       # la synthèse est un confort d'affichage : jamais de blocage de la publication
        logging.getLogger(__name__).exception("synthèse indisponible pour %s", race.get("race_id"))
        return {}
