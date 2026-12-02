"""Marknadsdata för aktiesidorna: kurshistorik och nyckeltal.

Ren information för spelarna. Den ingår inte i händelsekedjan och påverkar
aldrig fyllning eller värdering (de använder bara de registrerade
stängningskurserna). Hämtas en gång per dag, långt från ordertiden.

Nyckeltalen räknas fram här ur bolagens rapporterade siffror (Yahoo), eftersom
färdiga nyckeltal kräver inloggningskakor. "12 mån" är summan av de fyra senaste
kvartalen (annars senaste helår); balansposter är senaste kvartal, och "snitt" är
medel av senaste kvartal och samma kvartal ett år tidigare.
  Värdering:  P/E = kurs / vinst per aktie (12 mån)      P/S = börsvärde / omsättning
              P/EK (P/B) = börsvärde / eget kapital       EV = börsvärde + nettoskuld
              EV/EBIT = EV / EBIT (12 mån)                 P/EG = P/E / vinsttillväxt i procent (helår)
              direktavkastning = utdelningar 12 mån / kurs
  Lönsamhet:  brutto-, rörelse- (EBIT) och vinstmarginal = resultat / omsättning (12 mån)
              ROE = nettoresultat / eget kapital (snitt)
              ROCE = EBIT / sysselsatt kapital (totala tillgångar − kortfristiga skulder, snitt)
              ROIC = EBIT × (1 − skattesats) / investerat kapital (snitt)
  Tillväxt:   omsättning senaste kvartalet mot samma kvartal i fjol, och senaste helår mot året före;
              vinst per aktie senaste helår mot året före
  Styrka:     nettoskuld / EBITDA (12 mån); soliditet = eget kapital / totala tillgångar
Banker saknar EBIT och EBITDA i rapporterna; där blir de måtten tomma, vilket är rätt.
Rapporter i annan valuta räknas om med senaste valutakurs.
"""

from __future__ import annotations

import json
import time
from datetime import date, datetime, timedelta, timezone

import httpx

from portfoljlabbet.kurser.yahoo import ANVANDARAGENT, URL as CHART_URL
from portfoljlabbet.tid import STOCKHOLM, iso, nu

TIDSSERIE = "https://query1.finance.yahoo.com/ws/fundamentals-timeseries/v1/finance/timeseries/{symbol}"
FLODEN = ["DilutedEPS", "TotalRevenue", "NetIncome", "EBIT", "EBITDA", "GrossProfit", "OperatingIncome",
          "PretaxIncome", "TaxProvision"]
BALANS = ["StockholdersEquity", "OrdinarySharesNumber", "TotalAssets", "CurrentLiabilities", "NetDebt",
          "TotalDebt", "CashAndCashEquivalents", "InvestedCapital", "TaxRateForCalcs"]
TYPER = [f"{p}{n}" for n in FLODEN + BALANS for p in ("quarterly", "annual")]

SCHEMA = """CREATE TABLE IF NOT EXISTS marknadsdata (
    ticker TEXT PRIMARY KEY, hamtad TEXT NOT NULL, data TEXT NOT NULL)"""


def _dag(ts: int) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).astimezone(STOCKHOLM).date().isoformat()


def _serie(res: list, typ: str) -> list[tuple[str, float, str]]:
    for r in res:
        if r["meta"]["type"][0] == typ:
            return [(x["asOfDate"], float(x["reportedValue"]["raw"]), x.get("currencyCode") or "SEK")
                    for x in (r.get(typ) or []) if x and x.get("reportedValue")]
    return []


def _tolv_manader(res: list, kvartal: str, ar: str, idag: date) -> tuple[float | None, str | None]:
    k = [x for x in _serie(res, kvartal) if date.fromisoformat(x[0]) > idag - timedelta(days=470)]
    if len(k) >= 4:
        sista = k[-4:]
        return sum(x[1] for x in sista), sista[-1][2]
    a = _serie(res, ar)
    return (a[-1][1], a[-1][2]) if a else (None, None)


def _senaste(res: list, kvartal: str, ar: str) -> tuple[float | None, str | None]:
    for typ in (kvartal, ar):
        s = _serie(res, typ)
        if s:
            return s[-1][1], s[-1][2]
    return None, None


