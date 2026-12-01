"""Aktieurval. En liga låser sitt urval i händelsen `liga_skapad`.

`labbet universum hamta` läser Nasdaq Nordics publika aktielista för
Stockholmsbörsens huvudmarknad (Large Cap och Mid Cap), översätter
kortnamnen till Yahoos symboler och kontrollerar att varje symbol ger kurser.
"""

from __future__ import annotations

import json
from datetime import date, timedelta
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
                           "isin": rad["isin"], "segment": seg.lower(), "sektor": rad.get("sector", "")})
    if not ut:
        raise Fel("Nasdaq gav en tom lista.")
    return sorted(ut, key=lambda x: x["ticker"])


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
    return json.loads(fil.read_text())["aktier"]
