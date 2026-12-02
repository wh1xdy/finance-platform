"""Vymodeller för webben: räknar ihop det sidorna visar ur motorns tillstånd.

Inget här påverkar kedjan; det är presentation (anskaffningsvärde, dagens
förändring, serier till graferna).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from portfoljlabbet import statistik
from portfoljlabbet.motor import Liga, Tillstand


@dataclass
class Kurs:
    kurs: Decimal | None
    foregaende: Decimal | None
    dag: date | None

    @property
    def forandring(self) -> float | None:
        if self.kurs is None or not self.foregaende:
            return None
        return float(self.kurs / self.foregaende - 1)


def handelsdagar_med_kurser(t: Tillstand) -> list[date]:
    return sorted(d for d in t.kurser if t.kurser[d])


def kurs(t: Tillstand, ticker: str) -> Kurs:
    dagar = [d for d in handelsdagar_med_kurser(t) if ticker in t.kurser[d]]
    if not dagar:
        return Kurs(None, None, None)
    k = Decimal(t.kurser[dagar[-1]][ticker]["stangning"])
    f = Decimal(t.kurser[dagar[-2]][ticker]["stangning"]) if len(dagar) > 1 else None
    return Kurs(k, f, dagar[-1])


def kurser_alla(t: Tillstand) -> dict[str, Kurs]:
    """Senaste och föregående stängningskurs per aktie (marknaderna har olika handelsdagar)."""
    senaste: dict[str, tuple[date, Decimal]] = {}
    fore: dict[str, Decimal] = {}
    for d in sorted(handelsdagar_med_kurser(t), reverse=True):
        for ticker, v in t.kurser[d].items():
            if ticker not in senaste:
                senaste[ticker] = (d, Decimal(v["stangning"]))
            elif ticker not in fore:
                fore[ticker] = Decimal(v["stangning"])
    return {tk: Kurs(k, fore.get(tk), d) for tk, (d, k) in senaste.items()}


def valutakurser(t: Tillstand) -> dict[str, Decimal]:
    idag = max(handelsdagar_med_kurser(t), default=date.today())
    return {v: k for v in ("USD", "NOK") if (k := t.valutakurs(v, idag)) is not None} | {"SEK": Decimal(1)}


def omsattning(t: Tillstand, ticker: str, dagar: int = 20) -> float | None:
    """Median av daglig omsättning (kurs × volym) de senaste handelsdagarna, som i spreadmodellen."""
    import statistics

    v = [float(t.kurser[d][ticker]["stangning"]) * int(t.kurser[d][ticker]["volym"])
         for d in handelsdagar_med_kurser(t) if ticker in t.kurser[d]][-dagar:]
    return statistics.median(v) if v else None


def omsattning_sek(t: Tillstand, ticker: str, fx: Decimal | None) -> float | None:
    v = omsattning(t, ticker)
    return v * float(fx) if v is not None and fx else None


def anskaffning(l: Liga, anvandare_id: str) -> dict[str, Decimal]:
    """Anskaffningsvärde per aktie (genomsnittsmetoden, inklusive courtage och slippage)."""
    kostnad: dict[str, Decimal] = {}
    antal: dict[str, int] = {}
    for a in l.affarer:
        if a["anvandare_id"] != anvandare_id or not a["antal"]:
            continue
        t, q = a["ticker"], int(a["antal"])
        if a["sida"] == "kop":
            kostnad[t] = (kostnad.get(t, Decimal(0)) + Decimal(a["belopp"]) + Decimal(a["courtage"])
                          + Decimal(a.get("vaxling", "0")))
            antal[t] = antal.get(t, 0) + q
        elif antal.get(t):
            andel = Decimal(q) / Decimal(antal[t])
            kostnad[t] -= kostnad[t] * andel
            antal[t] -= q
    return kostnad


def innehav(l: Liga, anvandare_id: str, t: Tillstand, kurser: dict[str, Kurs]) -> list[dict]:
    dl = l.deltagare[anvandare_id]
    kost = anskaffning(l, anvandare_id)
    rader = []
    fx = valutakurser(t)
    for ticker, q in sorted(dl.innehav.items()):
        k = kurser.get(ticker) or kurs(t, ticker)
        valuta = l.valuta(ticker)
        varde = q * k.kurs * fx.get(valuta, Decimal(0)) if k.kurs is not None else Decimal(0)
        ansk = kost.get(ticker)
        rader.append({
            "ticker": ticker, "namn": l.universum[ticker]["namn"], "antal": q, "kurs": k.kurs, "varde": varde,
            "valuta": valuta, "marknad": l.marknad(ticker),
            "dag": k.forandring, "gav": (ansk / q) if ansk and q else None,
            "avkastning": float(varde / ansk - 1) if ansk else None,
            "avkastning_kr": (varde - ansk) if ansk else None,
        })
    total = sum((r["varde"] for r in rader), Decimal(0)) + dl.kassa
    for r in rader:
        r["andel"] = float(r["varde"] / total) if total else 0.0
    return sorted(rader, key=lambda r: -r["varde"])


def varde_serie(l: Liga, anvandare_id: str) -> list[tuple[str, float]]:
    """Portföljvärdet per handelsdag, med startkapitalet dagen före start."""
    serie = [("start", float(l.startkapital))]
    serie += [(d, float(v[anvandare_id])) for d, v, _ in l.varden if anvandare_id in v]
    return serie


def dagsforandring(l: Liga, anvandare_id: str) -> tuple[float | None, Decimal | None]:
    """Senaste handelsdagens förändring, utan dagens överföringar."""
    s = [(d, v[anvandare_id]) for d, v, _ in l.varden if anvandare_id in v]
    if not s:
        return None, None
    fore = s[-2][1] if len(s) > 1 else l.startkapital
    andring = s[-1][1] - l.floden.get(s[-1][0], {}).get(anvandare_id, Decimal(0)) - fore
    return (float(andring / fore) if fore > 0 else None), andring


def overfort(l: Liga, anvandare_id: str) -> Decimal:
    """Summan av genomförda överföringar in minus ut."""
    return sum((f.get(anvandare_id, Decimal(0)) for f in l.floden.values()), Decimal(0))


def index_serier(l: Liga, namn: dict[str, str], egen: str | None) -> list[dict]:
    """Alla deltagares tidsviktade avkastning som index (start = 100), för topplistans graf.
    Alla serier har samma datum: den som gick med senare står på 100 fram till dess."""
    serier = []
    for i, a in enumerate(sorted(l.deltagare, key=lambda a: (a != egen, namn.get(a, a)))):
        r = {d: x for d, x, _, _ in statistik.dagar(l, a)}
        pts, idx = [("Start", 100.0)], 100.0
        for d, _, _ in l.varden:
            if r.get(d) is not None:
                idx *= 1 + r[d]
            pts.append((d, idx))
        serier.append({"namn": namn.get(a, "?"), "punkter": pts, "klass": f"s{i % 6}", "egen": a == egen})
    return serier
