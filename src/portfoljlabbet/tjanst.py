"""Tjänstelagret: allt som skriver till kedjan går härigenom.

Det finns medvetet ingen funktion som ändrar en ligas parametrar, en order, en
kassa eller ett innehav. Det enda som ändrar en portfölj är `fyllning`, och den
räknas fram av motorn ur reglerna.
"""

from __future__ import annotations

import hashlib
import re
import secrets
import threading
import tomllib
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

from argon2 import PasswordHasher
from argon2.exceptions import VerificationError

from portfoljlabbet import Fel, db as dbmod, forsegling, kalender, kedja, universum
from portfoljlabbet.config import Konfig, konfig as las_konfig
from portfoljlabbet.kalender import Tillfalle
from portfoljlabbet.kedja import Handelse
from portfoljlabbet.kurser import Kurskalla, kalla as valj_kalla
from portfoljlabbet.motor import Liga, Tillstand
from portfoljlabbet.tid import STOCKHOLM, fran_iso, iso, nu

HISTORIKDAGAR = 25
MAX_ANTAL = 10_000_000
SMEKNAMN = re.compile(r"^[A-Za-z0-9åäöÅÄÖ_\-]{2,20}$")
MAX_LOSENORD = 256
_ph = PasswordHasher()
# Argon2 tar 64 MB minne per beräkning. Högst två åt gången, så att en våg av
# inloggningsförsök inte kan tömma serverns minne.
_argon = threading.BoundedSemaphore(2)


def _hasha(losenord: str) -> str:
    with _argon:
        return _ph.hash(losenord)


def _kontrollera_losenord(losenord: str) -> None:
    if len(losenord) < 10:
        raise Fel("Lösenordet ska vara minst 10 tecken.")
    if len(losenord) > MAX_LOSENORD:
        raise Fel(f"Lösenordet får vara högst {MAX_LOSENORD} tecken.")


def _h(s: str) -> str:
    return hashlib.sha256(s.encode()).hexdigest()


def standardparametrar() -> dict:
    return {
        "valuta": "SEK",
        "riskfri_ranta_ar": "0",
        "min_investeringsgrad": "0.5",
        "min_dagar_for_rankning": 20,
        "krav_tidsstampel": True,
        "fyllning": {"typ": "stangning", "minuter_fore": 15},
        "kostnader": {
            "courtage_bps": "5",
            "vaxling_bps": "25",
            "courtage_min_kr": "0",
            "slippage": "halv_spread",
            "spread_nivaer": [["500000000", "5"], ["100000000", "8"], ["25000000", "14"], ["5000000", "25"],
                              ["0", "50"]],
            "omsattning_dagar": 20,
            "min_dagar_historik": 5,
            "spread_utan_historik_bps": "50",
        },
        "order": {"max_oppna_per_deltagare": 2000, "hela_aktier": True, "blankning": False},
        "overforingar": False,
        # Aktie utan kurs så här många handelsdagar i följd räknas som avnoterad och blir kassa.
        "avnotering_dagar": 10,
        # Huvudlistan: "sharpe" eller "avkastning" (den andra visas som extra lista).
        "rankning": "sharpe",
    }


def _sla_ihop(bas: dict, over: dict) -> dict:
    ut = dict(bas)
    for k, v in over.items():
        ut[k] = _sla_ihop(bas[k], v) if isinstance(v, dict) and isinstance(bas.get(k), dict) else v
    return ut


