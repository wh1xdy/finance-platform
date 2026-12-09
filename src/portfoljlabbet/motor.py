"""Motorn: räknar fram ligornas tillstånd ur händelseloggen.

Samma kod används när servern fyller order och när någon granskar i efterhand.
En `fyllning`-händelse är bara serverns påstående om resultatet: motorn räknar
alltid om det ur reglerna och tidigare händelser och noterar varje avvikelse.

Rättviseregeln: en order fylls aldrig till ett pris som gick att känna till när
den lades. Ett fyllningstillfälle är giltigt bara om
  1. ordertiden stängdes (händelsen `ordertid_stangd`) efter ordertiden,
  2. en extern tidsstämpel bevisar att stängningen fanns före handelns slut,
  3. kursdatan inte visar avslut efter den tidpunkten saknas (dvs. priset var okänt).
Bara order som ligger i kedjan före stängningen fylls. En makulering som loggats
efter stängningen gäller först efter fyllningen.

Förseglade order (`order_forseglad`) är tidslåst krypterade till drand-rundan
direkt efter ordertiden och får innehåll först med `order_oppnad`. Bara öppnade
order fylls; klartexten måste höra till rätt användare, liga och order-id.

En liga utan `slut` är öppen: den pågår tills vidare och nya deltagare kan gå med
när som helst. Överföringar mellan deltagare (`overforing`, bara om parametern
`overforingar` är satt) följer samma ordertid som order och genomförs vid
fyllningen, efter räntan och före affärerna.

Löpande fyllning (parametern fyllning.typ = "lopande"): en order (`order_lopande`) fylls till första
avslutet i första hela minuten minst `min_sekunder` efter den externa tidsstämpeln som täcker den,
enligt minutdata (`minutkurser`). Blir det inget avslut fylls den till dagens stängningskurs.
Löpande order kan inte makuleras. Utdelningar och splittar räknas på innehavet vid dagens början.

Avnotering (parametern `avnotering_dagar`): saknar en aktie kurs de N senaste handelsdagarna på sin
börs räknas den som avnoterad. Innehavet görs om till kassa till sista kursen (som ett kontant uppköp),
och order i aktien avvisas.
"""

from __future__ import annotations

import statistics
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from decimal import ROUND_FLOOR, ROUND_HALF_EVEN, Decimal

from datetime import timedelta

from portfoljlabbet import forsegling
from portfoljlabbet.kalender import TIDSZON, Tillfalle, handelsdagar, lopande_fyllningstid
from portfoljlabbet.kedja import Handelse, innehallshash, kanonisk
from portfoljlabbet.tid import fran_iso, iso

D = Decimal
ORE = D("0.01")
PRISSTEG = D("0.0001")
TIOTUSEN = D(10000)


def kr(x: Decimal) -> Decimal:
    return x.quantize(ORE, ROUND_HALF_EVEN)


def pris(x: Decimal) -> Decimal:
    return x.quantize(PRISSTEG, ROUND_HALF_EVEN)


def s(x: Decimal) -> str:
    return format(x, "f")


@dataclass
class Order:
    order_id: str
    nr: int
    tid: str
    liga_id: str
    anvandare_id: str
    ticker: str
    sida: str  # "kop" | "salj"
    antal: int
    tillfalle: str
    kanal: str
    ref: str
    status: str = "oppen"  # oppen | fylld | delvis | avvisad | makulerad | utgangen
    makulerad_nr: int | None = None
    fylld_antal: int = 0
    pris: str | None = None
    courtage: str | None = None
    belopp: str | None = None
    kommentar: str = ""
    fylld_datum: str | None = None
    forseglad: bool = False
    runda: int | None = None
    oppnad: bool = False
    lopande: bool = False
    fylls_fran: str | None = None  # löpande: fyllningstiden (UTC) ur tidsstämpeln

    def som_dict(self) -> dict:
        return {k: getattr(self, k) for k in self.__dataclass_fields__}


@dataclass
class Overforing:
    overforing_id: str
    nr: int
    tid: str
    fran: str
    till: str
    belopp: Decimal
    tillfalle: str
    status: str = "vantar"  # vantar | genomford | avvisad
    kommentar: str = ""
    datum: str | None = None

    def som_dict(self) -> dict:
        return {k: s(v) if isinstance(v, Decimal) else v for k, v in
                ((k, getattr(self, k)) for k in self.__dataclass_fields__)}


@dataclass
class Deltagare:
    anvandare_id: str
    kassa: Decimal
    innehav: dict[str, int] = field(default_factory=dict)
    gick_med_nr: int = 0


