"""Live-ställning: indikativa portföljvärden under dagen ur fördröjda kurser.

Ren information. Topplistan, fyllningar och värderingar i kedjan använder bara
registrerade stängningskurser; inget här påverkar dem. Visar bara totalvärden,
inte vad någon äger.

Kurserna hämtas från Yahoos spark-API, upp till 20 symboler per anrop, och bara
när någon har sidan öppen. Varje symbol cachas i två minuter, så några vänner med
sidan öppen ger högst ett par anrop per minut.
"""

from __future__ import annotations

import threading
import time
from datetime import datetime, timezone
from decimal import Decimal

import httpx

from portfoljlabbet import statistik
from portfoljlabbet.kalender import TIDSZON, handelsdag, stangningstid
from portfoljlabbet.kurser.yahoo import ANVANDARAGENT
from portfoljlabbet.motor import Liga, Tillstand
from portfoljlabbet.tid import STOCKHOLM, nu

SPARK = "https://query1.finance.yahoo.com/v7/finance/spark"
VALUTASYMBOL = {"USD": "USDSEK=X", "NOK": "NOKSEK=X"}
OPPNING = {"STO": (9, 0), "US": (9, 30), "OSL": (9, 0)}


class Livekurser:
    def __init__(self, ttl: float = 120, paus: float = 0.3):
        self.ttl, self.paus = ttl, paus
        self.cache: dict[str, tuple[float, int, float]] = {}  # symbol -> (kurs, kurstid, hämtad)
        self.fel: str | None = None
        self._las = threading.Lock()

    def _hamta_batch(self, symboler: list[str]) -> dict[str, tuple[float, int]]:
        r = httpx.get(SPARK, params={"symbols": ",".join(symboler), "range": "1d", "interval": "1d"},
                      headers={"User-Agent": ANVANDARAGENT}, timeout=15)
        r.raise_for_status()
        ut = {}
        for rad in (r.json().get("spark") or {}).get("result") or []:
            try:
                meta = rad["response"][0]["meta"]
                ut[rad["symbol"]] = (float(meta["regularMarketPrice"]), int(meta.get("regularMarketTime") or 0))
            except (KeyError, IndexError, TypeError, ValueError):
                continue
        return ut

    def hamta(self, symboler: set[str]) -> dict[str, tuple[float, int]]:
        with self._las:
            nu_ = time.time()
            gamla = sorted(s for s in symboler if s not in self.cache or nu_ - self.cache[s][2] > self.ttl)
            for i in range(0, len(gamla), 20):
                try:
                    for s, (kurs, tid) in self._hamta_batch(gamla[i:i + 20]).items():
                        self.cache[s] = (kurs, tid, nu_)
                    self.fel = None
                except (httpx.HTTPError, ValueError) as e:
                    self.fel = str(e)[:120]
                    break
                if i + 20 < len(gamla):
                    time.sleep(self.paus)
            return {s: self.cache[s][:2] for s in symboler if s in self.cache}


def oppna_marknader(nar: datetime, marknader: list[str]) -> list[str]:
    ut = []
    for m in marknader:
        d = nar.astimezone(TIDSZON[m]).date()
        if not handelsdag(d, m):
            continue
        slut = stangningstid(d, m)
        h, mi = OPPNING[m]
        if slut.replace(hour=h, minute=mi) <= nar < slut:
            ut.append(m)
    return ut


def stallning(l: Liga, t: Tillstand, namn: dict[str, str], egen: str | None,
              kurser: dict[str, tuple[float, int]] | None = None) -> dict:
    """Indikativt värde per deltagare. Utan livekurser används senaste stängningskurs."""
    kurser = kurser or {}
    idag = nu().astimezone(STOCKHOLM).date()
    sista_dag = max(t.kurser, default=idag)
    fx = {}
    for v, sym in VALUTASYMBOL.items():
        reg = t.valutakurs(v, sista_dag)
        fx[v] = Decimal(str(kurser[sym][0])) if sym in kurser else reg
    kurstid = 0
    rader = []
    for a, dl in l.deltagare.items():
        varde = dl.kassa
        for ticker, q in dl.innehav.items():
            info = l.universum[ticker]
            sym = info.get("yahoo")
            if sym in kurser:
                kurs = Decimal(str(kurser[sym][0]))
                kurstid = max(kurstid, kurser[sym][1])
            else:
                kurs = t.kurs(ticker, sista_dag)
            valuta = info.get("valuta", "SEK")
            f = Decimal(1) if valuta == "SEK" else fx.get(valuta)
            if kurs is not None and f is not None:
                varde += q * kurs * f
        # Tidsviktat: dagens överföringar (genomförda vid en stängning i dag) räknas bort.
        tidigare = [v[a] for d, v, _ in l.varden if a in v and d < idag.isoformat()]
        ref = tidigare[-1] if tidigare else l.startkapital
        flode = l.floden.get(idag.isoformat(), {}).get(a, Decimal(0))
        i_dag = float((varde - flode) / ref - 1) if ref > 0 else 0.0
        rader.append({"namn": namn.get(a, "?"), "egen": a == egen, "varde": float(varde), "idag": i_dag,
                      "sedan_start": statistik.index(l, a, idag.isoformat()) * (1 + i_dag) - 1})
    rader.sort(key=lambda r: -r["sedan_start"])
    return {"rader": rader, "kurstid": datetime.fromtimestamp(kurstid, timezone.utc).isoformat() if kurstid else None,
            "oppet": oppna_marknader(nu(), l.marknader)}


def symboler_for(l: Liga) -> set[str]:
    s = {l.universum[tk].get("yahoo") for dl in l.deltagare.values() for tk in dl.innehav}
    if any(a.get("valuta", "SEK") != "SEK" for a in l.universum.values()):
        s |= set(VALUTASYMBOL.values())
    return {x for x in s if x}
