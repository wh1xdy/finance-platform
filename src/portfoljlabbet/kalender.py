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

from zoneinfo import ZoneInfo

from portfoljlabbet.tid import STOCKHOLM

NEW_YORK = ZoneInfo("America/New_York")
OSLO = ZoneInfo("Europe/Oslo")
NORMAL_STANGNING = time(17, 30)
HALVDAG_STANGNING = time(13, 0)
US_STANGNING = time(16, 0)
US_HALVDAG = time(13, 0)
# Euronext Oslo Børs: kontinuerlig handel till 16.20, slutauktion 16.20–16.25 som sätter slutkursen.
# Halvdag: handel till 13.00, auktion 13.00–13.05 (Euronext, halvdagsschemat 27 mars 2024).
OSL_STANGNING = time(16, 25)
OSL_HALVDAG = time(13, 5)
TYP = {"STO": "stangning", "US": "stangning_us", "OSL": "stangning_osl"}
MARKNAD = {v: k for k, v in TYP.items()}
TIDSZON = {"STO": STOCKHOLM, "US": NEW_YORK, "OSL": OSLO}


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


def _nte_veckodag(ar: int, manad: int, veckodag: int, n: int) -> date:
    d = date(ar, manad, 1)
    d += timedelta(days=(veckodag - d.weekday()) % 7)
    return d + timedelta(weeks=n - 1)


def _sista_veckodag(ar: int, manad: int, veckodag: int) -> date:
    d = date(ar + (manad == 12), manad % 12 + 1, 1) - timedelta(days=1)
    return d - timedelta(days=(d.weekday() - veckodag) % 7)


def _observerad(d: date) -> date:
    return d - timedelta(days=1) if d.weekday() == 5 else d + timedelta(days=1) if d.weekday() == 6 else d


def us_stangda_dagar(ar: int) -> set[date]:
    """NYSE/Nasdaq. Nyårsdagen flyttas inte till fredagen före (NYSE:s regel)."""
    nyar = date(ar, 1, 1)
    dagar = {
        nyar + timedelta(days=1) if nyar.weekday() == 6 else nyar,
        _nte_veckodag(ar, 1, 0, 3), _nte_veckodag(ar, 2, 0, 3), pask(ar) - timedelta(days=2),
        _sista_veckodag(ar, 5, 0), _observerad(date(ar, 6, 19)), _observerad(date(ar, 7, 4)),
        _nte_veckodag(ar, 9, 0, 1), _nte_veckodag(ar, 11, 3, 4), _observerad(date(ar, 12, 25)),
    }
    return {d for d in dagar if d.weekday() < 5}


def us_halvdagar(ar: int) -> set[date]:
    dagar = {date(ar, 7, 3), _nte_veckodag(ar, 11, 3, 4) + timedelta(days=1), date(ar, 12, 24)}
    return {d for d in dagar if d.weekday() < 5 and d not in us_stangda_dagar(ar)}


def osl_stangda_dagar(ar: int) -> set[date]:
    """Euronext Oslo Børs: nyår, skärtorsdag, långfredag, annandag påsk, 1 maj, 17 maj, Kristi himmelsfärd,
    annandag pingst, julafton, juldagen, annandag jul och nyårsafton (stämmer med Euronexts kalender
    för 2026 och 2027, kontrollerad 2026-12-02)."""
    p = pask(ar)
    return {
        date(ar, 1, 1), p - timedelta(days=3), p - timedelta(days=2), p + timedelta(days=1), date(ar, 5, 1),
        date(ar, 5, 17), p + timedelta(days=39), p + timedelta(days=50),
        date(ar, 12, 24), date(ar, 12, 25), date(ar, 12, 26), date(ar, 12, 31),
    }


def osl_halvdagar(ar: int) -> set[date]:
    """Onsdagen före påsk."""
    return {pask(ar) - timedelta(days=4)}


def handelsdag(d: date, marknad: str = "STO") -> bool:
    if marknad == "US":
        return d.weekday() < 5 and d not in us_stangda_dagar(d.year)
    if marknad == "OSL":
        return d.weekday() < 5 and d not in osl_stangda_dagar(d.year)
    return d.weekday() < 5 and d not in stangda_dagar(d.year)