def bygg_parametrar(fil: dict, idag: date) -> dict:
    p = _sla_ihop(standardparametrar(), fil)
    for nyckel in ("namn", "start", "startkapital", "universum"):
        if nyckel not in p:
            raise Fel(f"Ligafilen saknar {nyckel}")
    # Utan slut är ligan öppen: den pågår tills vidare och nya deltagare kan gå med när som helst.
    start = date.fromisoformat(p["start"])
    if not any(kalender.handelsdag(start, m) for m in kalender.TYP):
        raise Fel(f"Startdagen {start} är ingen handelsdag.")
    if "slut" in p and date.fromisoformat(p["slut"]) <= start:
        raise Fel("Slutdagen måste vara efter startdagen.")
    if not isinstance(p["overforingar"], bool):
        raise Fel("overforingar ska vara true eller false.")
    if p["rankning"] not in ("sharpe", "avkastning"):
        raise Fel("rankning ska vara sharpe eller avkastning.")
    if not isinstance(p["avnotering_dagar"], int) or not 3 <= p["avnotering_dagar"] <= 60:
        raise Fel("avnotering_dagar ska vara ett heltal mellan 3 och 60.")
    if start < idag:
        raise Fel("Startdagen har redan passerat.")
    if Decimal(p["startkapital"]) <= 0:
        raise Fel("Startkapitalet måste vara positivt.")
    k = p["kostnader"]
    if Decimal(k["courtage_bps"]) < 0 or Decimal(k["courtage_min_kr"]) < 0:
        raise Fel("Kostnaderna får inte vara negativa.")
    if k["slippage"] != "halv_spread":
        raise Fel("Okänd slippagemodell.")
    granser = [Decimal(g) for g, _ in k["spread_nivaer"]]
    if granser != sorted(granser, reverse=True) or granser[-1] != 0:
        raise Fel("spread_nivaer ska ha fallande omsättningsgränser och sluta med 0.")
    if p["fyllning"].get("typ") not in ("stangning", "lopande") or not 0 < int(p["fyllning"]["minuter_fore"]) <= 240:
        raise Fel("Fyllningen ska vara typ stangning eller lopande, med minuter_fore mellan 1 och 240.")
    if p["fyllning"]["typ"] == "lopande":
        # Löpande: första avslutet i första hela minuten minst min_sekunder efter ordertidsstämpeln.
        p["fyllning"].setdefault("min_sekunder", 30)
        if not 10 <= int(p["fyllning"]["min_sekunder"]) <= 3600:
            raise Fel("min_sekunder ska vara mellan 10 och 3600.")
    if p["order"].get("blankning") or not p["order"].get("hela_aktier", True):
        raise Fel("Blankning och delar av aktier finns inte ännu.")
    r = Decimal(p["riskfri_ranta_ar"])
    # Räntan per handelsdag, låst med tolv decimaler så att alla räknar likadant.
    p["kassaranta_dag"] = format((Decimal(1) + r) ** (Decimal(1) / Decimal(252)) - 1, "f")[:14] if r else "0"
    if isinstance(p["universum"], (str, list)):
        namnen = [p["universum"]] if isinstance(p["universum"], str) else p["universum"]
        aktier = [{k_: a[k_] for k_ in ("ticker", "yahoo", "namn", "isin", "marknad", "valuta")}
                  for n in namnen for a in universum.ladda(n)]
        p["universum"] = {"namn": " + ".join(namnen), "aktier": aktier}
    for a in p["universum"]["aktier"]:
        a.setdefault("marknad", "STO")
        a.setdefault("valuta", "SEK")
    tickers = [a["ticker"] for a in p["universum"]["aktier"]]
    if len(tickers) != len(set(tickers)):
        raise Fel("Samma kortnamn finns på två marknader i urvalet.")
    marknader = sorted({a["marknad"] for a in p["universum"]["aktier"]})
    if any(m not in kalender.TYP for m in marknader):
        raise Fel("Okänd marknad i urvalet.")
    p["marknader"] = marknader
    if any(a["valuta"] != "SEK" for a in p["universum"]["aktier"]) and "vaxling_bps" not in k:
        raise Fel("Urvalet har aktier i annan valuta: ange kostnader.vaxling_bps.")
    return p


@dataclass
class Kvitto:
    order_id: str
    nr: int
    tid: str
    hash: str
    innehall: str
    data: dict

    def som_dict(self) -> dict:
        return self.__dict__.copy()