def tolka_chart(chart: dict) -> tuple[list[list], list[list], list[list]]:
    """Kurser (Yahoo räknar om dem bakåt vid split), utdelningar och splittar [datum, kvot]."""
    res = chart["chart"]["result"][0]
    ts = res.get("timestamp") or []
    stang = (res.get("indicators", {}).get("quote") or [{}])[0].get("close") or []
    historik = [[_dag(t), round(c, 4)] for t, c in zip(ts, stang) if c is not None]
    ev = res.get("events") or {}
    utd = [[_dag(u["date"]), u["amount"]] for u in (ev.get("dividends") or {}).values()]
    splittar = [[_dag(x["date"]), x["numerator"] / x["denominator"]] for x in (ev.get("splits") or {}).values()
                if x.get("denominator")]
    return historik, sorted(utd), sorted(splittar)


def justera_for_splittar(tidsserie: list, splittar: list[list]) -> list:
    """Rapporterade per-aktie-tal och aktieantal före en split räknas om, om Yahoo inte redan gjort det.
    Avgörs per split ur aktieantalet: hoppar det med kvoten över splitten är de gamla siffrorna
    orörda; finns ingen rapport efter splitten än antas de vara orörda."""
    if not splittar:
        return tidsserie

    def antal(typ: str) -> list[tuple[str, float]]:
        return [(d, v) for d, v, _ in _serie(tidsserie, typ)]

    faktorer = []
    for datum_, kvot in splittar:
        alla = sorted(antal("quarterlyOrdinarySharesNumber") + antal("annualOrdinarySharesNumber"))
        fore = [v for d, v in alla if d < datum_]
        efter = [v for d, v in alla if d >= datum_]
        if fore and efter and abs(efter[0] / fore[-1] - 1) < 0.3:
            continue  # redan omräknade
        faktorer.append((datum_, kvot))
    if not faktorer:
        return tidsserie
    ut = []
    for r in tidsserie:
        typ = r["meta"]["type"][0]
        per_aktie, antal_ = typ.endswith("DilutedEPS"), typ.endswith("OrdinarySharesNumber")
        if not (per_aktie or antal_):
            ut.append(r)
            continue
        nya = []
        for x in r.get(typ) or []:
            if not x or not x.get("reportedValue"):
                continue
            f = 1.0
            for datum_, kvot in faktorer:
                if x["asOfDate"] < datum_:
                    f *= kvot
            v = x["reportedValue"]["raw"]
            nya.append(dict(x, reportedValue={"raw": v / f if per_aktie else v * f}))
        ut.append({"meta": r["meta"], typ: nya})
    return ut


def sla_ihop(gammal: list[list], ny: list[list], behall_dagar: int = 800) -> list[list]:
    """Slår ihop [datum, värde]-listor; nyare värden för samma datum vinner."""
    per = {d: v for d, v in gammal}
    per.update({d: v for d, v in ny})
    grans = (date.today() - timedelta(days=behall_dagar)).isoformat()
    return [[d, per[d]] for d in sorted(per) if d >= grans]


class Rapport:
    """Bolagets rapporterade siffror ur Yahoos tidsserier, i rapportvalutan."""

    def __init__(self, tidsserie: list, idag: date):
        self.res, self.idag = tidsserie, idag

    def kvartal(self, namn: str) -> list[tuple[str, float, str]]:
        return [x for x in _serie(self.res, f"quarterly{namn}")
                if date.fromisoformat(x[0]) > self.idag - timedelta(days=470)]

    def ar(self, namn: str) -> list[tuple[str, float, str]]:
        return _serie(self.res, f"annual{namn}")

    def tolv(self, namn: str) -> float | None:
        return _tolv_manader(self.res, f"quarterly{namn}", f"annual{namn}", self.idag)[0]

    def senaste(self, namn: str) -> float | None:
        return _senaste(self.res, f"quarterly{namn}", f"annual{namn}")[0]

    def valuta(self, namn: str) -> str | None:
        return _senaste(self.res, f"quarterly{namn}", f"annual{namn}")[1]

    def _ar_sedan(self, namn: str) -> tuple[float, float] | None:
        k = _serie(self.res, f"quarterly{namn}")
        if len(k) >= 2:
            sist, d1 = k[-1], date.fromisoformat(k[-1][0])
            for x in reversed(k[:-1]):
                if 330 <= (d1 - date.fromisoformat(x[0])).days <= 400:
                    return sist[1], x[1]
        return None

    def snitt(self, namn: str) -> float | None:
        par = self._ar_sedan(namn)
        return (par[0] + par[1]) / 2 if par else self.senaste(namn)

    def kvartalstillvaxt(self, namn: str) -> float | None:
        par = self._ar_sedan(namn)
        return par[0] / par[1] - 1 if par and par[1] > 0 else None

    def arstillvaxt(self, namn: str) -> float | None:
        a = self.ar(namn)
        return a[-1][1] / a[-2][1] - 1 if len(a) >= 2 and a[-2][1] > 0 else None


