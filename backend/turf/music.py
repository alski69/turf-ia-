"""Parsing de la « musique » (ex: 1a2a(24)0aDa5m). a=attelé m=monté p=plat h=haies s=steeple c=cross.
D=disqualifié/distancé, A=arrêté, T=tombé, R=refusé/retombé, 0=non placé (>9)."""
import re

_TOKEN = re.compile(r"([0-9datr])([amphsc])", re.I)
_PLACE_SCORE = {1: 1.0, 2: 0.7, 3: 0.5, 4: 0.3, 5: 0.18, 6: 0.1}
FAULTS = {"D": "DQ", "A": "ARRET", "T": "TOMBE", "R": "REFUS"}


def parse(music):
    """-> liste (récent d'abord) de dicts {place:int|None, fault:str|None, disc:'a'|'m'|...}."""
    s = re.sub(r"\(\d+\)", " ", str(music or ""))
    out = []
    for ch, disc in _TOKEN.findall(s):
        ch = ch.upper()
        if ch in FAULTS:
            out.append({"place": None, "fault": FAULTS[ch], "disc": disc.lower()})
        else:
            p = int(ch)
            out.append({"place": 10 if p == 0 else p, "fault": None, "disc": disc.lower()})
    return out


def item_score(it):
    if it["fault"]:
        return -0.3
    return _PLACE_SCORE.get(it["place"], 0.0)


def form(items, n=6, decay=0.85, discs=None):
    """Forme pondérée (récent plus lourd). None si aucune donnée."""
    sel = [i for i in items if discs is None or i["disc"] in discs][:n]
    if not sel:
        return None
    w = [decay ** k for k in range(len(sel))]
    return sum(wi * item_score(i) for wi, i in zip(w, sel)) / sum(w)


def fault_rate(items, n=10, discs=None):
    sel = [i for i in items if discs is None or i["disc"] in discs][:n]
    if not sel:
        return None
    return sum(1 for i in sel if i["fault"]) / len(sel)


def win_rate(items, n=10, discs=None):
    sel = [i for i in items if discs is None or i["disc"] in discs][:n]
    return None if not sel else sum(1 for i in sel if i["place"] == 1) / len(sel)


def tokens(music):
    """Musique lisible : '1a2a(24)0aDa' -> ['1a', '2a', '(24)', '0a', 'Da'] (années conservées comme repères)."""
    return re.findall(r"\(\d+\)|[0-9DATRdatr][amphscAMPHSC]", str(music or ""))