def stangningstid(d: date, marknad: str = "STO") -> datetime:
    if marknad == "US":
        t = US_HALVDAG if d in us_halvdagar(d.year) else US_STANGNING
        return datetime.combine(d, t, tzinfo=NEW_YORK)
    if marknad == "OSL":
        t = OSL_HALVDAG if d in osl_halvdagar(d.year) else OSL_STANGNING
        return datetime.combine(d, t, tzinfo=OSLO)
    t = HALVDAG_STANGNING if d in halvdagar(d.year) else NORMAL_STANGNING
    return datetime.combine(d, t, tzinfo=STOCKHOLM)


OPPNING = {"STO": time(9, 0), "OSL": time(9, 0), "US": time(9, 30)}


def oppningstid(d: date, marknad: str = "STO") -> datetime:
    """När den löpande handeln börjar (lokal tid på börsen)."""
    return datetime.combine(d, OPPNING[marknad], tzinfo=TIDSZON[marknad])


def lopande_fyllningstid(bevis: datetime, marknad: str, min_sekunder: int) -> datetime:
    """Löpande fyllning: första hela minut minst `min_sekunder` efter tidsstämpeln som bevisar att
    ordern fanns. Utanför börsens öppettider (eller efter stängningen) blir det nästa öppning.
    Priset är första avslutet från och med den minuten, så det kan aldrig ha varit känt när
    ordern stämplades."""
    t = bevis + timedelta(seconds=min_sekunder)
    if t.second or t.microsecond:
        t = t.replace(second=0, microsecond=0) + timedelta(minutes=1)
    d = t.astimezone(TIDSZON[marknad]).date()
    for _ in range(30):
        if handelsdag(d, marknad):
            if t < stangningstid(d, marknad):
                return max(t, oppningstid(d, marknad))
        d += timedelta(days=1)
        t = datetime.combine(d, time(0), tzinfo=TIDSZON[marknad])
    raise ValueError("ingen handelsdag inom 30 dagar")


def handelsdagar(fran: date, till: date, marknad: str = "STO") -> list[date]:
    ut, d = [], fran
    while d <= till:
        if handelsdag(d, marknad):
            ut.append(d)
        d += timedelta(days=1)
    return ut


def handelsdagar_fore(d: date, antal: int, marknad: str = "STO") -> list[date]:
    ut, x = [], d - timedelta(days=1)
    while len(ut) < antal:
        if handelsdag(x, marknad):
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

    @staticmethod
    def for_marknad(d: date, marknad: str) -> "Tillfalle":
        return Tillfalle(d, TYP[marknad])

    @property
    def marknad(self) -> str:
        if self.typ not in MARKNAD:
            raise ValueError(f"okänd fyllningstyp {self.typ}")
        return MARKNAD[self.typ]

    def stangning(self) -> datetime:
        return stangningstid(self.datum, self.marknad)

    def ordertid(self, minuter_fore: int) -> datetime:
        """Sista tidpunkt att lägga eller makulera order till detta tillfälle."""
        return self.stangning() - timedelta(minutes=minuter_fore)


def nasta_tillfalle(nar: datetime, start: date, slut: date, minuter_fore: int,
                    marknad: str = "STO") -> Tillfalle | None:
    """Första tillfälle i ligan på marknaden vars ordertid ännu inte passerats."""
    d = max(start, nar.astimezone(STOCKHOLM).date() - timedelta(days=1))
    while d <= slut:
        if handelsdag(d, marknad):
            t = Tillfalle.for_marknad(d, marknad)
            if nar < t.ordertid(minuter_fore):
                return t
        d += timedelta(days=1)
    return None


def tillfallen(fran: date, till: date, marknader: list[str]) -> list[Tillfalle]:
    """Alla fyllningstillfällen i tidsordning (efter stängningstid)."""
    alla = [Tillfalle.for_marknad(d, m) for m in marknader for d in handelsdagar(fran, till, m)]
    return sorted(alla, key=lambda t: t.stangning())