def _kvot(t: float | None, n: float | None, positiv_namnare: bool = True) -> float | None:
    if t is None or n is None or n == 0 or (positiv_namnare and n < 0):
        return None
    return t / n


def berakna(historik: list[list], utdelningar: list[list], tidsserie: list, valutor: dict[str, float],
            idag: date, splittar: list[list] | None = None) -> dict:
    n: dict = {}
    if not historik:
        return n
    pris = historik[-1][1]
    ar = [c for d, c in historik if date.fromisoformat(d) > idag - timedelta(days=365)]
    n["hogsta_52v"], n["lagsta_52v"] = max(ar), min(ar)
    utd12 = sum(a for d, a in utdelningar if date.fromisoformat(d) > idag - timedelta(days=365))
    n["utdelning_12m"] = utd12 or None
    n["direktavkastning"] = utd12 / pris if utd12 else None

    r = Rapport(justera_for_splittar(tidsserie, splittar or []), idag)
    # Belopp ur rapporten räknas om till aktiens handelsvaluta (SEK i Stockholm, USD i USA).
    handel = valutor.get("_handel", 1.0)

    def h(varde: float | None, valuta: str | None) -> float | None:
        if varde is None or valuta is None or not valutor.get(valuta):
            return None
        return varde * valutor[valuta] / handel

    eps = h(r.tolv("DilutedEPS"), r.valuta("DilutedEPS"))
    oms, ebit, ebitda = r.tolv("TotalRevenue"), r.tolv("EBIT"), r.tolv("EBITDA")
    netto, brutto = r.tolv("NetIncome"), r.tolv("GrossProfit")
    if ebit is None:
        ebit = r.tolv("OperatingIncome")
    rv = r.valuta("TotalRevenue")
    antal = r.senaste("OrdinarySharesNumber")
    ek, tillg = r.senaste("StockholdersEquity"), r.senaste("TotalAssets")
    nettoskuld = r.senaste("NetDebt")
    if nettoskuld is None and r.senaste("TotalDebt") is not None:
        nettoskuld = r.senaste("TotalDebt") - (r.senaste("CashAndCashEquivalents") or 0)

    borsvarde = pris * antal if antal else None  # handelsvaluta
    n["borsvarde"] = borsvarde * handel if borsvarde else None  # visas alltid i SEK
    n["vinst_per_aktie"] = eps
    n["pe"] = _kvot(pris, eps)
    n["ps"] = _kvot(borsvarde, h(oms, rv))
    n["pek"] = _kvot(borsvarde, h(ek, r.valuta("StockholdersEquity")))
    ev = borsvarde + h(nettoskuld, rv) if borsvarde is not None and h(nettoskuld, rv) is not None else None
    if ebit is None:
        ev = None  # banker: nettoskulden betyder något annat och EBIT saknas
    n["ev"] = ev * handel if ev is not None else None
    n["ev_ebit"] = _kvot(ev, h(ebit, rv))

    for nyckel, t in (("bruttomarginal", brutto), ("rorelsemarginal", ebit), ("vinstmarginal", netto)):
        m = _kvot(t, oms)
        n[nyckel] = m if m is not None and -5 < m <= 1 else None  # över 100 % är fel i källdatan
    n["roe"] = _kvot(netto, r.snitt("StockholdersEquity"))
    sysselsatt = None
    if r.snitt("TotalAssets") is not None and r.snitt("CurrentLiabilities") is not None:
        sysselsatt = r.snitt("TotalAssets") - r.snitt("CurrentLiabilities")
    n["roce"] = _kvot(ebit, sysselsatt)
    skatt, fore_skatt = r.tolv("TaxProvision"), r.tolv("PretaxIncome")
    skattesats = skatt / fore_skatt if skatt is not None and fore_skatt and fore_skatt > 0 else None
    if skattesats is None or not 0 <= skattesats <= 0.5:
        skattesats = r.senaste("TaxRateForCalcs")
    if skattesats is None or not 0 <= skattesats <= 0.5:
        skattesats = 0.21
    # Investerat kapital = eget kapital + nettoskuld. Yahoos eget fält är trasigt i kvartalen för många
    # IFRS-bolag (t.ex. ASML: 2 mdr EUR i kvartalen men 24 mdr i bokslutet).
    nettoskuld_snitt = r.snitt("NetDebt")
    if nettoskuld_snitt is None and r.snitt("TotalDebt") is not None:
        nettoskuld_snitt = r.snitt("TotalDebt") - (r.snitt("CashAndCashEquivalents") or 0)
    ek_snitt = r.snitt("StockholdersEquity")
    investerat = ek_snitt + nettoskuld_snitt if ek_snitt is not None and nettoskuld_snitt is not None else None
    n["roic"] = _kvot(ebit * (1 - skattesats), investerat) if ebit is not None and investerat else None

    n["oms_tillvaxt_kvartal"] = r.kvartalstillvaxt("TotalRevenue")
    n["oms_tillvaxt_ar"] = r.arstillvaxt("TotalRevenue")
    n["vinst_tillvaxt_ar"] = r.arstillvaxt("DilutedEPS")
    g = n["vinst_tillvaxt_ar"]
    n["peg"] = n["pe"] / (g * 100) if n["pe"] and g and g > 0 else None

    # Engångspost: ett kvartal står för nästan hela 12-månadersresultatet och är mycket större än de andra.
    k = [abs(v) for _, v, _ in r.kvartal("NetIncome")[-4:]]
    if len(k) == 4:
        storst, ovriga = max(k), sorted(k)[:3]
        n["engangspost"] = storst > 4 * max(sum(ovriga) / 3, 1e-9) and storst > 0.7 * abs(r.tolv("NetIncome") or 0)
    else:
        n["engangspost"] = False

    n["nettoskuld_ebitda"] = _kvot(nettoskuld, ebitda)
    n["soliditet"] = _kvot(ek, tillg)
    n["rapportvaluta"] = rv or r.valuta("DilutedEPS")
    return n


