from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import pytest

import base64
import json
import secrets

from portfoljlabbet import forsegling, stampel, tid
from portfoljlabbet.config import Konfig
from portfoljlabbet.kalender import stangningstid
from portfoljlabbet.kurser import Dag, MinutSvar, Svar
from portfoljlabbet.tjanst import Labb
from portfoljlabbet.tid import STOCKHOLM

UNIVERSUM = {"namn": "test", "aktier": [
    {"ticker": "AAA", "yahoo": "AAA.ST", "namn": "Aktie A", "isin": "SE0000000001"},
    {"ticker": "BBB B", "yahoo": "BBB-B.ST", "namn": "Aktie B", "isin": "SE0000000002"},
    {"ticker": "CCC", "yahoo": "CCC.ST", "namn": "Aktie C", "isin": "SE0000000003"},
]}


class FalskKalla:
    """Deterministiska kurser: AAA 100 + dagindex, BBB B 50, CCC 10. Går att skriva över."""

    namn = "falsk"

    def __init__(self):
        self.extra: dict[date, dict[str, str]] = {}
        self.meta: dict[date, dict] = {}
        self.stangt: set[date] = set()
        self.anrop = 0
        # Minutdata: ticker -> {epok: (pris, volym)}. Utan värde: AAA 200 + minuter sedan 09:00 / 100,
        # AAPL 300, valutor fasta; CCC handlas aldrig (illikvid).
        self.minuter: dict[str, dict[int, tuple[str, int]]] = {}
        self.minutanrop = 0
        self.borta: dict[str, date] = {}  # ticker -> första dagen utan kurs (avnoterad)
        self.utan_kurs: set[date] = set()  # dagar med staplar men utan stängningskurs (Yahoos null)

    def hamta_minuter(self, symboler, fran, till):
        self.minutanrop += 1
        ut = {}
        t = int(fran.timestamp()) // 60 * 60
        while t <= int(till.timestamp()):
            for tk in symboler:
                if tk in self.minuter:
                    if t in self.minuter[tk]:
                        p, v = self.minuter[tk][t]
                        ut.setdefault(tk, []).append([t, p, v])
                    continue
                if tk == "CCC":
                    continue
                lokal = datetime.fromtimestamp(t, timezone.utc).astimezone(STOCKHOLM)
                if tk == "AAA" and 9 <= lokal.hour and (lokal.hour, lokal.minute) < (17, 30):
                    pris = 200 + ((lokal.hour - 9) * 60 + lokal.minute) / 100
                    ut.setdefault(tk, []).append([t, f"{pris:.2f}", 1000])
                elif tk == "AAPL":
                    ut.setdefault(tk, []).append([t, "300", 5000])
                elif tk.startswith("_FX_"):
                    ut.setdefault(tk, []).append([t, "10" if tk == "_FX_USD" else "0.9", 0])
            t += 60
        return MinutSvar(self.namn, ut, b'{"falsk": "minuter"}', "json", {})

    def hamta(self, symboler, fran, till):
        self.anrop += 1
        dagar = {}
        d = fran
        utan: dict[date, int] = {}
        while d <= till:
            if d in self.utan_kurs:
                utan[d] = len(symboler)
            elif d.weekday() < 5 and d not in self.stangt:
                i = (d - date(2026, 11, 1)).days
                kurser = {"AAA": {"stangning": str(100 + i), "volym": 6_000_000},
                          "BBB B": {"stangning": "50", "volym": 100_000},
                          "CCC": {"stangning": "10", "volym": 1000}}
                for t, v in self.extra.get(d, {}).items():
                    kurser[t] = {"stangning": v, "volym": kurser.get(t, {}).get("volym", 1000)}
                kurser["AAPL"] = {"stangning": "200", "volym": 50_000_000}
                kurser["_FX_USD"] = {"stangning": "10", "volym": 0}
                kurser["EQNR"] = {"stangning": "250", "volym": 5_000_000}
                kurser["_FX_NOK"] = {"stangning": "0.9", "volym": 0}
                kurser = {t: v for t, v in kurser.items() if t in symboler and not (t in self.borta and d >= self.borta[t])}
                marknad = "US" if "AAPL" in symboler else "OSL" if "EQNR" in symboler else "STO"
                slut = stangningstid(d, marknad).astimezone(timezone.utc)
                dag = Dag(d, kurser, slut.isoformat(timespec="seconds"),
                          (slut - timedelta(seconds=5)).isoformat(timespec="seconds"))
                for k, v in self.meta.get(d, {}).items():
                    setattr(dag, k, v)
                dagar[d] = dag
            d += timedelta(days=1)
        return Svar(self.namn, dagar, b'{"falsk": true}', "json", {}, utan)