@dataclass
class Liga:
    id: str
    parametrar: dict
    parametrar_hash: str
    skapad_nr: int
    skapad_tid: str
    deltagare: dict[str, Deltagare] = field(default_factory=dict)
    ordrar: dict[str, Order] = field(default_factory=dict)
    fyllda: dict[str, int] = field(default_factory=dict)  # tillfällesnyckel -> händelsenr
    ranta_dagar: set[str] = field(default_factory=set)
    varden: list[tuple[str, dict[str, Decimal], dict[str, Decimal]]] = field(default_factory=list)
    affarer: list[dict] = field(default_factory=list)
    senaste_fyllning_nr: int = 0
    overforingar: dict[str, Overforing] = field(default_factory=dict)
    floden: dict[str, dict[str, Decimal]] = field(default_factory=dict)  # datum -> deltagare -> netto in
    bolagshandelser: list[dict] = field(default_factory=list)  # utdelningar, splittar och avnoteringar, med datum
    avnoterade: set[str] = field(default_factory=set)
    ranta: dict[str, Decimal] = field(default_factory=dict)  # deltagare -> summa ränta på kassan

    @property
    def start(self) -> date:
        return date.fromisoformat(self.parametrar["start"])

    @property
    def oppen(self) -> bool:
        """Ingen slutdag: ligan pågår tills vidare."""
        return "slut" not in self.parametrar

    @property
    def slut(self) -> date:
        return date.max if self.oppen else date.fromisoformat(self.parametrar["slut"])

    @property
    def lopande(self) -> bool:
        return self.parametrar["fyllning"].get("typ") == "lopande"

    @property
    def min_sekunder(self) -> int:
        return int(self.parametrar["fyllning"].get("min_sekunder", 30))

    def lopande_dag(self, o: "Order") -> date | None:
        """Handelsdagen (på aktiens börs) då en löpande order ska fyllas."""
        if not o.fylls_fran:
            return None
        return fran_iso(o.fylls_fran).astimezone(TIDSZON[self.marknad(o.ticker)]).date()

    @property
    def minuter_fore(self) -> int:
        return int(self.parametrar["fyllning"]["minuter_fore"])

    @property
    def startkapital(self) -> Decimal:
        return D(self.parametrar["startkapital"])

    @property
    def universum(self) -> dict[str, dict]:
        return {a["ticker"]: a for a in self.parametrar["universum"]["aktier"]}

    @property
    def namn(self) -> str:
        return self.parametrar["namn"]

    @property
    def marknader(self) -> list[str]:
        return self.parametrar.get("marknader", ["STO"])

    @property
    def huvudmarknad(self) -> str:
        """Stockholm om ligan har den, annars den första. För visning och API:ets äldre fält."""
        return "STO" if "STO" in self.marknader else self.marknader[0]

    @property
    def marknader_visning(self) -> list[str]:
        return sorted(self.marknader, key=["STO", "OSL", "US"].index)

    def marknad(self, ticker: str) -> str:
        return self.universum[ticker].get("marknad", "STO")

    def valuta(self, ticker: str) -> str:
        return self.universum[ticker].get("valuta", "SEK")

    def forsta_ordertid(self):
        horisont = min(self.slut, self.start + timedelta(days=31))
        return min(Tillfalle.for_marknad(handelsdagar(self.start, horisont, m)[0], m).ordertid(self.minuter_fore)
                   for m in self.marknader)

    def sista_handelsdagen(self, dag: date, marknad: str) -> bool:
        return not self.oppen and not handelsdagar(dag + timedelta(days=1), self.slut, marknad)

    def slutfort(self) -> bool:
        """Sant när ligans sista fyllningstillfälle på varje marknad är fyllt. En öppen liga slutar aldrig."""
        return not self.oppen and all(
            Tillfalle.for_marknad(handelsdagar(self.start, self.slut, m)[-1], m).nyckel in self.fyllda
            for m in self.marknader)


@dataclass
class Stangning:
    nr: int
    tid: str
    sista_nr: int


@dataclass
class _Resultat:
    data: dict
    kassa: dict[str, Decimal]
    innehav: dict[str, dict[str, int]]
    orderstatus: dict[str, dict]


