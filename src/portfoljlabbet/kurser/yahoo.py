"""Yahoo Finance (inofficiellt chart-API). Gratis men utan garantier: formatet kan
ändras och åtkomsten kan strypas. Byt till en betald källa genom att skriva en
ny klass med samma `hamta` och sätta LABBET_KURSKALLA.

Stängningskursen tas ojusterad (det pris stängningsauktionen gav den dagen).
Utdelningar och splittar läses ur `events` och registreras på ex-dagen.
"""

from __future__ import annotations

import json
import time
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import httpx

from portfoljlabbet.kurser import Dag, MinutSvar, Svar
from portfoljlabbet.tid import STOCKHOLM

URL = "https://query1.finance.yahoo.com/v8/finance/chart/{symbol}"
ANVANDARAGENT = "Mozilla/5.0 (compatible; portfoljlabbet/0.1)"


def _pris(x: float) -> str:
    return format(Decimal(str(round(x, 4))).normalize(), "f")


def _dag(ts: int) -> date:
    return datetime.fromtimestamp(ts, timezone.utc).astimezone(STOCKHOLM).date()


def _utc(ts: int) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).isoformat(timespec="seconds")


def tolka(ticker: str, text: str, fran: date, till: date, dagar: dict[date, Dag],
          slut: dict[date, list[str]], senast: dict[date, list[str]],
          utan_kurs: dict[date, int] | None = None) -> None:
    res = json.loads(text)["chart"]["result"][0]
    meta = res.get("meta", {})
    ts = res.get("timestamp") or []
    q = (res.get("indicators", {}).get("quote") or [{}])[0]
    stang, vol = q.get("close") or [], q.get("volume") or []
    # Yahoo lämnar ibland senaste dagsstapeln utan stängningskurs (close = null) långt efter
    # stängningen, för Stockholm och Oslo till och med nästa morgon. Stängningskursen står då i
    # meta.regularMarketPrice med tidpunkten för sista avslutet (stängningsauktionen) i
    # regularMarketTime. Den används bara för stapeln samma dag; råsvaret arkiveras som vanligt.
    meta_dag = _dag(meta["regularMarketTime"]) if meta.get("regularMarketTime") else None
    for i, t in enumerate(ts):
        d = _dag(t)
        if not (fran <= d <= till):
            continue
        pris = stang[i] if i < len(stang) else None
        if pris is None and d == meta_dag and meta.get("regularMarketPrice") is not None:
            pris = meta["regularMarketPrice"]
        if pris is None:
            if utan_kurs is not None:
                utan_kurs[d] = utan_kurs.get(d, 0) + 1
            continue
        dagar.setdefault(d, Dag(d)).kurser[ticker] = {"stangning": _pris(pris),
                                                      "volym": int(vol[i] or 0) if i < len(vol) else 0}
    regular = (meta.get("currentTradingPeriod") or {}).get("regular") or {}
    if regular.get("start") and regular.get("end"):
        slut.setdefault(_dag(regular["start"]), []).append(_utc(regular["end"]))
    if meta.get("regularMarketTime"):
        senast.setdefault(_dag(meta["regularMarketTime"]), []).append(_utc(meta["regularMarketTime"]))
    ev = res.get("events") or {}
    for u in (ev.get("dividends") or {}).values():
        d = _dag(u["date"])
        if fran <= d <= till:
            dagar.setdefault(d, Dag(d)).utdelningar[ticker] = _pris(u["amount"])
    for s in (ev.get("splits") or {}).values():
        d = _dag(s["date"])
        if fran <= d <= till:
            dagar.setdefault(d, Dag(d)).splittar[ticker] = [int(s["numerator"]), int(s["denominator"])]


