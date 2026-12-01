"""Handelskalender för Nasdaq Stockholm och ligornas fyllningstillfällen.

Kalendern är bara en förväntan. Motorn litar inte på den för rättvisan: ett
fyllningstillfälle är giltigt bara om ordertiden bevisligen stängdes (stämplad)
före den stängningstid som kursdatan själv anger. Har kalendern fel om en
halvdag fylls alltså ingenting till ett pris som redan var känt – ordrarna
väntar till nästa tillfälle.

Halvdagarna nedan följer Nasdaq Stockholms mönster och är kontrollerade
2026-12-01 mot Nasdaqs och Cboes listor för 2026 (5/1, 2/4, 30/4, 13/5, 30/10)
och början av 2027 (5/1, 25/3, 30/4, 5/5). Kontrollera inför varje nytt år.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

from portfoljlabbet.tid import STOCKHOLM

NORMAL_STANGNING = time(17, 30)
HALVDAG_STANGNING = time(13, 0)


def pask(ar: int) -> date:
    a = ar % 19
    b, c = divmod(ar, 100)
    d, e = divmod(b, 4)
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = divmod(c, 4)
    l = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l) // 451
    manad, dag = divmod(h + l - 7 * m + 114, 31)
    return date(ar, manad, dag + 1)


def _fredag_mellan(start: date, slut: date) -> date:
    d = start
    while d.weekday() != 4:
        d += timedelta(days=1)
    assert d <= slut
    return d


def stangda_dagar(ar: int) -> set[date]:
    p = pask(ar)
    return {
        date(ar, 1, 1), date(ar, 1, 6), p - timedelta(days=2), p + timedelta(days=1), date(ar, 5, 1),
        p + timedelta(days=39), date(ar, 6, 6), _fredag_mellan(date(ar, 6, 19), date(ar, 6, 25)),
        date(ar, 12, 24), date(ar, 12, 25), date(ar, 12, 26), date(ar, 12, 31),
    }


def halvdagar(ar: int) -> set[date]:
    p = pask(ar)
    return {
        date(ar, 1, 5), p - timedelta(days=3), date(ar, 4, 30), p + timedelta(days=38),
        _fredag_mellan(date(ar, 10, 30), date(ar, 11, 5)),
    }


def handelsdag(d: date) -> bool:
    return d.weekday() < 5 and d not in stangda_dagar(d.year)


def stangningstid(d: date) -> datetime:
    t = HALVDAG_STANGNING if d in halvdagar(d.year) else NORMAL_STANGNING
    return datetime.combine(d, t, tzinfo=STOCKHOLM)


def handelsdagar(fran: date, till: date) -> list[date]:
    ut, d = [], fran
    while d <= till:
        if handelsdag(d):
            ut.append(d)
        d += timedelta(days=1)
    return ut


def handelsdagar_fore(d: date, antal: int) -> list[date]:
    ut, x = [], d - timedelta(days=1)
    while len(ut) < antal:
        if handelsdag(x):
            ut.append(x)
        x -= timedelta(days=1)
    return list(reversed(ut))


@dataclass(frozen=True, order=True)
class Tillfalle:
    """Ett fyllningstillfälle. Nyckeln är 'ÅÅÅÅ-MM-DD/stangning'."""

    datum: date
    typ: str = "stangning"

    @property
    def nyckel(self) -> str:
        return f"{self.datum.isoformat()}/{self.typ}"

    @staticmethod
    def fran_nyckel(s: str) -> "Tillfalle":
        d, typ = s.split("/")
        return Tillfalle(date.fromisoformat(d), typ)

    def ordertid(self, minuter_fore: int) -> datetime:
        """Sista tidpunkt att lägga eller makulera order till detta tillfälle."""
        if self.typ != "stangning":
            raise ValueError(f"okänd fyllningstyp {self.typ}")
        return stangningstid(self.datum) - timedelta(minutes=minuter_fore)


def nasta_tillfalle(nar: datetime, start: date, slut: date, minuter_fore: int) -> Tillfalle | None:
    """Första tillfälle i ligan vars ordertid ännu inte passerats."""
    d = max(start, nar.astimezone(STOCKHOLM).date())
    while d <= slut:
        if handelsdag(d):
            t = Tillfalle(d)
            if nar < t.ordertid(minuter_fore):
                return t
        d += timedelta(days=1)
    return None