class Tillstand:
    def __init__(self) -> None:
        self.ligor: dict[str, Liga] = {}
        self.kurser: dict[date, dict[str, dict]] = {}
        self.kursmeta: dict[tuple[date, str], dict] = {}  # (datum, marknad) -> metadata
        self.stangningar: dict[str, Stangning] = {}
        self.stamplar: list[tuple[int, str]] = []  # (stämplad händelse, TSA:s tid)
        self.avvikelser: list[str] = []
        # (datum, marknad) -> ticker -> {epok: (pris, volym)}. Första värdet för en minut gäller.
        self.minutkurser: dict[tuple[str, str], dict[str, dict[int, tuple[str, int]]]] = {}
        self.nr = 0
        self.huvud_hash = "0" * 64
        self._universum_cache: dict[str, dict] = {}

    # ---------- inläsning ----------

    def tillampa(self, h: Handelse) -> None:
        if h.nr != self.nr + 1:
            raise ValueError(f"händelse {h.nr} kom i fel ordning (väntade {self.nr + 1})")
        metod = getattr(self, "_" + h.typ, None)
        if metod is not None and h.data is not None:
            metod(h, h.data)
        self.nr = h.nr
        self.huvud_hash = h.hash

    def _avvikelse(self, h: Handelse, text: str) -> None:
        self.avvikelser.append(f"händelse {h.nr} ({h.typ}): {text}")

    def _liga_skapad(self, h: Handelse, d: dict) -> None:
        if innehallshash(d["parametrar"]) != d["parametrar_hash"]:
            self._avvikelse(h, "parametrarnas hash stämmer inte")
        if d["liga_id"] in self.ligor:
            self._avvikelse(h, "ligan finns redan; parametrar kan inte ändras")
            return
        self.ligor[d["liga_id"]] = Liga(d["liga_id"], d["parametrar"], d["parametrar_hash"], h.nr, h.tid)

    def _medlem(self, h: Handelse, d: dict) -> None:
        liga = self.ligor.get(d["liga_id"])
        if liga is None:
            return self._avvikelse(h, "okänd liga")
        if d["godkant"] != liga.parametrar_hash:
            return self._avvikelse(h, "deltagaren godkände inte ligans parametrar")
        if not liga.oppen and fran_iso(h.tid) >= liga.forsta_ordertid():
            return self._avvikelse(h, "anslöt efter att ligan startat")
        if d["anvandare_id"] in liga.deltagare:
            return self._avvikelse(h, "redan med i ligan")
        liga.deltagare[d["anvandare_id"]] = Deltagare(d["anvandare_id"], liga.startkapital, {}, h.nr)

    def _order(self, h: Handelse, d: dict) -> None:
        liga = self.ligor.get(d["liga_id"])
        if liga is None or d["anvandare_id"] not in liga.deltagare:
            return self._avvikelse(h, "order från någon som inte är med i ligan")
        if d["ticker"] not in liga.universum or d["sida"] not in ("kop", "salj") or int(d["antal"]) < 1:
            return self._avvikelse(h, "ogiltig order")
        t = Tillfalle.fran_nyckel(d["tillfalle"])
        if t.marknad != liga.marknad(d["ticker"]):
            return self._avvikelse(h, "ordern hör till fel marknads tillfälle")
        if fran_iso(h.tid) >= t.ordertid(liga.minuter_fore):
            return self._avvikelse(h, "ordern lades efter ordertiden för sitt tillfälle")
        liga.ordrar[d["order_id"]] = Order(d["order_id"], h.nr, h.tid, d["liga_id"], d["anvandare_id"], d["ticker"],
                                           d["sida"], int(d["antal"]), d["tillfalle"], d.get("kanal", ""),
                                           d.get("ref", ""))

    def _order_lopande(self, h: Handelse, d: dict) -> None:
        liga = self.ligor.get(d["liga_id"])
        if liga is None or not liga.lopande or d["anvandare_id"] not in liga.deltagare:
            return self._avvikelse(h, "löpande order utanför en liga med löpande fyllning")
        antal = d.get("antal")
        if (d["ticker"] not in liga.universum or d["sida"] not in ("kop", "salj") or not isinstance(antal, int)
                or isinstance(antal, bool) or not 1 <= antal <= 10_000_000 or d["order_id"] in liga.ordrar):
            return self._avvikelse(h, "ogiltig order")
        liga.ordrar[d["order_id"]] = Order(d["order_id"], h.nr, h.tid, d["liga_id"], d["anvandare_id"], d["ticker"],
                                           d["sida"], antal, "", d.get("kanal", ""), d.get("ref", ""), lopande=True)

    def _order_forseglad(self, h: Handelse, d: dict) -> None:
        liga = self.ligor.get(d["liga_id"])
        if liga is None or d["anvandare_id"] not in liga.deltagare:
            return self._avvikelse(h, "förseglad order från någon som inte är med i ligan")
        if not forsegling.ORDER_ID.match(d["order_id"]) or d["order_id"] in liga.ordrar:
            return self._avvikelse(h, "ogiltigt eller upprepat order-id")
        t = Tillfalle.fran_nyckel(d["tillfalle"])
        ordertid = t.ordertid(liga.minuter_fore)
        if fran_iso(h.tid) >= ordertid:
            return self._avvikelse(h, "ordern lades efter ordertiden för sitt tillfälle")
        try:
            rubrik = forsegling.rubrik(d["chiffer"])
        except Exception:
            return self._avvikelse(h, "kryptotexten saknar giltig tlock-rubrik")
        runda = forsegling.runda_for_ordertid(ordertid)
        if d["runda"] != runda or rubrik != (runda, forsegling.KEDJA):
            return self._avvikelse(h, "ordern är inte förseglad till rundan direkt efter ordertiden")
        liga.ordrar[d["order_id"]] = Order(d["order_id"], h.nr, h.tid, d["liga_id"], d["anvandare_id"], "", "", 0,
                                           d["tillfalle"], d.get("kanal", ""), "", forseglad=True, runda=runda)

    def _order_oppnad(self, h: Handelse, d: dict) -> None:
        liga = self.ligor.get(d["liga_id"])
        o = liga.ordrar.get(d["order_id"]) if liga else None
        if o is None or not o.forseglad or o.oppnad:
            return self._avvikelse(h, "öppning av okänd eller redan öppnad förseglad order")
        if fran_iso(h.tid).timestamp() < forsegling.rundans_tid(o.runda):
            return self._avvikelse(h, "ordern öppnades före drand-rundan – omöjligt")
        o.oppnad = True
        fel = d.get("fel", "")
        if d.get("ok"):
            try:
                k = forsegling.tolka_klartext(d["klartext"])
                antal = k.get("antal")
                if (k.get("liga_id"), k.get("anvandare_id"), k.get("order_id")) != (liga.id, o.anvandare_id, o.order_id):
                    fel = "kryptotexten hör till en annan order"
                elif k.get("ticker") not in liga.universum:
                    fel = f"{k.get('ticker')} finns inte i ligans aktieurval"
                elif liga.marknad(k["ticker"]) != Tillfalle.fran_nyckel(o.tillfalle).marknad:
                    fel = "aktien handlas på en annan marknad än ordertiden gällde"
                elif k.get("sida") not in ("kop", "salj") or not isinstance(antal, int) or isinstance(antal, bool) or not 1 <= antal <= 10_000_000:
                    fel = "ogiltig sida eller antal"
                else:
                    o.ticker, o.sida, o.antal, o.ref = k["ticker"], k["sida"], antal, str(k.get("ref", ""))[:64]
                    return
            except (ValueError, TypeError, AttributeError):
                fel = "klartexten är inte giltig"
        o.status, o.kommentar = "avvisad", f"förseglad order kunde inte användas: {fel or 'kunde inte öppnas'}"

    def _order_makulerad(self, h: Handelse, d: dict) -> None:
        liga = self.ligor.get(d["liga_id"])
        o = liga.ordrar.get(d["order_id"]) if liga else None
        if o is None or o.anvandare_id != d["anvandare_id"]:
            return self._avvikelse(h, "makulering av okänd order")
        if o.status == "oppen" and o.makulerad_nr is None:
            o.makulerad_nr = h.nr

    def _overforing(self, h: Handelse, d: dict) -> None:
        liga = self.ligor.get(d["liga_id"])
        if liga is None or not liga.parametrar.get("overforingar"):
            return self._avvikelse(h, "ligan tillåter inte överföringar")
        if d["anvandare_id"] not in liga.deltagare or d["till"] not in liga.deltagare or d["till"] == d["anvandare_id"]:
            return self._avvikelse(h, "överföring mellan några som inte är med i ligan")
        try:
            belopp = D(d["belopp"])
        except (ArithmeticError, TypeError, ValueError):
            return self._avvikelse(h, "ogiltigt belopp")
        if not belopp.is_finite() or belopp <= 0 or belopp != kr(belopp) or d["overforing_id"] in liga.overforingar:
            return self._avvikelse(h, "ogiltigt belopp eller upprepat id")
        t = Tillfalle.fran_nyckel(d["tillfalle"])
        if t.marknad not in liga.marknader:
            return self._avvikelse(h, "okänt tillfälle")
        if fran_iso(h.tid) >= t.ordertid(liga.minuter_fore):
            return self._avvikelse(h, "överföringen lades efter ordertiden för sitt tillfälle")
        liga.overforingar[d["overforing_id"]] = Overforing(d["overforing_id"], h.nr, h.tid, d["anvandare_id"],
                                                           d["till"], belopp, d["tillfalle"])

    def _ordertid_stangd(self, h: Handelse, d: dict) -> None:
        if d["tillfalle"] in self.stangningar:
            return self._avvikelse(h, "tillfället stängdes redan")
        if d["sista_nr"] != h.nr - 1:
            self._avvikelse(h, "sista_nr ska vara händelsen före stängningen")
        self.stangningar[d["tillfalle"]] = Stangning(h.nr, h.tid, d["sista_nr"])

    def _tidsstampel(self, h: Handelse, d: dict) -> None:
        self.stamplar.append((int(d["handelse"]), d["tid"]))
        bevis = fran_iso(d["tid"])
        for liga in self.ligor.values():
            if not liga.lopande:
                continue
            for o in liga.ordrar.values():
                if o.lopande and o.fylls_fran is None and o.nr <= int(d["handelse"]):
                    t = lopande_fyllningstid(max(bevis, fran_iso(o.tid)), liga.marknad(o.ticker), liga.min_sekunder)
                    o.fylls_fran = iso(t)

    def _minutkurser(self, h: Handelse, d: dict) -> None:
        lagrad = self.minutkurser.setdefault((d["datum"], d["marknad"]), {})
        for ticker, staplar in (d.get("kurser") or {}).items():
            t = lagrad.setdefault(ticker, {})
            for epok, pris, volym in staplar:
                t.setdefault(int(epok), (str(pris), int(volym)))
        for liga in self.ligor.values():
            if liga.lopande and d["marknad"] in liga.marknader:
                self._fyll_lopande(liga, d["datum"], d["marknad"])

    def _vantande_lopande(self, liga: Liga, marknad: str, till: date) -> list[Order]:
        return [o for o in liga.ordrar.values() if o.lopande and o.status == "oppen" and o.fylls_fran
                and liga.marknad(o.ticker) == marknad and liga.lopande_dag(o) <= till]

    def _fyll_lopande(self, liga: Liga, datum: str, marknad: str) -> None:
        """Fyll löpande order vars fyllningsminut finns i minutdatan: första avslutet från och med
        fyllningstiden. Säljorder före köp när flera har samma fyllningstid."""
        staplar = self.minutkurser.get((datum, marknad), {})
        dag = date.fromisoformat(datum)
        kassa = {a: dl.kassa for a, dl in liga.deltagare.items()}
        innehav = {a: dict(dl.innehav) for a, dl in liga.deltagare.items()}
        aktuella = [o for o in self._vantande_lopande(liga, marknad, dag) if liga.lopande_dag(o) == dag]
        for o in sorted(aktuella, key=lambda o: (o.fylls_fran, o.sida != "salj", o.nr)):
            fran = int(fran_iso(o.fylls_fran).timestamp())
            avslut = next(((e, p) for e, (p, v) in sorted(staplar.get(o.ticker, {}).items()) if e >= fran and v > 0),
                          None)
            if avslut is None:
                continue
            valuta = liga.valuta(o.ticker)
            if valuta == "SEK":
                vk = D(1)
            else:
                x = next((p for e, (p, _) in sorted(staplar.get(f"_FX_{valuta}", {}).items()) if e >= fran), None)
                if x is None:
                    continue
                vk = D(x)
            rad, status = self._affar(liga, o, D(avslut[1]), vk, dag, kassa, innehav)
            rad.update(lopande=True, tid=iso(datetime.fromtimestamp(avslut[0], timezone.utc)))
            liga.affarer.append(dict(rad, datum=datum))
            for k, v in status.items():
                setattr(o, k, v)
        for a, dl in liga.deltagare.items():
            dl.kassa, dl.innehav = kassa[a], innehav[a]

    def _kurser(self, h: Handelse, d: dict) -> None:
        dag = date.fromisoformat(d["datum"])
        nyckel = (dag, d.get("marknad", "STO"))
        if nyckel in self.kursmeta:
            return self._avvikelse(h, "kurser för dagen och marknaden finns redan")
        self.kurser.setdefault(dag, {}).update(d.get("kurser", {}))
        self.kursmeta[nyckel] = {k: v for k, v in d.items() if k != "kurser"}

    def _fyllning(self, h: Handelse, d: dict) -> None:
        liga = self.ligor.get(d["liga_id"])
        if liga is None:
            return self._avvikelse(h, "okänd liga")
        t = Tillfalle.fran_nyckel(d["tillfalle"])
        if t.nyckel in liga.fyllda:
            return self._avvikelse(h, "tillfället är redan fyllt")
        try:
            res = self.berakna_fyllning(liga, t)
        except KeyError as e:
            return self._avvikelse(h, f"kan inte räknas om: saknar {e}")
        if kanonisk(res.data) != kanonisk(d):
            self._avvikelse(h, "serverns resultat skiljer sig från omräkningen; omräkningen gäller")
        self._genomfor(liga, res, h.nr)

    # ---------- beräkning ----------

    def kurs(self, ticker: str, dag: date) -> Decimal | None:
        """Senast kända stängningskurs till och med dag."""
        for d in sorted((x for x in self.kurser if x <= dag), reverse=True):
            k = self.kurser[d].get(ticker)
            if k:
                return D(k["stangning"])
        return None

    def valutakurs(self, valuta: str, dag: date) -> Decimal | None:
        """Senast registrerade kurs (SEK per enhet) till och med dag."""
        if valuta == "SEK":
            return D(1)
        for (d, _), meta in sorted(self.kursmeta.items(), key=lambda x: x[0][0], reverse=True):
            if d <= dag and valuta in (meta.get("valutor") or {}):
                return D(meta["valutor"][valuta])
        return None

    def spread_bps(self, liga: Liga, ticker: str, dag: date) -> Decimal:
        """Modellerad spread ur median av daglig omsättning (i SEK) före dagen, känd före ordertiden."""
        k = liga.parametrar["kostnader"]
        n = int(k["omsattning_dagar"])
        dagar = [x for x in sorted(self.kurser) if x < dag and ticker in self.kurser[x]][-n:]
        if len(dagar) < int(k["min_dagar_historik"]):
            return D(k["spread_utan_historik_bps"])
        fx = self.valutakurs(liga.valuta(ticker), dag - timedelta(days=1)) or D(1)
        oms = fx * statistics.median(D(self.kurser[x][ticker]["stangning"]) * int(self.kurser[x][ticker]["volym"])
                                     for x in dagar)
        for grans, bps in k["spread_nivaer"]:
            if oms >= D(grans):
                return D(bps)
        return D(k["spread_nivaer"][-1][1])

    def giltighet(self, liga: Liga, t: Tillfalle) -> tuple[bool, str]:
        st = self.stangningar.get(t.nyckel)
        if st is None:
            return False, "ordertiden stängdes aldrig (servern var nere?)"
        if fran_iso(st.tid) < t.ordertid(liga.minuter_fore):
            return False, "ordertiden stängdes för tidigt"
        meta = self.kursmeta[(t.datum, t.marknad)]
        handelns_slut = fran_iso(meta["handelns_slut"]) if meta.get("handelns_slut") else t.stangning()
        if liga.parametrar.get("krav_tidsstampel", True):
            tider = [fran_iso(tid) for hnr, tid in self.stamplar if hnr >= st.nr]
            if not tider:
                return False, "ingen extern tidsstämpel på ordertidens stängning"
            bevis = min(tider)
        else:
            bevis = fran_iso(st.tid)
        if bevis >= handelns_slut:
            return False, "stängningen bevisades först efter handelns slut"
        if meta.get("senast_handlad") and fran_iso(meta["senast_handlad"]) <= bevis:
            return False, "kurserna var kända redan när ordertiden stängdes"
        return True, ""

    def berakna_fyllning(self, liga: Liga, t: Tillfalle) -> _Resultat:
        p = liga.parametrar
        dag = t.datum
        marknad = t.marknad
        meta = self.kursmeta[(dag, marknad)]
        kurser = self.kurser.get(dag, {})
        deltagare = sorted(liga.deltagare)
        kassa = {a: liga.deltagare[a].kassa for a in deltagare}
        innehav = {a: dict(liga.deltagare[a].innehav) for a in deltagare}
        data: dict = {"liga_id": liga.id, "datum": dag.isoformat(), "tillfalle": t.nyckel, "giltig": False,
                      "orsak": "", "bolagshandelser": [], "ranta": {}, "affarer": [], "kvar": [], "varden": {}}
        status: dict[str, dict] = {}
        oppna = sorted((o for o in liga.ordrar.values() if o.status == "oppen" and not o.lopande
                        and Tillfalle.fran_nyckel(o.tillfalle).typ == t.typ), key=lambda o: o.nr)
        sista_dagen = liga.sista_handelsdagen(dag, marknad)
        valutor = {v: D(x) for v, x in (meta.get("valutor") or {}).items()}

        def fx(ticker: str) -> Decimal | None:
            v = liga.valuta(ticker)
            return D(1) if v == "SEK" else valutor.get(v) or self.valutakurs(v, dag)

        if meta.get("ingen_handel"):
            data["orsak"] = "ingen handel denna dag"
            for o in oppna:
                if o.makulerad_nr is not None:
                    status[o.order_id] = {"status": "makulerad"}
                elif sista_dagen:
                    status[o.order_id] = {"status": "utgangen", "kommentar": "ligan har slutat"}
                else:
                    data["kvar"].append(o.order_id)
            return _Resultat(data, kassa, innehav, status)

        # Bolagshändelser på ex-dagen, på innehavet vid dagens början: löpande affärer samma dag
        # (till priser efter splitten respektive utan utdelning) räknas bort och läggs tillbaka.
        idag: dict[str, dict[str, int]] = {}
        for r in liga.affarer:
            if r.get("lopande") and r["datum"] == dag.isoformat() and r["antal"]:
                n_ = idag.setdefault(r["anvandare_id"], {})
                n_[r["ticker"]] = n_.get(r["ticker"], 0) + (r["antal"] if r["sida"] == "kop" else -r["antal"])
        for ticker, (taljare, namnare) in sorted(meta.get("splittar", {}).items()):
            for a in deltagare:
                netto = idag.get(a, {}).get(ticker, 0)
                q = innehav[a].get(ticker, 0) - netto
                if q and kurser.get(ticker) and fx(ticker):
                    ny, rest = divmod(q * taljare, namnare)
                    kontant = kr(D(rest) / D(namnare) * D(kurser[ticker]["stangning"]) * fx(ticker))
                    innehav[a][ticker] = ny + netto
                    kassa[a] += kontant
                    data["bolagshandelser"].append({"anvandare_id": a, "ticker": ticker, "typ": "split",
                                                    "fore": q, "efter": ny, "kontant": s(kontant)})
        for ticker, belopp in sorted(meta.get("utdelningar", {}).items()):
            for a in deltagare:
                q = innehav[a].get(ticker, 0) - idag.get(a, {}).get(ticker, 0)
                if q and fx(ticker):
                    u = kr(q * D(belopp) * fx(ticker))
                    kassa[a] += u
                    data["bolagshandelser"].append({"anvandare_id": a, "ticker": ticker, "typ": "utdelning",
                                                    "antal": q, "per_aktie": belopp, "belopp": s(u)})

        # Ränta på kassan en gång per handelsdag, vid dagens första tillfälle (samma ränta som den
        # riskfria i Sharpe).
        if dag.isoformat() not in liga.ranta_dagar:
            data["dagens_ranta"] = True
            faktor = D(p["kassaranta_dag"])
            for a in deltagare:
                r = kr(kassa[a] * faktor)
                if r:
                    kassa[a] += r
                    data["ranta"][a] = s(r)

        # Avnoteringar: innehavet blir kassa till sista kursen, före dagens affärer.
        nya = self._avnoterade(liga, marknad, dag)
        for ticker, senast in nya:
            for a in deltagare:
                q = innehav[a].get(ticker, 0)
                if q and senast is not None and fx(ticker):
                    belopp = kr(q * senast * fx(ticker))
                    kassa[a] += belopp
                    del innehav[a][ticker]
                    data["bolagshandelser"].append({"anvandare_id": a, "ticker": ticker, "typ": "avnotering",
                                                    "antal": q, "kurs": s(senast), "belopp": s(belopp)})
        if nya:
            data["avnoteringar"] = [ticker for ticker, _ in nya]
        avnoterade = liga.avnoterade | {ticker for ticker, _ in nya}

        giltig, orsak = self.giltighet(liga, t)
        data["giltig"], data["orsak"] = giltig, orsak

        if giltig:
            st = self.stangningar[t.nyckel]
            # Överföringar som lades före ordertiden, före dagens affärer. En överföring som inte kunde
            # genomföras vid sitt tillfälle (ogiltigt tillfälle) tas med vid nästa, oavsett marknad.
            flyttade = []
            for o in sorted(liga.overforingar.values(), key=lambda o: o.nr):
                if (o.status != "vantar" or o.nr > st.sista_nr
                        or Tillfalle.fran_nyckel(o.tillfalle).stangning() > t.stangning()):
                    continue
                ok = kassa[o.fran] >= o.belopp
                if ok:
                    kassa[o.fran] -= o.belopp
                    kassa[o.till] += o.belopp
                flyttade.append({"overforing_id": o.overforing_id, "fran": o.fran, "till": o.till,
                                 "belopp": s(o.belopp), "status": "genomford" if ok else "avvisad",
                                 "kommentar": "" if ok else "otillräcklig kassa"})
            if flyttade:
                data["overforingar"] = flyttade
            aktuella = [o for o in oppna if o.nr <= st.sista_nr and o.tillfalle <= t.nyckel
                        and (not o.forseglad or o.oppnad)
                        and (o.makulerad_nr is None or o.makulerad_nr > st.sista_nr)]
        else:
            aktuella = []
        for o in [o for o in aktuella if o.ticker in avnoterade]:
            aktuella.remove(o)
            status[o.order_id] = {"status": "avvisad", "kommentar": "aktien är avnoterad"}
        aktuella_id = {o.order_id for o in aktuella}
        # Säljorder först, så att köp kan använda frigjord kassa. Inom sidan i kedjeordning.
        for o in sorted(aktuella, key=lambda o: (o.sida != "salj", o.nr)):
            kurs = kurser.get(o.ticker)
            valutakurs = fx(o.ticker)
            if not kurs or not valutakurs:
                aktuella_id.discard(o.order_id)
                continue
            rad, status[o.order_id] = self._affar(liga, o, D(kurs["stangning"]), valutakurs, dag, kassa, innehav)
            data["affarer"].append(rad)

        # Löpande order som inte fick något avslut under dagen fylls till stängningskursen, som alltid
        # ligger efter fyllningstiden. Gäller oavsett tillfällets giltighet (ordern bevisades i förväg).
        if liga.lopande:
            for o in sorted(self._vantande_lopande(liga, marknad, dag), key=lambda o: (o.fylls_fran, o.sida != "salj", o.nr)):
                if o.ticker in avnoterade:
                    status[o.order_id] = {"status": "avvisad", "kommentar": "aktien är avnoterad"}
                    continue
                kurs = kurser.get(o.ticker)
                valutakurs = fx(o.ticker)
                if not kurs or not valutakurs:
                    continue
                rad, status[o.order_id] = self._affar(liga, o, D(kurs["stangning"]), valutakurs, dag, kassa, innehav)
                rad["lopande"] = True
                data["affarer"].append(rad)

        for o in oppna:
            if o.order_id in status:
                continue
            if o.makulerad_nr is not None and (not giltig or o.order_id not in aktuella_id):
                status[o.order_id] = {"status": "makulerad"}
            elif sista_dagen:
                status[o.order_id] = {"status": "utgangen", "kommentar": "ligan har slutat"}
            else:
                data["kvar"].append(o.order_id)

        for a in deltagare:
            varde = kassa[a]
            for ticker, q in innehav[a].items():
                k_ = self.kurs(ticker, dag)
                f_ = fx(ticker)
                if k_ is not None and f_ is not None:
                    varde += q * k_ * f_
            data["varden"][a] = {"kassa": s(kassa[a]), "totalt": s(kr(varde))}
        return _Resultat(data, kassa, innehav, status)

    def _avnoterade(self, liga: Liga, marknad: str, dag: date) -> list[tuple[str, Decimal | None]]:
        """Aktier på marknaden som saknar kurs de N senaste handelsdagarna (med kurser) till och med dag,
        och deras sista kända kurs. Bara ligor med parametern avnotering_dagar. Bara ligans egna dagar
        räknas: historiken före start (för spreadmodellen) kan ha luckor av tillfälliga fel hos källan."""
        n = liga.parametrar.get("avnotering_dagar")
        if not n:
            return []
        dagar = sorted(d for (d, m), meta in self.kursmeta.items()
                       if m == marknad and liga.start <= d <= dag and not meta.get("ingen_handel"))[-int(n):]
        if len(dagar) < int(n):
            return []
        ut = []
        for ticker, a in sorted(liga.universum.items()):
            if a.get("marknad", "STO") != marknad or ticker in liga.avnoterade:
                continue
            if any(ticker in self.kurser.get(d, {}) for d in dagar):
                continue
            ut.append((ticker, self.kurs(ticker, dag)))
        return ut

    def _affar(self, liga: Liga, o: Order, stang: Decimal, valutakurs: Decimal, dag: date,
               kassa: dict[str, Decimal], innehav: dict[str, dict[str, int]]) -> tuple[dict, dict]:
        """En affär till kursen `stang` (aktiens valuta) med modellerad slippage, courtage och växling.
        Ändrar kassa och innehav. Svarar med affärsraden och orderns nya status."""
        k = liga.parametrar["kostnader"]
        bps, minimum = D(k["courtage_bps"]), D(k["courtage_min_kr"])
        vbps = D(k.get("vaxling_bps", "0"))

        def courtage(belopp: Decimal) -> Decimal:
            return max(minimum, kr(belopp * bps / TIOTUSEN)) if belopp > 0 else D(0)

        a = o.anvandare_id
        utlandsk = liga.valuta(o.ticker) != "SEK"
        halv = self.spread_bps(liga, o.ticker, dag) / 2
        rad = {"order_id": o.order_id, "anvandare_id": a, "ticker": o.ticker, "sida": o.sida,
               "begart": o.antal, "stangning": s(stang), "slippage_bps": s(halv)}

        def kostnad(q: int, px: Decimal) -> tuple[Decimal, Decimal, Decimal, Decimal]:
            lokal = kr(q * px)
            belopp = kr(lokal * valutakurs) if utlandsk else lokal
            vx = kr(belopp * vbps / TIOTUSEN) if utlandsk and belopp > 0 else D(0)
            return lokal, belopp, vx, courtage(belopp)

        if o.sida == "salj":
            q = min(o.antal, innehav[a].get(o.ticker, 0))
            px = pris(stang * (1 - halv / TIOTUSEN))
            lokal, belopp, vx, c = kostnad(q, px)
            if q:
                innehav[a][o.ticker] -= q
                if innehav[a][o.ticker] == 0:
                    del innehav[a][o.ticker]
                kassa[a] += belopp - vx - c
        else:
            px = pris(stang * (1 + halv / TIOTUSEN))
            per_aktie = px * valutakurs * (1 + (bps + (vbps if utlandsk else 0)) / TIOTUSEN)
            q = int((kassa[a] / per_aktie).to_integral_value(ROUND_FLOOR)) if per_aktie > 0 else 0
            q = max(0, min(o.antal, q))
            while q > 0 and sum(kostnad(q, px)[1:]) > kassa[a]:
                q -= 1
            lokal, belopp, vx, c = kostnad(q, px)
            if q:
                innehav[a][o.ticker] = innehav[a].get(o.ticker, 0) + q
                kassa[a] -= belopp + vx + c
        if utlandsk:
            rad.update({"valuta": liga.valuta(o.ticker), "valutakurs": s(valutakurs), "belopp_lokal": s(lokal),
                        "vaxling": s(vx)})
        if q == 0:
            st_ = "avvisad"
            kom = "inget innehav att sälja" if o.sida == "salj" else "otillräcklig kassa"
        elif q < o.antal:
            st_ = "delvis"
            kom = "mindre innehav än begärt" if o.sida == "salj" else "kassan räckte till en del"
        else:
            st_, kom = "fylld", ""
        rad.update({"antal": q, "pris": s(px), "belopp": s(belopp), "courtage": s(c), "status": st_,
                    "kommentar": kom})
        return rad, {"status": st_, "fylld_antal": q, "pris": s(px), "belopp": s(belopp),
                     "courtage": s(c + vx), "kommentar": kom, "fylld_datum": dag.isoformat()}

    def _genomfor(self, liga: Liga, res: _Resultat, nr: int) -> None:
        for a, dl in liga.deltagare.items():
            dl.kassa = res.kassa[a]
            dl.innehav = res.innehav[a]
        for oid, upd in res.orderstatus.items():
            o = liga.ordrar[oid]
            for k, v in upd.items():
                setattr(o, k, v)
        for f in res.data.get("overforingar", []):
            o = liga.overforingar[f["overforing_id"]]
            o.status, o.kommentar, o.datum = f["status"], f["kommentar"], res.data["datum"]
            if f["status"] == "genomford":
                flode = liga.floden.setdefault(res.data["datum"], {})
                flode[o.fran] = flode.get(o.fran, D(0)) - o.belopp
                flode[o.till] = flode.get(o.till, D(0)) + o.belopp
        liga.fyllda[res.data["tillfalle"]] = nr
        if res.data.get("dagens_ranta"):
            liga.ranta_dagar.add(res.data["datum"])
        liga.affarer.extend(dict(r, datum=res.data["datum"]) for r in res.data["affarer"])
        liga.bolagshandelser.extend(dict(b, datum=res.data["datum"]) for b in res.data["bolagshandelser"])
        liga.avnoterade.update(res.data.get("avnoteringar", []))
        for a, r in res.data["ranta"].items():
            liga.ranta[a] = liga.ranta.get(a, D(0)) + D(r)
        if res.data["varden"]:
            # Ett värde per dag: dagens sista tillfälle (USA stänger efter Stockholm) ersätter det första.
            if liga.varden and liga.varden[-1][0] == res.data["datum"]:
                liga.varden.pop()
            liga.varden.append((res.data["datum"],
                                {a: D(v["totalt"]) for a, v in res.data["varden"].items()},
                                {a: D(v["kassa"]) for a, v in res.data["varden"].items()}))
        liga.senaste_fyllning_nr = nr


def bygg(handelser) -> Tillstand:
    t = Tillstand()
    for h in handelser:
        t.tillampa(h)
    return t