def stockholm(y, m, d, hh=10, mm=0) -> datetime:
    return datetime(y, m, d, hh, mm, tzinfo=STOCKHOLM)


@pytest.fixture
def klocka():
    def satt(t: datetime):
        tid.satt_nu(t.astimezone(timezone.utc))
    satt(stockholm(2026, 12, 2))
    yield satt
    tid.satt_nu(None)


@pytest.fixture
def tsa(monkeypatch):
    """Falsk TSA som stämplar med aktuell (styrd) tid, eller en vald tid."""
    lage = {"tid": None}
    utfardade: dict[bytes, stampel.Stampelinfo] = {}
    riktig_tolka = stampel.tolka_svar

    def hamta(url, hash_hex):
        t = lage["tid"] or tid.iso(tid.nu())
        der = b"falsk-tsr:" + hash_hex.encode()
        utfardade[der] = stampel.Stampelinfo(t, 1, "Falsk TSA")
        return der, utfardade[der]

    def tolka(der, digest, nonce=None):
        if der.startswith(b"falsk-tsr:"):
            if der != b"falsk-tsr:" + digest.hex().encode():
                raise stampel.Fel("Tidsstämpeln gäller en annan hash.")
            return utfardade[der]
        return riktig_tolka(der, digest, nonce)

    monkeypatch.setattr(stampel, "hamta", hamta)
    monkeypatch.setattr(stampel, "tolka_svar", tolka)
    return lage


@pytest.fixture
def labb(tmp_path, klocka, tsa):
    k = Konfig(hem=tmp_path / "hem", tsa=("falsk",), kurskalla="falsk", bas_url="http://test", saker_cookie=False)
    return Labb(k, FalskKalla())


@pytest.fixture
def ligafil(tmp_path):
    def skapa(usa=False, oslo=False, **over):
        rader = {"namn": '"Testligan"', "start": '"2026-12-07"', "slut": '"2026-12-11"',
                 "startkapital": '"100000"', "riskfri_ranta_ar": '"0"'}
        rader.update({k: v for k, v in over.items()})
        text = "\n".join(f"{k} = {v}" for k, v in rader.items() if v is not None)  # slut=None: öppen liga
        text += "\n[universum]\nnamn = \"test\"\n"
        aktier = UNIVERSUM["aktier"] + ([{"ticker": "AAPL", "yahoo": "AAPL", "namn": "Apple", "isin": "",
                                           "marknad": "US", "valuta": "USD"}] if usa else []) \
            + ([{"ticker": "EQNR", "yahoo": "EQNR.OL", "namn": "Equinor", "isin": "", "marknad": "OSL",
                 "valuta": "NOK"}] if oslo else [])
        for a in aktier:
            text += "[[universum.aktier]]\n" + "\n".join(f'{k} = "{v}"' for k, v in a.items()) + "\n"
        f = tmp_path / "liga.toml"
        f.write_text(text)
        return f
    return skapa


class FalskForsegling:
    """Skapar kryptotexter med riktig tlock-rubrik men utan riktig kryptering, och
    'öppnar' dem ur ett register. Ingen nätverkstrafik i testerna."""

    def __init__(self):
        self.register: dict[str, str] = {}

    def forsegla(self, runda: int, klartext: dict | str) -> str:
        text = klartext if isinstance(klartext, str) else json.dumps(klartext)
        kropp = f"age-encryption.org/v1\n-> tlock {runda} {forsegling.KEDJA}\n".encode() + secrets.token_bytes(32)
        c = "-----BEGIN AGE ENCRYPTED FILE-----\n" + base64.b64encode(kropp).decode() + "\n-----END AGE ENCRYPTED FILE-----\n"
        self.register[c] = text
        return c

    def oppna(self, chiffer: list[str]) -> list[dict]:
        return [{"ok": True, "text": self.register[c]} if c in self.register else {"ok": False, "fel": "trasig"}
                for c in chiffer]


@pytest.fixture(autouse=True)
def falsk_forsegling(monkeypatch):
    f = FalskForsegling()
    monkeypatch.setattr(forsegling, "oppna", f.oppna)
    return f
