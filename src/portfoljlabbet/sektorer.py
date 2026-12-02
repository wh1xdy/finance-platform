"""Sektorer: varifrån avkastningen kommer, och hur hållbar portföljen är.

Sektor och bransch kommer från Yahoos öppna sökning (marknadsdata, utanför kedjan).
Bara visning: inget här påverkar fyllningar eller topplistan efter Sharpe.

Avkastning per aktie = försäljningar − köp (med courtage och växling) + utdelningar och
kontant vid split + innehavets värde vid senaste stängning. Summan över alla aktier plus
räntan på kassan är portföljens värde minus startkapital och överföringar.

Två mätare, 0–100, ur hur stor andel av aktieinnehavet som i snitt (över handelsdagarna) har
legat i vissa branscher: hållbarhet (fossil energi, tobak, spel) och etik (vapen och försvar).
100 betyder inget alls i de branscherna. Grova mått, inte ESG-betyg.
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
    # Yahoos bransch omfattar även civil flygindustri (Boeing, GE Aerospace).
    "forsvar": ("Vapen och försvar", {"Aerospace & Defense"}),
}
MATARE = {
    "hallbarhet": ("Hållbarhet", ("fossil", "tobak", "spel")),
    "etik": ("Etik", ("forsvar",)),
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


def andelar(liga: Liga, t: Tillstand, profiler: dict[str, dict], anvandare_id: str) -> dict:
    """Andel av aktieinnehavet per kategori: snitt över handelsdagarna och nu. Dagar utan aktier
    räknas inte. {"dagar", "snitt": {kategori: andel}, "nu": {kategori: andel} eller None}."""
    affarer = sorted((a for a in liga.affarer if a["anvandare_id"] == anvandare_id and a.get("antal")),
                     key=lambda a: a["datum"])
    splittar = [b for b in liga.bolagshandelser if b["anvandare_id"] == anvandare_id and b.get("typ") in ("split", "avnotering")]
    innehav: dict[str, int] = {}
    i = 0
    summa = {k: 0.0 for k in KATEGORIER}
    n, nu = 0, None
    for d, v, _ in liga.varden:
        if anvandare_id not in v:
            continue
        for b in splittar:
            if b["datum"] == d:
                innehav[b["ticker"]] = int(b["efter"]) if b["typ"] == "split" else 0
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
            n += 1
            nu = {k: float(flaggat[k] / totalt) for k in KATEGORIER}
            for k in KATEGORIER:
                summa[k] += nu[k]
        else:
            nu = None
    return {"dagar": n, "snitt": {k: summa[k] / n for k in KATEGORIER} if n else None, "nu": nu}


def matare(a: dict, grupp: str) -> dict:
    """Mätarens poäng 0–100 (100 = inget i gruppens branscher) i snitt och nu, och andelen per kategori."""
    kategorier = MATARE[grupp][1]
    snitt = sum(a["snitt"][k] for k in kategorier) if a["snitt"] else None
    nu = sum(a["nu"][k] for k in kategorier) if a["nu"] else None
    return {"poang": None if snitt is None else round(100 * (1 - snitt)),
            "poang_nu": None if nu is None else round(100 * (1 - nu)),
            "andel": snitt, "per_kategori": {k: a["snitt"][k] for k in kategorier} if a["snitt"] else {},
            "dagar": a["dagar"]}


def matarlistor(liga: Liga, t: Tillstand, profiler: dict[str, dict]) -> dict[str, list[tuple[str, dict]]]:
    """Per mätare: deltagarna med högst poäng först. De utan aktier sist (rankas inte)."""
    alla = {a: andelar(liga, t, profiler, a) for a in liga.deltagare}
    ut = {}
    for grupp in MATARE:
        rader = [(a, matare(x, grupp)) for a, x in alla.items()]
        ut[grupp] = sorted(rader, key=lambda r: (r[1]["andel"] is None, r[1]["andel"] or 0.0))
    return ut
