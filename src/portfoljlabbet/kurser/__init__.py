"""Kurskällor. En källa är utbytbar: allt motorn behöver är Svar nedan.

Svaret registreras som en händelse (`kurser`) per handelsdag, och de råa
svaren från källan arkiveras byte för byte med SHA-256 i händelsen. Därmed kan
vem som helst med tillgång till källan kontrollera att kurserna inte ändrats.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Protocol

from portfoljlabbet import Fel


@dataclass
class Dag:
    datum: date
    kurser: dict[str, dict] = field(default_factory=dict)  # ticker -> {"stangning": "123.4", "volym": 1000}
    handelns_slut: str | None = None  # ISO UTC, enligt källan
    senast_handlad: str | None = None  # ISO UTC, median av senaste avslut enligt källan
    utdelningar: dict[str, str] = field(default_factory=dict)  # ticker -> belopp per aktie, ex-dag = datum
    splittar: dict[str, list[int]] = field(default_factory=dict)  # ticker -> [täljare, nämnare]


@dataclass
class Svar:
    kalla: str
    dagar: dict[date, Dag]
    ra: bytes  # källans råa svar, arkiveras
    ra_typ: str  # filändelse, t.ex. "json"
    fel: dict[str, str] = field(default_factory=dict)  # ticker -> felbeskrivning
    # Dag -> antal aktier som har en stapel den dagen men ingen stängningskurs. Då har det handlats
    # men källan har inte kursen ännu, och dagen får inte registreras som "ingen handel".
    utan_kurs: dict[date, int] = field(default_factory=dict)


@dataclass
class MinutSvar:
    """Minutstaplar för löpande fyllning: ticker -> [[epok (staplens början, UTC), första avslutets pris,
    volym]]. Minuter utan avslut saknas eller har volym 0."""
    kalla: str
    kurser: dict[str, list[list]]
    ra: bytes
    ra_typ: str
    fel: dict[str, str] = field(default_factory=dict)


class Kurskalla(Protocol):
    namn: str

    def hamta(self, symboler: dict[str, str], fran: date, till: date) -> Svar:
        """symboler: vår ticker -> källans symbol. Returnerar dagar fran..till (inklusive)."""
        ...

    def hamta_minuter(self, symboler: dict[str, str], fran: datetime, till: datetime) -> MinutSvar:
        """Minutstaplar (öppningspris = första avslutet i minuten) mellan fran och till."""
        ...


def kalla(namn: str) -> Kurskalla:
    if namn == "yahoo":
        from portfoljlabbet.kurser.yahoo import Yahoo

        return Yahoo()
    raise Fel(f"Okänd kurskälla: {namn}")