class Yahoo:
    namn = "yahoo"

    def __init__(self, paus: float = 0.25):
        self.paus = paus

    def hamta(self, symboler: dict[str, str], fran: date, till: date) -> Svar:
        p1 = int(datetime.combine(fran - timedelta(days=1), datetime.min.time(), timezone.utc).timestamp())
        p2 = int(datetime.combine(till + timedelta(days=2), datetime.min.time(), timezone.utc).timestamp())
        ra: dict[str, str] = {}
        fel: dict[str, str] = {}
        dagar: dict[date, Dag] = {}
        slut: dict[date, list[str]] = {}
        senast: dict[date, list[str]] = {}
        utan_kurs: dict[date, int] = {}
        with httpx.Client(headers={"User-Agent": ANVANDARAGENT}, timeout=20) as klient:
            for ticker, symbol in symboler.items():
                text = None
                for forsok in range(3):
                    try:
                        r = klient.get(URL.format(symbol=symbol), params={
                            "period1": p1, "period2": p2, "interval": "1d", "events": "div,splits",
                            "includeAdjustedClose": "false"})
                        if r.status_code == 200:
                            text = r.text
                            break
                        fel[ticker] = f"HTTP {r.status_code}"
                    except httpx.HTTPError as e:
                        fel[ticker] = str(e)
                    time.sleep(1 + forsok * 2)
                time.sleep(self.paus)
                if text is None:
                    continue
                ra[symbol] = text
                try:
                    tolka(ticker, text, fran, till, dagar, slut, senast, utan_kurs)
                    fel.pop(ticker, None)
                except (KeyError, IndexError, TypeError, ValueError) as e:
                    fel[ticker] = f"kunde inte tolka svaret: {e}"
        for d, dag in dagar.items():
            if d in slut:
                dag.handelns_slut = Counter(slut[d]).most_common(1)[0][0]
            if d in senast:
                dag.senast_handlad = sorted(senast[d])[len(senast[d]) // 2]
        return Svar(self.namn, dagar, json.dumps(ra, sort_keys=True).encode(), "json", fel, utan_kurs)

    def hamta_minuter(self, symboler: dict[str, str], fran: datetime, till: datetime) -> MinutSvar:
        """Yahoos minutdata (senaste veckan). Stockholm och USA är nästan i realtid, Oslo cirka 15
        minuter efter. Staplens öppningspris är minutens första avslut."""
        ra: dict[str, str] = {}
        fel: dict[str, str] = {}
        kurser: dict[str, list[list]] = {}
        # Yahoo anger volym 0 för första stapeln i ett svar och lägger till en ofullständig stapel för
        # pågående minut (med udda tidsstämpel): fråga från en halvtimme tidigare och behåll bara hela,
        # avslutade minuter från och med `fran`.
        start, p2 = int(fran.timestamp()), int(till.timestamp()) + 60
        p1 = start - 1800
        with httpx.Client(headers={"User-Agent": ANVANDARAGENT}, timeout=20) as klient:
            for ticker, symbol in symboler.items():
                try:
                    r = klient.get(URL.format(symbol=symbol), params={"period1": p1, "period2": p2, "interval": "1m",
                                                                      "includePrePost": "false"})
                except httpx.HTTPError as e:
                    fel[ticker] = str(e)
                    continue
                time.sleep(self.paus)
                if r.status_code != 200:
                    fel[ticker] = f"HTTP {r.status_code}"
                    continue
                ra[symbol] = r.text
                try:
                    res = json.loads(r.text)["chart"]["result"][0]
                    q = (res.get("indicators", {}).get("quote") or [{}])[0]
                    oppna, vol = q.get("open") or [], q.get("volume") or []
                    kurser[ticker] = [[int(t), _pris(oppna[i]), int(vol[i] or 0) if i < len(vol) else 0]
                                      for i, t in enumerate(res.get("timestamp") or [])
                                      if i > 0 and i < len(oppna) and oppna[i] is not None and t % 60 == 0
                                      and start <= t < p2]
                except (KeyError, IndexError, TypeError, ValueError) as e:
                    fel[ticker] = f"kunde inte tolka svaret: {e}"
        return MinutSvar(self.namn, kurser, json.dumps(ra, sort_keys=True).encode(), "json", fel)