def _hamta_json(klient: httpx.Client, url: str, params: dict) -> dict | None:
    for forsok in range(3):
        try:
            r = klient.get(url, params=params)
            if r.status_code == 200:
                return r.json()
            if r.status_code == 429:
                time.sleep(30 * (forsok + 1))
                continue
            return None
        except (httpx.HTTPError, ValueError):
            time.sleep(3)
    return None


RAPPORTER_GILTIGA_DAGAR = 7
PROFIL_GILTIG_DAGAR = 90
SOK_URL = "https://query2.finance.yahoo.com/v1/finance/search"


def hamta_profil(k: httpx.Client, symbol: str) -> dict | None:
    """Sektor och bransch ur Yahoos öppna sökning (samma klassning för alla marknader)."""
    svar = _hamta_json(k, SOK_URL, {"q": symbol, "quotesCount": 3, "newsCount": 0})
    if svar is None:
        return None
    for q in svar.get("quotes") or []:
        if q.get("symbol", "").upper() == symbol.upper():
            return {"sektor": q.get("sector") or "", "bransch": q.get("industry") or ""}
    return {"sektor": "", "bransch": ""}


def hamta(db, symboler: dict[str, str], paus: float = 1.0, logg=print,
          valutor_per_ticker: dict[str, str] | None = None) -> int:
    """Inkrementell: sparad historik kompletteras med senaste månaden; rapporter hämtas om
    bara när de är äldre än en vecka (bolag rapporterar kvartalsvis)."""
    db.execute(SCHEMA)
    idag = nu().astimezone(STOCKHOLM).date()
    p2 = int(time.time())
    p1 = p2 - 86400 * 365 * 5
    valutor: dict[str, float] = {"SEK": 1.0}
    klar = anrop = 0
    with httpx.Client(headers={"User-Agent": ANVANDARAGENT}, timeout=20) as k:

        def valutakurs(v: str) -> float:
            nonlocal anrop
            if v not in valutor:
                fx = _hamta_json(k, CHART_URL.format(symbol=f"{v}SEK=X"), {"range": "5d", "interval": "1d"})
                anrop += 1
                try:
                    valutor[v] = fx["chart"]["result"][0]["meta"]["regularMarketPrice"]
                except (TypeError, KeyError, IndexError):
                    valutor[v] = 0.0
                time.sleep(paus)
            return valutor[v]

        for ticker, symbol in symboler.items():
            r = db.execute("SELECT data FROM marknadsdata WHERE ticker = ?", (ticker,)).fetchone()
            sparad = json.loads(r[0]) if r else {}
            historik, utd = sparad.get("historik") or [], sparad.get("utdelningar") or []
            fard = ("splittar" in sparad and bool(historik)
                    and historik[-1][0] >= (idag - timedelta(days=20)).isoformat())
            params = {"interval": "1d", "events": "div,splits", "includeAdjustedClose": "false"}
            chart = _hamta_json(k, CHART_URL.format(symbol=symbol), dict(params, range="1mo" if fard else "2y"))
            anrop += 1
            time.sleep(paus)
            if not chart or not chart.get("chart", {}).get("result"):
                logg(f"Ingen kurshistorik för {ticker}")
                continue
            ny_hist, ny_utd, ny_split = tolka_chart(chart)
            sparade_splittar = sparad.get("splittar") or []
            if fard and any(x not in sparade_splittar for x in ny_split):
                # Ny split: Yahoo har räknat om hela historiken, så den sparade (gamla) måste bytas ut helt.
                hel = _hamta_json(k, CHART_URL.format(symbol=symbol), dict(params, range="2y"))
                anrop += 1
                time.sleep(paus)
                if hel and hel.get("chart", {}).get("result"):
                    ny_hist, ny_utd, ny_split = tolka_chart(hel)
                    historik, utd = [], []
                    logg(f"{ticker}: split, historiken hämtad om")
            historik, utd = sla_ihop(historik, ny_hist), sla_ihop(utd, ny_utd)
            splittar = sla_ihop(sparade_splittar, ny_split, behall_dagar=3650)
            tidsserie = sparad.get("tidsserie")
            rapporter = sparad.get("rapporter_hamtade", "")
            gamla_typer = sorted(sparad.get("typer") or []) != sorted(TYPER)
            if tidsserie is None or gamla_typer or \
                    rapporter < (idag - timedelta(days=RAPPORTER_GILTIGA_DAGAR)).isoformat():
                serie = _hamta_json(k, TIDSSERIE.format(symbol=symbol),
                                    {"type": ",".join(TYPER), "period1": p1, "period2": p2})
                anrop += 1
                time.sleep(paus)
                if serie is not None:
                    tidsserie = serie.get("timeseries", {}).get("result") or []
                    rapporter = idag.isoformat()
                    sparad["typer"] = TYPER
            tidsserie = tidsserie or []
            for typ in TYPER:
                for _, _, valuta in _serie(tidsserie, typ):
                    valutakurs(valuta)
            handel = (valutor_per_ticker or {}).get(ticker, "SEK")
            fx = dict(valutor, _handel=valutakurs(handel) if handel != "SEK" else 1.0)
            profil = sparad.get("profil")
            if not profil or profil.get("hamtad", "") < (idag - timedelta(days=PROFIL_GILTIG_DAGAR)).isoformat():
                ny = hamta_profil(k, symbol)
                anrop += 1
                time.sleep(paus)
                if ny is not None:
                    profil = dict(ny, hamtad=idag.isoformat())
            data = {"historik": historik, "utdelningar": utd, "tidsserie": tidsserie, "rapporter_hamtade": rapporter,
                    "typer": sparad.get("typer"), "valuta": handel, "splittar": splittar, "profil": profil,
                    "nyckeltal": berakna(historik, utd, tidsserie, fx, idag, splittar)}
            db.execute("INSERT OR REPLACE INTO marknadsdata VALUES (?, ?, ?)", (ticker, iso(nu()), json.dumps(data)))
            klar += 1
    logg(f"Marknadsdata uppdaterad för {klar} av {len(symboler)} aktier med {anrop} anrop.")
    return klar


def las(db, ticker: str) -> dict | None:
    db.execute(SCHEMA)
    r = db.execute("SELECT data, hamtad FROM marknadsdata WHERE ticker = ?", (ticker,)).fetchone()
    if r is None:
        return None
    d = json.loads(r["data"])
    d["hamtad"] = r["hamtad"]
    return d


def las_profiler(db) -> dict[str, dict]:
    """Sektor och bransch per aktie (tomt om de inte hämtats än)."""
    db.execute(SCHEMA)
    ut = {}
    for r in db.execute("SELECT ticker, json_extract(data, '$.profil') AS p FROM marknadsdata"):
        if r["p"]:
            ut[r["ticker"]] = json.loads(r["p"])
    return ut


def las_nyckeltal(db) -> dict[str, dict]:
    db.execute(SCHEMA)
    return {r["ticker"]: json.loads(r["data"]).get("nyckeltal", {})
            for r in db.execute("SELECT ticker, data FROM marknadsdata")}
