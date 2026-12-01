"""Exempelstrategi: 12-dagars momentum med volatilitetsviktning, lika för alla.

Bara ett exempel på hur API:et används – inte en rekommendation. Kör en gång
per handelsdag före ordertiden (17:15):

    LABBET_URL=https://liga.wh1xdy.com LABBET_NYCKEL=lab_... python exempel_momentum.py
"""

from __future__ import annotations

import os
import statistics

from labbet_klient import Klient

ANTAL = 30
FONSTER = 12

k = Klient(os.environ["LABBET_URL"], os.environ["LABBET_NYCKEL"])
liga = k.ligor()[0]["liga_id"]
kurser = k.kurser()
dagar = sorted(kurser)[-(FONSTER + 1):]
poang, risk = {}, {}
for ticker in {t for d in dagar for t in kurser[d]}:
    serie = [float(kurser[d][ticker]["stangning"]) for d in dagar if ticker in kurser[d]]
    if len(serie) <= FONSTER:
        continue
    avk = [b / a - 1 for a, b in zip(serie, serie[1:])]
    sd = statistics.stdev(avk)
    if sd > 0:
        poang[ticker] = sum(avk) / sd
        risk[ticker] = sd
basta = sorted(poang, key=poang.get, reverse=True)[:ANTAL]
inv = {t: 1 / risk[t] for t in basta}
summa = sum(inv.values())
vikter = {t: 0.95 * v / summa for t, v in inv.items()}
ordrar = k.ombalansera(liga, vikter)
print(f"{len(ordrar)} order lagda för {len(vikter)} aktier.")
