"""Aktieurval. En liga låser sitt urval i händelsen `liga_skapad`.

`labbet universum hamta` läser Nasdaq Nordics publika aktielista för
Stockholmsbörsens huvudmarknad (Large Cap och Mid Cap), översätter
kortnamnen till Yahoos symboler och kontrollerar att varje symbol ger kurser.
"""

from __future__ import annotations

import json
from datetime import date, timedelta
from html.parser import HTMLParser
from importlib import resources
from pathlib import Path

import httpx

from portfoljlabbet import Fel

NASDAQ = "https://api.nasdaq.com/api/nordic/screener/shares"
KATALOG = Path(str(resources.files("portfoljlabbet") / "data" / "universum"))


def yahoo_symbol(kortnamn: str) -> str:
    return kortnamn.strip().replace(" ", "-") + ".ST"


def hamta_nasdaq(segment: tuple[str, ...] = ("LARGE_CAP", "MID_CAP")) -> list[dict]:
    ut = []
    with httpx.Client(headers={"User-Agent": "Mozilla/5.0", "Accept": "application/json"}, timeout=30) as k:
        for seg in segment:
            r = k.get(NASDAQ, params={"category": "MAIN_MARKET", "tableonly": "false", "market": "STO",
                                      "segment": seg})
            r.raise_for_status()
            for rad in r.json()["data"]["instrumentListing"]["rows"]:
                if rad["currency"] != "SEK" or "PREF" in rad["symbol"]:
                    continue
                ut.append({"ticker": rad["symbol"], "yahoo": yahoo_symbol(rad["symbol"]), "namn": rad["fullName"],
                           "isin": rad["isin"], "marknad": "STO", "valuta": "SEK", "segment": seg.lower(),
                           "sektor": rad.get("sector", "")})
    if not ut:
        raise Fel("Nasdaq gav en tom lista.")
    return sorted(ut, key=lambda x: x["ticker"])


WIKIPEDIA = "https://en.wikipedia.org/w/api.php"
NASDAQ100 = "https://api.nasdaq.com/api/quote/list-type/nasdaq100"


class _Tabell(HTMLParser):
    """Läser första tabellen med id="constituents" (S&P 500 på Wikipedia)."""

    def __init__(self):
        super().__init__()
        self.i_tabell = self.i_cell = False
        self.rader: list[list[str]] = []
        self.rad: list[str] | None = None
        self.text = ""

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "table" and a.get("id") == "constituents":
            self.i_tabell = True
        elif self.i_tabell and tag == "tr":
            self.rad = []
        elif self.i_tabell and tag in ("td", "th") and self.rad is not None:
            self.i_cell, self.text = True, ""

    def handle_endtag(self, tag):
        if tag == "table" and self.i_tabell:
            self.i_tabell = False
        elif self.i_tabell and tag in ("td", "th") and self.i_cell:
            self.rad.append(self.text.strip())
            self.i_cell = False
        elif self.i_tabell and tag == "tr" and self.rad:
            self.rader.append(self.rad)
            self.rad = None

    def handle_data(self, data):
        if self.i_cell:
            self.text += data


def hamta_usa() -> list[dict]:
    """S&P 500 (Wikipedia) och Nasdaq-100 (Nasdaq). Kortnamn med punkt blir bindestreck hos Yahoo."""
    aktier: dict[str, dict] = {}
    # Wikimedia kräver en User-Agent som säger vem som frågar: projektets publika repo, inga personuppgifter.
    with httpx.Client(headers={"User-Agent": "sharpe-portfoljlabbet/0.1 (https://github.com/wh1xdy/finance-platform)",
                               "Accept": "application/json"}, timeout=30) as k:
        r = k.get(WIKIPEDIA, params={"action": "parse", "page": "List of S&P 500 companies", "prop": "text",
                                     "format": "json", "formatversion": "2"})
        r.raise_for_status()
        p = _Tabell()
        p.feed(r.json()["parse"]["text"])
        for rad in p.rader[1:]:
            if len(rad) >= 3 and rad[0]:
                aktier[rad[0]] = {"ticker": rad[0], "namn": rad[1], "sektor": rad[2], "index": ["S&P 500"]}
        r = k.get(NASDAQ100, headers={"User-Agent": "Mozilla/5.0"})
        r.raise_for_status()
        for rad in r.json()["data"]["data"]["rows"]:
            t = rad["symbol"].strip()
            namn = rad["companyName"].replace(" Common Stock", "").replace(" Class A", " A").strip()
            if t in aktier:
                aktier[t]["index"].append("Nasdaq-100")
            else:
                aktier[t] = {"ticker": t, "namn": namn, "sektor": rad.get("sector", ""), "index": ["Nasdaq-100"]}
    if len(aktier) < 450:
        raise Fel(f"Bara {len(aktier)} amerikanska aktier hittades; listorna har troligen ändrat format.")
    try:
        svenska = {a["ticker"] for a in ladda("stockholm-large-mid")}
    except Fel:
        svenska = set()
    ut = []
    for a in sorted(aktier.values(), key=lambda a: a["ticker"]):
        # Samma kortnamn som en svensk aktie (t.ex. EQT) får suffixet .US hos oss.
        ut.append({"ticker": a["ticker"] + ".US" if a["ticker"] in svenska else a["ticker"],
                   "yahoo": a["ticker"].replace(".", "-"), "namn": a["namn"], "isin": "",
                   "marknad": "US", "valuta": "USD", "segment": " + ".join(a["index"]), "sektor": a["sektor"]})
    return ut


def kontrollera_symboler(aktier: list[dict]) -> tuple[list[dict], list[dict]]:
    from portfoljlabbet.kurser.yahoo import Yahoo

    idag = date.today()
    svar = Yahoo().hamta({a["ticker"]: a["yahoo"] for a in aktier}, idag - timedelta(days=10), idag)
    har = {t for dag in svar.dagar.values() for t in dag.kurser}
    return [a for a in aktier if a["ticker"] in har], [a for a in aktier if a["ticker"] not in har]


def spara(namn: str, aktier: list[dict], kalla: str) -> Path:
    KATALOG.mkdir(parents=True, exist_ok=True)
    fil = KATALOG / f"{namn}.json"
    fil.write_text(json.dumps({"namn": namn, "kalla": kalla, "hamtad": date.today().isoformat(),
                               "aktier": aktier}, ensure_ascii=False, indent=1) + "\n")
    return fil


def ladda(namn: str) -> list[dict]:
    fil = KATALOG / f"{namn}.json"
    if not fil.exists():
        raise Fel(f"Urvalet {namn} finns inte. Skapa det med: labbet universum hamta")
    aktier = json.loads(fil.read_text())["aktier"]
    for a in aktier:
        a.setdefault("marknad", "STO")
        a.setdefault("valuta", "SEK")
    return aktier
