"""Minimal Python-klient för Sharpes API, med ombalansering mot målvikter.

    from labbet_klient import Klient
    k = Klient("https://sharpe.wh1xdy.com", nyckel)          # nyckel från /konto
    liga = k.ligor()[0]["liga_id"]
    k.ombalansera(liga, {"VOLV B": 0.05, "ABB": 0.05, ...})  # vikter av portföljvärdet

Alla order fylls till stängningskurs vid nästa tillfälle, så klienten räknar
antal ur senaste stängningskurs plus ligans modellerade slippage och courtage.
Kvitton sparas i kvitton-<liga>.jsonl – behåll dem för granskning.
"""

from __future__ import annotations

import json
import math
from pathlib import Path

import httpx


class Klient:
    def __init__(self, bas: str, nyckel: str, kvittokatalog: Path = Path(".")):
        self.http = httpx.Client(base_url=bas.rstrip("/") + "/api/v1",
                                 headers={"Authorization": f"Bearer {nyckel}"}, timeout=30)
        self.kvittokatalog = kvittokatalog

    def _get(self, url: str, **params):
        r = self.http.get(url, params=params)
        if r.status_code >= 400:
            raise RuntimeError(r.json().get("fel", r.text))
        return r.json()

    def ligor(self) -> list[dict]:
        return self._get("/ligor")

    def aktier(self, liga: str) -> list[dict]:
        return self._get(f"/ligor/{liga}/aktier")

    def kurser(self, fran: str | None = None) -> dict:
        return self._get("/kurser", **({"fran": fran} if fran else {}))

    def portfolj(self, liga: str) -> dict:
        return self._get(f"/ligor/{liga}/portfolj")

    def oppna_ordrar(self, liga: str) -> list[dict]:
        return self._get(f"/ligor/{liga}/order", status="oppen")

    def topplista(self, liga: str) -> dict:
        return self._get(f"/ligor/{liga}/topplista")

    def lagg(self, liga: str, ordrar: list[dict]) -> list[dict]:
        kvitton = []
        for i in range(0, len(ordrar), 500):
            r = self.http.post(f"/ligor/{liga}/order", json={"ordrar": ordrar[i:i + 500]})
            if r.status_code >= 400:
                raise RuntimeError(r.json().get("fel", r.text))
            kvitton += r.json()["kvitton"]
        with open(self.kvittokatalog / f"kvitton-{liga}.jsonl", "a") as f:
            for k in kvitton:
                f.write(json.dumps(k, ensure_ascii=False) + "\n")
        return kvitton

    def makulera_alla(self, liga: str) -> None:
        for o in self.oppna_ordrar(liga):
            self.http.delete(f"/ligor/{liga}/order/{o['order_id']}")

    def ombalansera(self, liga: str, vikter: dict[str, float], min_affar_kr: float = 500.0,
                    torrkorning: bool = False) -> list[dict]:
        """Order som för portföljen mot målvikterna (andel av totalt värde).
        Aktier som inte finns i vikter säljs. Säljer före köp (motorn gör likadant).
        Affärer under min_affar_kr hoppas över: de kostar mer i spread än de ger."""
        info = next(l for l in self.ligor() if l["liga_id"] == liga)
        kostnader = info["parametrar"]["kostnader"]
        courtage = float(kostnader["courtage_bps"]) / 1e4
        vaxling = float(kostnader.get("vaxling_bps", 0)) / 1e4
        aktier = {a["ticker"]: a for a in self.aktier(liga)}
        p = self.portfolj(liga)
        varde = float(p["varde"])
        nu = {i["ticker"]: i["antal"] for i in p["innehav"]}
        ordrar = []
        for ticker in sorted(set(nu) | set(vikter)):
            a = aktier[ticker]
            if a.get("kurs_sek") is None:
                continue
            kurs = float(a["kurs_sek"])  # i kronor; amerikanska aktier omräknade med senaste valutakurs
            slip = float(a["spread_bps"]) / 2e4
            vx = vaxling if a.get("valuta", "SEK") != "SEK" else 0.0
            mal = vikter.get(ticker, 0.0) * varde
            if mal > 0:
                mal_antal = math.floor(mal / (kurs * (1 + slip) * (1 + courtage + vx)))
            else:
                mal_antal = 0
            diff = mal_antal - nu.get(ticker, 0)
            if diff == 0 or abs(diff) * kurs < min_affar_kr:
                continue
            ordrar.append({"ticker": ticker, "sida": "kop" if diff > 0 else "salj", "antal": abs(diff),
                           "ref": "ombalansering"})
        ordrar.sort(key=lambda o: o["sida"] != "salj")
        if torrkorning or not ordrar:
            return ordrar
        self.lagg(liga, ordrar)
        return ordrar
