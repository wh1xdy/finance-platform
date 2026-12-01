"""Marknadsdata för aktiesidorna: kurshistorik och nyckeltal.

Ren information för spelarna. Den ingår inte i händelsekedjan och påverkar
aldrig fyllning eller värdering (de använder bara de registrerade
stängningskurserna). Hämtas en gång per dag, långt från ordertiden.

Nyckeltalen räknas fram här ur bolagens rapporterade siffror (Yahoo), eftersom
färdiga nyckeltal kräver inloggningskakor:
  vinst per aktie (12 mån) = summan av de fyra senaste kvartalens EPS
  P/E  = kurs / vinst per aktie          P/S  = börsvärde / omsättning (12 mån)
  P/EK = börsvärde / eget kapital         börsvärde = kurs × antal aktier
  direktavkastning = utdelningar senaste 12 mån / kurs
Rapporter i annan valuta räknas om till SEK med senaste valutakurs.
"""

from __future__ import annotations

import json
import time
from datetime import date, datetime, timedelta, timezone

import httpx

from portfoljlabbet.kurser.yahoo import ANVANDARAGENT, URL as CHART_URL
from portfoljlabbet.tid import STOCKHOLM, iso, nu

TIDSSERIE = "https://query1.finance.yahoo.com/ws/fundamentals-timeseries/v1/finance/timeseries/{symbol}"
TYPER = ["quarterlyDilutedEPS", "annualDilutedEPS", "quarterlyTotalRevenue", "annualTotalRevenue",
         "quarterlyNetIncome", "annualNetIncome", "quarterlyStockholdersEquity", "annualStockholdersEquity",
         "quarterlyOrdinarySharesNumber", "annualOrdinarySharesNumber"]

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


def tolka_chart(chart: dict) -> tuple[list[list], list[list]]:
    res = chart["chart"]["result"][0]
    ts = res.get("timestamp") or []
    stang = (res.get("indicators", {}).get("quote") or [{}])[0].get("close") or []
    historik = [[_dag(t), round(c, 4)] for t, c in zip(ts, stang) if c is not None]
    utd = [[_dag(u["date"]), u["amount"]] for u in ((res.get("events") or {}).get("dividends") or {}).values()]
    return historik, sorted(utd)


def sla_ihop(gammal: list[list], ny: list[list], behall_dagar: int = 800) -> list[list]:
    """Slår ihop [datum, värde]-listor; nyare värden för samma datum vinner."""
    per = {d: v for d, v in gammal}
    per.update({d: v for d, v in ny})
    grans = (date.today() - timedelta(days=behall_dagar)).isoformat()
    return [[d, per[d]] for d in sorted(per) if d >= grans]


def berakna(historik: list[list], utdelningar: list[list], tidsserie: list, valutor: dict[str, float],
            idag: date) -> dict:
    n: dict = {}
    if not historik:
        return n
    pris = historik[-1][1]
    ar = [c for d, c in historik if date.fromisoformat(d) > idag - timedelta(days=365)]
    n["hogsta_52v"], n["lagsta_52v"] = max(ar), min(ar)
    utd12 = sum(a for d, a in utdelningar if date.fromisoformat(d) > idag - timedelta(days=365))
    n["utdelning_12m"] = utd12 or None
    n["direktavkastning"] = utd12 / pris if utd12 else None

    def sek(varde, valuta):
        if varde is None or valuta is None:
            return None
        kurs = valutor.get(valuta)
        return varde * kurs if kurs else None

    eps, v1 = _tolv_manader(tidsserie, "quarterlyDilutedEPS", "annualDilutedEPS", idag)
    oms, v2 = _tolv_manader(tidsserie, "quarterlyTotalRevenue", "annualTotalRevenue", idag)
    netto, v3 = _tolv_manader(tidsserie, "quarterlyNetIncome", "annualNetIncome", idag)
    ek, v4 = _senaste(tidsserie, "quarterlyStockholdersEquity", "annualStockholdersEquity")
    antal, _ = _senaste(tidsserie, "quarterlyOrdinarySharesNumber", "annualOrdinarySharesNumber")
    # Allt räknas i aktiens handelsvaluta (SEK i Stockholm, USD i USA): rapportvaluta → handelsvaluta.
    handel = valutor.get("_handel", 1.0)
    eps_h, oms_h, ek_h = (None if x is None else x / handel for x in (sek(eps, v1), sek(oms, v2), sek(ek, v4)))
    borsvarde = pris * antal if antal else None
    n["borsvarde"] = borsvarde * handel if borsvarde else None  # alltid i SEK
    n["vinst_per_aktie"] = eps_h
    n["pe"] = pris / eps_h if eps_h and eps_h > 0 else None
    n["ps"] = borsvarde / oms_h if borsvarde and oms_h and oms_h > 0 else None
    n["pek"] = borsvarde / ek_h if borsvarde and ek_h and ek_h > 0 else None
    n["vinstmarginal"] = netto / oms if netto is not None and oms and v2 == v3 else None
    n["rapportvaluta"] = v1 or v2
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


def hamta(db, symboler: dict[str, str], paus: float = 1.0, logg=print,
          valutor_per_ticker: dict[str, str] | None = None) -> int:
    """Inkrementell: sparad historik kompletteras med senaste månaden; rapporter hämtas om
    bara när de är äldre än en vecka (bolag rapporterar kvartalsvis)."""
    db.execute(SCHEMA)
    idag = nu().astimezone(STOCKHOLM).date()
    p2 = int(time.time())
    p1 = p2 - 86400 * 800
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
            fard = ("utdelningar" in sparad and bool(historik)
                    and historik[-1][0] >= (idag - timedelta(days=20)).isoformat())
            chart = _hamta_json(k, CHART_URL.format(symbol=symbol),
                                {"range": "1mo" if fard else "2y", "interval": "1d", "events": "div",
                                 "includeAdjustedClose": "false"})
            anrop += 1
            time.sleep(paus)
            if not chart or not chart.get("chart", {}).get("result"):
                logg(f"Ingen kurshistorik för {ticker}")
                continue
            ny_hist, ny_utd = tolka_chart(chart)
            historik, utd = sla_ihop(historik, ny_hist), sla_ihop(utd, ny_utd)
            tidsserie = sparad.get("tidsserie")
            rapporter = sparad.get("rapporter_hamtade", "")
            if tidsserie is None or rapporter < (idag - timedelta(days=RAPPORTER_GILTIGA_DAGAR)).isoformat():
                serie = _hamta_json(k, TIDSSERIE.format(symbol=symbol),
                                    {"type": ",".join(TYPER), "period1": p1, "period2": p2})
                anrop += 1
                time.sleep(paus)
                if serie is not None:
                    tidsserie = serie.get("timeseries", {}).get("result") or []
                    rapporter = idag.isoformat()
            tidsserie = tidsserie or []
            for typ in TYPER:
                for _, _, valuta in _serie(tidsserie, typ):
                    valutakurs(valuta)
            handel = (valutor_per_ticker or {}).get(ticker, "SEK")
            fx = dict(valutor, _handel=valutakurs(handel) if handel != "SEK" else 1.0)
            data = {"historik": historik, "utdelningar": utd, "tidsserie": tidsserie, "rapporter_hamtade": rapporter,
                    "valuta": handel, "nyckeltal": berakna(historik, utd, tidsserie, fx, idag)}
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


def las_nyckeltal(db) -> dict[str, dict]:
    db.execute(SCHEMA)
    return {r["ticker"]: json.loads(r["data"]).get("nyckeltal", {})
            for r in db.execute("SELECT ticker, data FROM marknadsdata")}
