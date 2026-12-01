"""Riskjusterade mått för topplistan, ur dagliga portföljvärden vid stängning.

Avkastning per dag r_t = V_t / V_(t-1) - 1 med V_0 = startkapitalet.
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


def matt(liga: Liga, anvandare_id: str) -> Matt:
    start = float(liga.startkapital)
    serie = [start] + [float(v[1][anvandare_id]) for v in liga.varden if anvandare_id in v[1]]
    kassor = [float(v[2][anvandare_id]) for v in liga.varden if anvandare_id in v[2]]
    rf = float(Decimal(liga.parametrar["kassaranta_dag"]))
    r = [serie[i] / serie[i - 1] - 1 for i in range(1, len(serie))]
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
    topp, maxned = serie[0], 0.0
    for v in serie:
        topp = max(topp, v)
        maxned = max(maxned, 1 - v / topp)
    grad = 0.0
    if kassor:
        grad = sum(1 - k / v for k, v in zip(kassor, serie[1:]) if v > 0) / len(kassor)
    krav = float(Decimal(liga.parametrar["min_investeringsgrad"]))
    return Matt(anvandare_id, serie[-1], serie[-1] / start - 1, sharpe, sortino, vol, maxned, grad, n,
                grad >= krav or not kassor)


def topplista(liga: Liga) -> list[Matt]:
    """Rangordnad efter Sharpe. De som inte uppfyller investeringskravet hamnar sist."""
    alla = [matt(liga, a) for a in liga.deltagare]
    return sorted(alla, key=lambda m: (not m.uppfyller_krav, -(m.sharpe if m.sharpe is not None else -1e9),
                                       -m.avkastning))


def preliminar(liga: Liga) -> bool:
    return len(liga.varden) < int(liga.parametrar.get("min_dagar_for_rankning", 20))
