"""Riskjusterade mått för topplistan, ur dagliga portföljvärden vid stängning.

Avkastning per dag r_t = (V_t - F_t) / V_(t-1) - 1 med V_0 = startkapitalet, där F_t är
dagens överföringar in minus ut (de genomförs vid stängningen och tjänar inget samma dag).
Avkastningen är alltså tidsviktad: en överföring ändrar värdet men inte avkastningen.
Överavkastning e_t = r_t - r_f, där r_f är ligans riskfria dagränta (samma som
räntan på kassan, så att en portfölj med bara kassa får Sharpe 0).
Sharpe  = medel(e) / std(e) * sqrt(252)
Sortino = medel(e) / sqrt(medel(min(e, 0)^2)) * sqrt(252)
Avrundning till hela ören ger ett brus kring 1e-8 per dag. Spridning under
BRUS räknas som noll, annars skulle en riskfri portfölj få en godtycklig Sharpe.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from decimal import Decimal

from portfoljlabbet.motor import Liga

ARSDAGAR = 252
BRUS = 1e-6


@dataclass
class Matt:
    anvandare_id: str
    varde: float
    avkastning: float
    sharpe: float | None
    sortino: float | None
    volatilitet: float | None
    max_nedgang: float
    investeringsgrad: float
    dagar: int
    uppfyller_krav: bool


def dagar(liga: Liga, anvandare_id: str) -> list[tuple[str, float | None, float, float]]:
    """(datum, tidsviktad dagsavkastning, värde, kassa) per handelsdag sedan deltagaren gick med.
    Avkastningen är None om portföljen var tom dagen före (allt överfört)."""
    ut, fore = [], float(liga.startkapital)
    for d, v, k in liga.varden:
        if anvandare_id not in v:
            continue
        varde = float(v[anvandare_id])
        flode = float(liga.floden.get(d, {}).get(anvandare_id, 0))
        ut.append((d, (varde - flode) / fore - 1 if fore > 0 else None, varde, float(k[anvandare_id])))
        fore = varde
    return ut


def index(liga: Liga, anvandare_id: str, till: str | None = None) -> float:
    """Tidsviktat index (start = 1) efter sista handelsdagen före `till` (eller efter den senaste)."""
    x = 1.0
    for d, r, _, _ in dagar(liga, anvandare_id):
        if till is not None and d >= till:
            break
        if r is not None:
            x *= 1 + r
    return x


def matt(liga: Liga, anvandare_id: str, fran: str | None = None) -> Matt:
    """Måtten för handelsdagarna efter `fran` (alla om None)."""
    rader = [x for x in dagar(liga, anvandare_id) if fran is None or x[0] > fran]
    rf = float(Decimal(liga.parametrar["kassaranta_dag"]))
    r = [x[1] for x in rader if x[1] is not None]
    e = [x - rf for x in r]
    n = len(e)
    sharpe = sortino = vol = None
    if n >= 2:
        medel = sum(e) / n
        sd = math.sqrt(sum((x - medel) ** 2 for x in e) / (n - 1))
        vol = sd * math.sqrt(ARSDAGAR)
        sharpe = 0.0 if sd < BRUS else medel / sd * math.sqrt(ARSDAGAR)
        ned = math.sqrt(sum(min(x, 0.0) ** 2 for x in e) / n)
        sortino = 0.0 if ned < BRUS else medel / ned * math.sqrt(ARSDAGAR)
    idx = topp = 1.0
    maxned = 0.0
    for x in r:
        idx *= 1 + x
        topp = max(topp, idx)
        maxned = max(maxned, 1 - idx / topp)
    investerade = [1 - kassa / varde for _, _, varde, kassa in rader if varde > 0]
    grad = sum(investerade) / len(investerade) if investerade else 0.0
    krav = float(Decimal(liga.parametrar["min_investeringsgrad"]))
    varde = rader[-1][2] if rader else (float(liga.startkapital) if fran is None else 0.0)
    return Matt(anvandare_id, varde, idx - 1, sharpe, sortino, vol, maxned, grad, n,
                grad >= krav or not investerade)


def rankning(liga: Liga) -> str:
    """Ligans huvudlista: "sharpe" (standard, och för ligor skapade före parametern) eller "avkastning"."""
    return liga.parametrar.get("rankning", "sharpe")


def topplista(liga: Liga, fran: str | None = None, efter: str | None = None) -> list[Matt]:
    """Efter Sharpe: de som inte uppfyller investeringskravet hamnar sist. Efter avkastning: högst
    tidsviktad avkastning först (överföringar räknas inte), Sharpe avgör vid lika."""
    alla = [matt(liga, a, fran) for a in liga.deltagare]
    if (efter or rankning(liga)) == "avkastning":
        return sorted(alla, key=lambda m: (-m.avkastning, -(m.sharpe if m.sharpe is not None else -1e9)))
    return sorted(alla, key=lambda m: (not m.uppfyller_krav, -(m.sharpe if m.sharpe is not None else -1e9),
                                       -m.avkastning))


def preliminar(liga: Liga) -> bool:
    return len(liga.varden) < int(liga.parametrar.get("min_dagar_for_rankning", 20))
