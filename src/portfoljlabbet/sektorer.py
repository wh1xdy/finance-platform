"""Sektorer: varifrån avkastningen kommer, och hur hållbar portföljen är.

Sektor och bransch kommer från Yahoos öppna sökning (marknadsdata, utanför kedjan).
Bara visning: inget här påverkar fyllningar eller topplistan efter Sharpe.

Avkastning per aktie = försäljningar − köp (med courtage och växling) + utdelningar och
kontant vid split + innehavets värde vid senaste stängning. Summan över alla aktier plus
räntan på kassan är portföljens värde minus startkapital och överföringar.

Hållbarhet: hur stor andel av aktieinnehavet som i snitt (över handelsdagarna) har legat i
fossil energi, tobak eller spel enligt bransch. Ett grovt mått, inte ett ESG-betyg.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from portfoljlabbet.motor import Liga, Tillstand

D = Decimal

SEKTORER = {
    "Technology": "Teknik", "Financial Services": "Finans", "Industrials": "Industri",
    "Consumer Cyclical": "Sällanköpsvaror", "Consumer Defensive": "Dagligvaror", "Healthcare": "Hälsovård",
    "Energy": "Energi", "Basic Materials": "Råvaror", "Communication Services": "Telekom och media",
    "Real Estate": "Fastigheter", "Utilities": "Kraftförsörjning",
}
OKAND = "Okänd sektor"

# Yahoos branscher (industry) som räknas bort i hållbarhetsmåttet.
KATEGORIER = {
    "fossil": ("Fossil energi", {"Oil & Gas Integrated", "Oil & Gas E&P", "Oil & Gas Midstream",
                                 "Oil & Gas Refining & Marketing", "Oil & Gas Equipment & Services",
                                 "Oil & Gas Drilling", "Thermal Coal", "Coking Coal"}),
    "tobak": ("Tobak", {"Tobacco"}),
    "spel": ("Spel", {"Gambling", "Resorts & Casinos"}),
}


def sektor(profiler: dict[str, dict], ticker: str) -> str:
    s = (profiler.get(ticker) or {}).get("sektor") or ""
    return SEKTORER.get(s, s or OKAND)


def kategori(profiler: dict[str, dict], ticker: str) -> str | None:
    bransch = (profiler.get(ticker) or {}).get("bransch") or ""
    return next((k for k, (_, branscher) in KATEGORIER.items() if bransch in branscher), None)


def _fx(t: Tillstand, liga: Liga, ticker: str, dag: date) -> Decimal | None:
    return t.valutakurs(liga.valuta(ticker), dag)


def per_aktie(liga: Liga, t: Tillstand, anvandare_id: str) -> dict[str, Decimal]:
    """Resultat i kronor per aktie som deltagaren handlat, till och med senaste stängningen."""
    res: dict[str, Decimal] = {}
    for a in liga.affarer:
        if a["anvandare_id"] != anvandare_id or not a.get("antal"):
            continue
        kost = D(a["courtage"]) + D(a.get("vaxling", "0"))
        belopp = D(a["belopp"])
        res[a["ticker"]] = res.get(a["ticker"], D(0)) + (belopp - kost if a["sida"] == "salj" else -belopp - kost)
    for b in liga.bolagshandelser:
        if b["anvandare_id"] == anvandare_id:
            res[b["ticker"]] = res.get(b["ticker"], D(0)) + D(b.get("belopp") or b.get("kontant") or "0")
    dag = date.fromisoformat(liga.varden[-1][0]) if liga.varden else liga.start
    for ticker, q in liga.deltagare[anvandare_id].innehav.items():
        kurs, fx = t.kurs(ticker, dag), _fx(t, liga, ticker, dag)
        if kurs is not None and fx is not None:
            res[ticker] = res.get(ticker, D(0)) + q * kurs * fx
    return res


def per_sektor(liga: Liga, t: Tillstand, profiler: dict[str, dict], anvandare_id: str) -> list[tuple[str, Decimal]]:
    """[(sektor, resultat i kronor)], störst påverkan först, plus räntan på kassan."""
    summa: dict[str, Decimal] = {}
    for ticker, r in per_aktie(liga, t, anvandare_id).items():
        s = sektor(profiler, ticker)
        summa[s] = summa.get(s, D(0)) + r
    ranta = liga.ranta.get(anvandare_id, D(0))
    if ranta:
        summa["Ränta på kassan"] = ranta
    return sorted(((s, v.quantize(D("0.01"))) for s, v in summa.items()), key=lambda x: -abs(x[1]))


def hallbarhet(liga: Liga, t: Tillstand, profiler: dict[str, dict], anvandare_id: str) -> dict:
    """Andel av aktieinnehavet i fossil energi, tobak och spel: snitt över handelsdagarna och nu.
    Dagar utan aktier räknas inte. {"snitt", "nu", "per_kategori" (snitt), "dagar"}."""
    affarer = sorted((a for a in liga.affarer if a["anvandare_id"] == anvandare_id and a.get("antal")),
                     key=lambda a: a["datum"])
    splittar = [b for b in liga.bolagshandelser if b["anvandare_id"] == anvandare_id and b.get("typ") == "split"]
    innehav: dict[str, int] = {}
    i = 0
    andelar, kategorier = [], {k: [] for k in KATEGORIER}
    nu = None
    for d, v, _ in liga.varden:
        if anvandare_id not in v:
            continue
        for b in splittar:
            if b["datum"] == d:
                innehav[b["ticker"]] = int(b["efter"])
        while i < len(affarer) and affarer[i]["datum"] <= d:
            a = affarer[i]
            innehav[a["ticker"]] = innehav.get(a["ticker"], 0) + (a["antal"] if a["sida"] == "kop" else -a["antal"])
            i += 1
        dag = date.fromisoformat(d)
        totalt, flaggat = D(0), {k: D(0) for k in KATEGORIER}
        for ticker, q in innehav.items():
            kurs, fx = t.kurs(ticker, dag), _fx(t, liga, ticker, dag)
            if not q or kurs is None or fx is None:
                continue
            varde = q * kurs * fx
            totalt += varde
            if (k := kategori(profiler, ticker)) is not None:
                flaggat[k] += varde
        if totalt > 0:
            nu = float(sum(flaggat.values()) / totalt)
            andelar.append(nu)
            for k in KATEGORIER:
                kategorier[k].append(float(flaggat[k] / totalt))
        else:
            nu = None
    n = len(andelar)
    return {"snitt": sum(andelar) / n if n else None, "nu": nu, "dagar": n,
            "per_kategori": {k: (sum(x) / n if n else None) for k, x in kategorier.items()}}


def hallbarhetslista(liga: Liga, t: Tillstand, profiler: dict[str, dict]) -> list[tuple[str, dict]]:
    """Deltagarna, minst andel i fossil energi, tobak och spel först. De utan aktier sist."""
    rader = [(a, hallbarhet(liga, t, profiler, a)) for a in liga.deltagare]
    return sorted(rader, key=lambda x: (x[1]["snitt"] is None, x[1]["snitt"] or 0.0))