class Labb:
    def __init__(self, konfig: Konfig | None = None, kalla: Kurskalla | None = None):
        self.konfig = konfig or las_konfig()
        self.konfig.skapa_kataloger()
        self.db = dbmod.oppna(self.konfig.databas)
        self._kalla = kalla
        self._las = threading.RLock()
        self._tillstand = Tillstand()
        self._inloggningsfel: dict[str, list[datetime]] = {}

    @property
    def kalla(self) -> Kurskalla:
        if self._kalla is None:
            self._kalla = valj_kalla(self.konfig.kurskalla)
        return self._kalla

    # ---------- kedjan ----------

    def tillstand(self) -> Tillstand:
        with self._las:
            for h in kedja.alla(self.db, self._tillstand.nr):
                self._tillstand.tillampa(h)
            return self._tillstand

    def logga(self, typ: str, data: dict) -> Handelse:
        with self._las:
            h = kedja.logga(self.db, typ, data)
            self.tillstand()
            return h

    def arkivera(self, innehall: bytes, typ: str) -> tuple[str, str]:
        sha = hashlib.sha256(innehall).hexdigest()
        rel = f"{sha[:2]}/{sha}.{typ}"
        fil = self.konfig.arkiv / rel
        if not fil.exists():
            fil.parent.mkdir(parents=True, exist_ok=True)
            fil.write_bytes(innehall)
            fil.chmod(0o444)
        return sha, rel

    def stampla(self) -> Handelse | None:
        """Tidsstämpla kedjans huvud hos första TSA som svarar. Loggar `tidsstampel`."""
        from portfoljlabbet import stampel

        if not self.konfig.tsa:
            return None
        h = kedja.huvud(self.db)
        if h is None or h.typ == "tidsstampel":
            return None
        fel = []
        for url in self.konfig.tsa:
            try:
                der, info = stampel.hamta(url, h.hash)
            except Fel as e:
                fel.append(str(e))
                continue
            fil = f"{h.nr:07d}-{h.hash[:16]}.tsr"
            (self.konfig.stamplar / fil).write_bytes(der)
            return self.logga("tidsstampel", {"handelse": h.nr, "hash": h.hash, "tsa": url, "tsa_namn": info.tsa_namn,
                                              "tid": info.tid, "serienummer": str(info.serienummer), "fil": fil})
        raise Fel("Ingen tidsstämplingstjänst svarade: " + "; ".join(fel))

    # ---------- konton ----------

    def skapa_anvandare(self, smeknamn: str, losenord: str, admin: bool = False) -> str:
        if not SMEKNAMN.match(smeknamn):
            raise Fel("Smeknamnet ska vara 2–20 tecken: bokstäver, siffror, - och _.")
        _kontrollera_losenord(losenord)
        if self.db.execute("SELECT 1 FROM anvandare WHERE smeknamn = ?", (smeknamn,)).fetchone():
            raise Fel("Smeknamnet är upptaget.")
        aid = "u_" + secrets.token_hex(8)
        self.db.execute("INSERT INTO anvandare (id, smeknamn, losenord, admin, skapad) VALUES (?, ?, ?, ?, ?)",
                        (aid, smeknamn, _hasha(losenord), int(admin), iso(nu())))
        return aid

    def logga_in(self, smeknamn: str, losenord: str) -> str:
        r = self.db.execute("SELECT * FROM anvandare WHERE smeknamn = ? AND borttagen IS NULL", (smeknamn,)).fetchone()
        if r is None or len(losenord) > MAX_LOSENORD:
            raise Fel("Fel smeknamn eller lösenord.")
        # Spärren gäller kontot (bara befintliga konton räknas, så listan kan inte växa obegränsat).
        nyckel = r["id"]
        nar = nu()
        fel = [t for t in self._inloggningsfel.get(nyckel, []) if nar - t < timedelta(minutes=15)]
        if len(fel) >= 10:
            raise Fel("För många misslyckade försök. Vänta en kvart.")
        try:
            with _argon:
                _ph.verify(r["losenord"], losenord)
        except VerificationError:
            fel.append(nar)
            self._inloggningsfel[nyckel] = fel
            raise Fel("Fel smeknamn eller lösenord.") from None
        self._inloggningsfel.pop(nyckel, None)
        return r["id"]

    def ny_session(self, anvandare_id: str) -> tuple[str, str]:
        token, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(24)
        t = iso(nu())
        self.db.execute("INSERT INTO session VALUES (?, ?, ?, ?, ?)", (_h(token), anvandare_id, csrf, t, t))
        return token, csrf

    def session(self, token: str | None):
        if not token:
            return None
        r = self.db.execute("SELECT s.*, a.smeknamn, a.admin FROM session s JOIN anvandare a ON a.id = s.anvandare_id "
                            "WHERE s.token_hash = ? AND a.borttagen IS NULL", (_h(token),)).fetchone()
        if r is None or nu() - fran_iso(r["senast"]) > timedelta(days=30):
            return None
        return r

    def avsluta_session(self, token: str) -> None:
        self.db.execute("DELETE FROM session WHERE token_hash = ?", (_h(token),))

    def byt_losenord(self, anvandare_id: str, nytt: str) -> None:
        _kontrollera_losenord(nytt)
        self.db.execute("UPDATE anvandare SET losenord = ? WHERE id = ?", (_hasha(nytt), anvandare_id))
        self.db.execute("DELETE FROM session WHERE anvandare_id = ?", (anvandare_id,))

    def ny_api_nyckel(self, anvandare_id: str, namn: str) -> str:
        nyckel = "lab_" + secrets.token_urlsafe(32)
        self.db.execute("INSERT INTO api_nyckel (anvandare_id, hash, prefix, namn, skapad) VALUES (?, ?, ?, ?, ?)",
                        (anvandare_id, _h(nyckel), nyckel[:10], namn[:40] or "nyckel", iso(nu())))
        return nyckel

    def api_anvandare(self, nyckel: str) -> str | None:
        r = self.db.execute("SELECT k.id, k.anvandare_id FROM api_nyckel k JOIN anvandare a ON a.id = k.anvandare_id "
                            "WHERE k.hash = ? AND k.aterkallad IS NULL AND a.borttagen IS NULL",
                            (_h(nyckel),)).fetchone()
        if r is None:
            return None
        self.db.execute("UPDATE api_nyckel SET senast_anvand = ? WHERE id = ?", (iso(nu())[:10], r["id"]))
        return r["anvandare_id"]

    def aterkalla_api_nyckel(self, anvandare_id: str, nyckel_id: int) -> None:
        self.db.execute("UPDATE api_nyckel SET aterkallad = ? WHERE id = ? AND anvandare_id = ?",
                        (iso(nu()), nyckel_id, anvandare_id))

    def ta_bort_konto(self, anvandare_id: str) -> None:
        """Smeknamn och lösenord raderas. Kedjan känner bara id:t, så portföljen
        ligger kvar i ligan som 'borttaget konto' och kedjan går fortfarande att kontrollera."""
        with dbmod.transaktion(self.db):
            self.db.execute("DELETE FROM session WHERE anvandare_id = ?", (anvandare_id,))
            self.db.execute("UPDATE api_nyckel SET aterkallad = ? WHERE anvandare_id = ?", (iso(nu()), anvandare_id))
            self.db.execute("UPDATE anvandare SET smeknamn = NULL, losenord = NULL, borttagen = ? WHERE id = ?",
                            (iso(nu()), anvandare_id))

    def smeknamn(self) -> dict[str, str]:
        return {r["id"]: r["smeknamn"] or "borttaget konto" for r in self.db.execute("SELECT id, smeknamn FROM anvandare")}

    def skapa_aterstallning(self, smeknamn: str) -> str:
        r = self.db.execute("SELECT id FROM anvandare WHERE smeknamn = ? AND borttagen IS NULL", (smeknamn,)).fetchone()
        if r is None:
            raise Fel("Ingen sådan användare.")
        kod = secrets.token_urlsafe(24)
        self.db.execute("INSERT INTO aterstallning VALUES (?, ?, ?, NULL)",
                        (_h(kod), r["id"], iso(nu() + timedelta(hours=24))))
        # Loggas öppet: operatören kan inte i smyg ta över ett konto.
        self.logga("losenord_aterstallning", {"anvandare_id": r["id"]})
        return f"{self.konfig.bas_url}/aterstall/{kod}"

    def anvand_aterstallning(self, kod: str, nytt: str) -> str:
        r = self.db.execute("SELECT * FROM aterstallning WHERE kod_hash = ? AND anvand IS NULL", (_h(kod),)).fetchone()
        if r is None or fran_iso(r["giltig_till"]) < nu():
            raise Fel("Länken är ogiltig eller har gått ut.")
        self.byt_losenord(r["anvandare_id"], nytt)
        self.db.execute("UPDATE aterstallning SET anvand = ? WHERE kod_hash = ?", (iso(nu()), _h(kod)))
        return r["anvandare_id"]

    # ---------- ligor ----------

    def skapa_liga(self, fil: Path) -> Liga:
        with open(fil, "rb") as f:
            p = bygg_parametrar(tomllib.load(f), nu().astimezone(STOCKHOLM).date())
        liga_id = "l_" + secrets.token_hex(4)
        self.logga("liga_skapad", {"liga_id": liga_id, "parametrar": p, "parametrar_hash": kedja.innehallshash(p)})
        self.stampla_tyst()
        return self.tillstand().ligor[liga_id]

    def liga(self, liga_id: str) -> Liga:
        liga = self.tillstand().ligor.get(liga_id)
        if liga is None:
            raise Fel("Ligan finns inte.")
        return liga

    def skapa_inbjudningar(self, liga_id: str, antal: int, dagar: int = 14) -> list[str]:
        self.liga(liga_id)
        ut = []
        for _ in range(antal):
            kod = secrets.token_urlsafe(16)
            self.db.execute("INSERT INTO inbjudan VALUES (?, ?, ?, ?, NULL, NULL)",
                            (_h(kod), liga_id, iso(nu()), iso(nu() + timedelta(days=dagar))))
            ut.append(f"{self.konfig.bas_url}/inbjudan/{kod}")
        return ut

    def inbjudan(self, kod: str) -> Liga:
        r = self.db.execute("SELECT * FROM inbjudan WHERE kod_hash = ?", (_h(kod),)).fetchone()
        if r is None or r["anvand"] or fran_iso(r["giltig_till"]) < nu():
            raise Fel("Inbjudan är ogiltig, redan använd eller har gått ut.")
        return self.liga(r["liga_id"])

    def anvand_inbjudan(self, kod: str, anvandare_id: str, godkant: str) -> Liga:
        with self._las:
            liga = self.inbjudan(kod)
            self.ga_med(liga.id, anvandare_id, godkant)
            self.db.execute("UPDATE inbjudan SET anvand = ?, anvand_av = ? WHERE kod_hash = ?",
                            (iso(nu()), anvandare_id, _h(kod)))
            return liga

    def ga_med(self, liga_id: str, anvandare_id: str, godkant: str) -> None:
        with self._las:
            liga = self.liga(liga_id)
            if godkant != liga.parametrar_hash:
                raise Fel("Du måste godkänna ligans regler och kostnader (de kan ha ändrats sedan sidan laddades).")
            if anvandare_id in liga.deltagare:
                raise Fel("Du är redan med i ligan.")
            if not liga.oppen and nu() >= liga.forsta_ordertid():
                raise Fel("Ligan har redan startat.")
            self.logga("medlem", {"liga_id": liga_id, "anvandare_id": anvandare_id, "godkant": godkant})

    def mina_ligor(self, anvandare_id: str) -> list[Liga]:
        return [l for l in self.tillstand().ligor.values() if anvandare_id in l.deltagare]

    # ---------- order ----------

    def nasta(self, liga: Liga, marknad: str = "STO") -> Tillfalle | None:
        return kalender.nasta_tillfalle(nu(), liga.start, liga.slut, liga.minuter_fore, marknad)

    def nasta_alla(self, liga: Liga) -> Tillfalle | None:
        """Nästa tillfälle på någon av ligans marknader (det med tidigast ordertid)."""
        tf = [t for m in liga.marknader if (t := self.nasta(liga, m))]
        return min(tf, key=lambda t: t.ordertid(liga.minuter_fore)) if tf else None

    def overfor(self, liga_id: str, anvandare_id: str, till: str, belopp: str, overforing_id: str | None = None,
                kanal: str = "webb") -> Kvitto:
        """Överföring till en annan deltagare. Den genomförs vid nästa stängning (Stockholm eller USA),
        före dagens affärer, om kassan räcker då. Den kan inte ångras."""
        with self._las:
            liga = self.liga(liga_id)
            if not liga.parametrar.get("overforingar"):
                raise Fel("Ligan tillåter inte överföringar.")
            if anvandare_id not in liga.deltagare:
                raise Fel("Du är inte med i ligan.")
            if till not in liga.deltagare or till == anvandare_id or self.db.execute(
                    "SELECT 1 FROM anvandare WHERE id = ? AND borttagen IS NULL", (till,)).fetchone() is None:
                raise Fel("Välj en annan deltagare i ligan.")
            text = str(belopp).replace(" ", "").replace("\u00a0", "").replace(",", ".").removesuffix("kr")
            try:
                b = Decimal(text)
            except ArithmeticError:
                raise Fel("Beloppet är inte ett tal.") from None
            if not b.is_finite() or b <= 0 or b != b.quantize(Decimal("0.01")) or b > Decimal("1e12"):
                raise Fel("Beloppet ska vara positivt, med högst två decimaler.")
            vantande = [o for o in liga.overforingar.values() if o.fran == anvandare_id and o.status == "vantar"]
            if len(vantande) >= 20:
                raise Fel("Du har redan 20 väntande överföringar.")
            if sum((o.belopp for o in vantande), b) > liga.deltagare[anvandare_id].kassa:
                raise Fel("Kassan räcker inte, räknat med dina väntande överföringar.")
            oid = overforing_id or "t_" + secrets.token_hex(8)
            if not re.fullmatch(r"t_[0-9a-f]{16}", oid):
                raise Fel("Ogiltigt id.")
            if oid in liga.overforingar:
                raise Fel("Överföringen är redan registrerad.")
            t = self.nasta_alla(liga)
            if t is None:
                raise Fel("Ligan har slutat.")
            d = {"liga_id": liga_id, "anvandare_id": anvandare_id, "overforing_id": oid, "till": till,
                 "belopp": format(b.quantize(Decimal("0.01")), "f"), "tillfalle": t.nyckel, "kanal": kanal}
            h = self.logga("overforing", d)
            return Kvitto(oid, h.nr, h.tid, h.hash, h.innehall, d)

    def lagg_ordrar(self, liga_id: str, anvandare_id: str, ordrar: list[dict], kanal: str) -> list[Kvitto]:
        """Lägger en eller flera order (allt eller inget). Varje order blir en händelse och
        hör till nästa fyllningstillfälle på aktiens marknad."""
        with self._las:
            liga = self.liga(liga_id)
            if anvandare_id not in liga.deltagare:
                raise Fel("Du är inte med i ligan.")
            if not 1 <= len(ordrar) <= 500:
                raise Fel("En begäran får innehålla 1–500 order.")
            oppna = sum(1 for o in liga.ordrar.values() if o.anvandare_id == anvandare_id and o.status == "oppen")
            if oppna + len(ordrar) > int(liga.parametrar["order"]["max_oppna_per_deltagare"]):
                raise Fel("För många öppna order.")
            uni = liga.universum
            nasta = {m: self.nasta(liga, m) for m in liga.marknader}
            rena = []
            for i, o in enumerate(ordrar, 1):
                ticker = str(o.get("ticker", "")).strip().upper()
                sida = {"kop": "kop", "köp": "kop", "salj": "salj", "sälj": "salj"}.get(str(o.get("sida", "")).lower())
                try:
                    antal = int(o.get("antal"))
                except (TypeError, ValueError):
                    antal = 0
                if ticker not in uni:
                    raise Fel(f"Order {i}: {ticker or '(tom)'} finns inte i ligans aktieurval.")
                if ticker in liga.avnoterade:
                    raise Fel(f"Order {i}: {ticker} är avnoterad och går inte att handla.")
                if sida is None:
                    raise Fel(f"Order {i}: sida ska vara kop eller salj.")
                if not 1 <= antal <= MAX_ANTAL:
                    raise Fel(f"Order {i}: antal ska vara ett heltal 1–{MAX_ANTAL}.")
                t = nasta[liga.marknad(ticker)]
                if t is None:
                    raise Fel("Ligan har slutat – inga fler order.")
                d = {"liga_id": liga_id, "anvandare_id": anvandare_id, "order_id": "o_" + secrets.token_hex(8),
                     "ticker": ticker, "sida": sida, "antal": antal, "kanal": kanal, "ref": str(o.get("ref", ""))[:64]}
                if not liga.lopande:
                    d["tillfalle"] = t.nyckel
                rena.append(d)
            kvitton = []
            typ = "order_lopande" if liga.lopande else "order"
            with dbmod.transaktion(self.db):
                for d in rena:
                    h = kedja.logga(self.db, typ, d)
                    kvitton.append(Kvitto(d["order_id"], h.nr, h.tid, h.hash, h.innehall, d))
            if liga.lopande:
                # Stämpeln bevisar när ordern fanns och bestämmer fyllningstiden: stämpla direkt.
                self.stampla_tyst()
            self.tillstand()
            return kvitton

    def forsegling_info(self, liga: Liga, marknad: str = "STO") -> dict | None:
        """Runda och kedja som nästa tillfälles förseglade order på marknaden ska krypteras till.
        Ligor med löpande fyllning förseglar inte: den som kopierar en order får ändå ett senare pris."""
        if liga.lopande:
            return None
        t = self.nasta(liga, marknad)
        if t is None:
            return None
        ordertid = t.ordertid(liga.minuter_fore)
        return {"marknad": marknad, "tillfalle": t.nyckel, "ordertid": ordertid.isoformat(),
                "runda": forsegling.runda_for_ordertid(ordertid), "kedja": forsegling.KEDJA}

    def lagg_forseglade(self, liga_id: str, anvandare_id: str, ordrar: list[dict], kanal: str) -> list[Kvitto]:
        """Förseglade order: [{order_id, runda, chiffer, marknad}]. Innehållet kan läsas först efter
        ordertiden. Marknaden (Stockholm eller USA) syns, men inte aktien."""
        with self._las:
            liga = self.liga(liga_id)
            if anvandare_id not in liga.deltagare:
                raise Fel("Du är inte med i ligan.")
            if liga.lopande:
                raise Fel("Ligan har löpande fyllning: skicka vanliga order (de fylls efter cirka en minut).")
            if not 1 <= len(ordrar) <= 500:
                raise Fel("En begäran får innehålla 1–500 order.")
            oppna = sum(1 for o in liga.ordrar.values() if o.anvandare_id == anvandare_id and o.status == "oppen")
            if oppna + len(ordrar) > int(liga.parametrar["order"]["max_oppna_per_deltagare"]):
                raise Fel("För många öppna order.")
            infos = {m: self.forsegling_info(liga, m) for m in liga.marknader}
            rena, sedda = [], set()
            for i, o in enumerate(ordrar, 1):
                oid, chiffer = str(o.get("order_id", "")), str(o.get("chiffer", ""))
                info = infos.get(str(o.get("marknad") or "STO"))
                if info is None:
                    raise Fel(f"Order {i}: okänd marknad, eller så har ligan slutat.")
                if not forsegling.ORDER_ID.match(oid) or oid in liga.ordrar or oid in sedda:
                    raise Fel(f"Order {i}: ogiltigt eller upprepat order-id.")
                if len(chiffer) > 4000:
                    raise Fel(f"Order {i}: kryptotexten är för lång.")
                if o.get("runda") != info["runda"] or forsegling.rubrik(chiffer) != (info["runda"], forsegling.KEDJA):
                    raise Fel(f"Order {i}: förseglad till fel runda. Ladda om sidan och försök igen.")
                sedda.add(oid)
                rena.append({"liga_id": liga_id, "anvandare_id": anvandare_id, "order_id": oid,
                             "tillfalle": info["tillfalle"], "runda": info["runda"], "chiffer": chiffer, "kanal": kanal})
            kvitton = []
            with dbmod.transaktion(self.db):
                for d in rena:
                    h = kedja.logga(self.db, "order_forseglad", d)
                    kvitton.append(Kvitto(d["order_id"], h.nr, h.tid, h.hash, h.innehall, d))
            self.tillstand()
            return kvitton

    def oppna_forseglade(self, logg=print) -> bool:
        """Öppnar förseglade order vars drand-runda har publicerats."""
        t = self.tillstand()
        att_oppna = [o for l in t.ligor.values() for o in l.ordrar.values()
                     if o.forseglad and not o.oppnad and o.status == "oppen"
                     and nu().timestamp() >= forsegling.rundans_tid(o.runda) + 5]
        if not att_oppna:
            return False
        chiffer = {h.data["order_id"]: h.data["chiffer"] for h in kedja.alla(self.db)
                   if h.typ == "order_forseglad" and h.data["order_id"] in {o.order_id for o in att_oppna}}
        try:
            svar = forsegling.oppna([chiffer[o.order_id] for o in att_oppna])
        except Fel as e:
            logg(f"VARNING: {e}")
            return False
        loggat = False
        for o, s_ in zip(att_oppna, svar):
            if not s_["ok"] and any(x in s_["fel"].lower() for x in ("early", "fetch", "network", "timeout", "econn")):
                logg(f"Order {o.order_id} kan inte öppnas än: {s_['fel']}")
                continue
            data = {"liga_id": o.liga_id, "order_id": o.order_id, "ok": s_["ok"]}
            data.update({"klartext": s_["text"]} if s_["ok"] else {"fel": s_["fel"]})
            self.logga("order_oppnad", data)
            loggat = True
        if loggat:
            logg(f"{len(att_oppna)} förseglade order öppnade.")
        return loggat

    def makulera(self, liga_id: str, anvandare_id: str, order_id: str) -> Handelse:
        with self._las:
            liga = self.liga(liga_id)
            o = liga.ordrar.get(order_id)
            if o is None or o.anvandare_id != anvandare_id:
                raise Fel("Ordern finns inte.")
            if o.lopande:
                raise Fel("En order med löpande fyllning kan inte makuleras: den fylls efter cirka en minut.")
            if o.status != "oppen" or o.makulerad_nr is not None:
                raise Fel("Ordern är inte öppen.")
            if self.order_last(liga, o.nr):
                raise Fel("Ordertiden har passerat. Ordern fylls vid dagens stängning och kan inte makuleras.")
            return self.logga("order_makulerad", {"liga_id": liga_id, "anvandare_id": anvandare_id, "order_id": order_id})

    def order_last(self, liga: Liga, nr: int) -> bool:
        """Sant om ordern ingår i ett tillfälle vars ordertid passerats men som inte fyllts än."""
        t = self.tillstand()
        o = next((o for o in liga.ordrar.values() if o.nr == nr), None)
        typ = Tillfalle.fran_nyckel(o.tillfalle).typ if o else None
        for nyckel, st in t.stangningar.items():
            tf = Tillfalle.fran_nyckel(nyckel)
            if tf.typ == typ and nyckel not in liga.fyllda and liga.start <= tf.datum <= liga.slut and nr <= st.sista_nr:
                return True
        if o is None:
            return False
        tf = Tillfalle.fran_nyckel(o.tillfalle)
        return nu() >= tf.ordertid(liga.minuter_fore) and tf.nyckel not in liga.fyllda

    # ---------- schemalagt jobb ----------

    def tick(self, logg=print) -> None:
        """Körs var femte minut. Idempotent: stänger ordertider, hämtar kurser och valutakurser,
        öppnar förseglade order, fyller tillfällena i tidsordning och stämplar."""
        loggat = False
        t = self.tillstand()
        idag = nu().astimezone(STOCKHOLM).date()
        aktiva = [l for l in t.ligor.values() if not l.slutfort()]
        if not aktiva:
            return
        marknader = sorted({m for l in aktiva for m in l.marknader})

        # 1. Stäng ordertiden för dagens tillfällen.
        for m in marknader:
            if not kalender.handelsdag(idag, m):
                continue
            tf = Tillfalle.for_marknad(idag, m)
            berorda = [l for l in aktiva if m in l.marknader and l.start <= idag <= l.slut]
            if berorda and tf.nyckel not in t.stangningar and \
                    nu() >= max(tf.ordertid(l.minuter_fore) for l in berorda) and nu() < tf.stangning():
                h = kedja.huvud(self.db)
                self.logga("ordertid_stangd", {"tillfalle": tf.nyckel, "sista_nr": h.nr if h else 0})
                logg(f"Ordertiden för {tf.nyckel} stängd.")
                self.stampla_tyst(logg)
                t = self.tillstand()

        # 2. Kurser för dagar som saknas, per marknad (inklusive historik före start för spreadmodellen).
        for m in marknader:
            behov: set[date] = set()
            symboler: dict[str, str] = {}
            for l in aktiva:
                if m not in l.marknader:
                    continue
                behov.update(kalender.handelsdagar_fore(l.start, HISTORIKDAGAR, m))
                behov.update(kalender.handelsdagar(l.start, min(idag, l.slut), m))
                symboler.update({a["ticker"]: a["yahoo"] for a in l.parametrar["universum"]["aktier"]
                                 if a.get("marknad", "STO") == m})
            saknas = sorted(d for d in behov if (d, m) not in t.kursmeta
                            and nu() >= kalender.stangningstid(d, m) + timedelta(minutes=45))
            if saknas and symboler:
                loggat |= self.registrera_kurser(symboler, saknas, idag, logg, m)

        # 2b. Löpande fyllning: stämpla order som saknar stämpel och hämta minutdata för dem som väntar.
        loggat |= self.registrera_minuter(aktiva, logg)

        # 3. Öppna förseglade order, fyll och värdera tillfällena i tidsordning.
        loggat |= self.oppna_forseglade(logg)
        t = self.tillstand()
        for l in aktiva:
            for tf in kalender.tillfallen(l.start, min(idag, l.slut), l.marknader):
                if tf.nyckel in l.fyllda:
                    continue
                if (tf.datum, tf.marknad) not in t.kursmeta:
                    break
                st = t.stangningar.get(tf.nyckel)
                if st and any(o.forseglad and not o.oppnad and o.status == "oppen" and o.nr <= st.sista_nr
                              and Tillfalle.fran_nyckel(o.tillfalle).typ == tf.typ for o in l.ordrar.values()):
                    logg(f"{l.namn}: {tf.nyckel} väntar på att förseglade order ska öppnas.")
                    break
                res = t.berakna_fyllning(l, tf)
                self.logga("fyllning", res.data)
                loggat = True
                logg(f"{l.namn}: {tf.nyckel} {'fylld' if res.data['giltig'] else 'ej fylld: ' + res.data['orsak']}, "
                     f"{len(res.data['affarer'])} affärer.")
        if loggat:
            self.stampla_tyst(logg)

    VALUTASYMBOLER = {"US": {"USD": "USDSEK=X"}, "OSL": {"NOK": "NOKSEK=X"}}

    def registrera_minuter(self, aktiva: list[Liga], logg=print) -> bool:
        """Löpande fyllning. Order utan stämpel stämplas. För order vars fyllningstid passerat hämtas
        minutdata för just de aktierna (och valutan) och registreras som `minutkurser` med källans råa
        svar arkiverat; motorn fyller dem när första avslutet efter fyllningstiden finns."""
        lopande = [l for l in aktiva if l.lopande]
        if not lopande:
            return False
        if any(o.lopande and o.status == "oppen" and not o.fylls_fran for l in lopande for o in l.ordrar.values()):
            self.stampla_tyst(logg)
        t = self.tillstand()
        loggat = False
        for m in sorted({m for l in lopande for m in l.marknader}):
            vantar = [(l, o) for l in lopande if m in l.marknader for o in l.ordrar.values()
                      if o.lopande and o.status == "oppen" and o.fylls_fran and l.marknad(o.ticker) == m
                      and fran_iso(o.fylls_fran) <= nu() - timedelta(seconds=60)]
            if not vantar:
                continue
            dag = min(l.lopande_dag(o) for l, o in vantar)
            pa_dagen = [(l, o) for l, o in vantar if l.lopande_dag(o) == dag]
            fran = min(fran_iso(o.fylls_fran) for _, o in pa_dagen)
            till = min(nu(), kalender.stangningstid(dag, m))
            symboler = {o.ticker: l.universum[o.ticker]["yahoo"] for l, o in pa_dagen}
            symboler.update({f"_FX_{v}": sym for v, sym in self.VALUTASYMBOLER.get(m, {}).items()
                             if any(l.valuta(o.ticker) == v for l, o in pa_dagen)})
            svar = self.kalla.hamta_minuter(symboler, fran, till)
            if svar.fel:
                logg(f"Minutdata ({m}): fel för " + ", ".join(sorted(svar.fel)[:10]))
            # Registrera bara om något kan fyllas: ett avslut efter någon orders fyllningstid.
            nytt = any(e >= int(fran_iso(o.fylls_fran).timestamp()) and v > 0
                       for _, o in pa_dagen for e, _, v in svar.kurser.get(o.ticker, []))
            if not nytt:
                continue
            sha, rel = self.arkivera(svar.ra, svar.ra_typ)
            self.logga("minutkurser", {"datum": dag.isoformat(), "marknad": m, "kalla": svar.kalla, "ra_sha256": sha,
                                       "ra_fil": rel, "kurser": svar.kurser})
            t = self.tillstand()
            efter = sum(1 for l, o in pa_dagen if t.ligor[l.id].ordrar[o.order_id].status == "oppen")
            logg(f"Minutdata {dag} ({m}): {len(pa_dagen) - efter} löpande order fyllda, {efter} väntar.")
            loggat = True
        return loggat

    def registrera_kurser(self, symboler: dict[str, str], dagar: list[date], idag: date, logg=print,
                          marknad: str = "STO") -> bool:
        valutor = self.VALUTASYMBOLER.get(marknad, {})
        alla = dict(symboler, **{f"_FX_{v}": sym for v, sym in valutor.items()})
        svar = self.kalla.hamta(alla, dagar[0], dagar[-1])
        if svar.fel:
            logg(f"Kurskällan gav fel för {len(svar.fel)} aktier ({marknad}): " + ", ".join(sorted(svar.fel)[:10]))
        # Tillfälliga fel (strypning, nätverk, serverfel) får inte bli luckor i kedjan: då väntar vi och
        # hämtar om. Bara "finns inte" (404) och obegripliga svar räknas som att aktien saknar kurs.
        tillfalliga = [t for t, e in svar.fel.items() if not e.startswith(("HTTP 404", "kunde inte tolka"))]
        if len(tillfalliga) > max(1, len(alla) // 100):
            logg(f"{len(tillfalliga)} tillfälliga fel från kurskällan ({marknad}) – försöker igen vid nästa körning.")
            return False
        if not svar.dagar:
            logg(f"Kurskällan gav inga kurser alls för {marknad} – försöker igen senare.")
            return False
        sha, rel = self.arkivera(svar.ra, svar.ra_typ)
        loggat = False
        for d in dagar:
            dag = svar.dagar.get(d)
            fx = {}
            if dag:
                for v in valutor:
                    k = dag.kurser.pop(f"_FX_{v}", None)
                    if k:
                        fx[v] = k["stangning"]
                for v in valutor:
                    dag.utdelningar.pop(f"_FX_{v}", None)
                    dag.splittar.pop(f"_FX_{v}", None)
            tackning = len(dag.kurser) / len(symboler) if dag else 0.0
            if valutor and dag and tackning >= 0.05 and len(fx) < len(valutor):
                logg(f"Kurser för {d} ({marknad}): valutakurs saknas – väntar.")
                break
            if tackning < 0.05 and d < idag and svar.utan_kurs.get(d, 0) >= max(1, len(symboler) // 2):
                logg(f"Kurser för {d} ({marknad}): källan har staplar men inga stängningskurser – väntar.")
                break
            if tackning < 0.05 and d < idag:
                data = {"datum": d.isoformat(), "marknad": marknad, "kalla": svar.kalla, "ra_sha256": sha,
                        "ra_fil": rel, "ingen_handel": True}
            elif tackning >= 0.8 or (dag and d < idag):
                data = {"datum": d.isoformat(), "marknad": marknad, "kalla": svar.kalla, "ra_sha256": sha,
                        "ra_fil": rel, "ingen_handel": False, "kurser": dag.kurser, "handelns_slut": dag.handelns_slut,
                        "senast_handlad": dag.senast_handlad, "utdelningar": dag.utdelningar,
                        "splittar": dag.splittar, "valutor": fx, "hamtad_i_efterhand": d < idag}
            else:
                logg(f"Kurser för {d} ({marknad}): bara {tackning:.0%} av aktierna – väntar.")
                break
            self.logga("kurser", data)
            loggat = True
            logg(f"Kurser för {d} ({marknad}) registrerade ({len(data.get('kurser', {}))} aktier).")
        return loggat

    def stampla_tyst(self, logg=print) -> None:
        try:
            self.stampla()
        except Fel as e:
            logg(f"VARNING: {e}")
