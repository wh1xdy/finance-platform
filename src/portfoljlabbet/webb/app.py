"""Webbgränssnitt (för mobilen) och API (för skript). Samma regler och samma kod
för båda: en order från en bot och en order från mobilen går genom
`Labb.lagg_ordrar` och fylls vid samma tillfälle till samma pris.
"""

from __future__ import annotations

import json
import math
import re
import secrets
from dataclasses import dataclass
from datetime import date, timedelta
from urllib.parse import urlencode
from decimal import Decimal
from pathlib import Path

from fastapi import Depends, FastAPI, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel

from portfoljlabbet import Fel, __version__, granskning, kalender, kedja
from portfoljlabbet import live as livemodul
from portfoljlabbet import marknad as marknadsdata
from portfoljlabbet.webb import graf, vy
from portfoljlabbet.motor import Liga
from portfoljlabbet import sektorer, statistik
from portfoljlabbet.statistik import preliminar, topplista
from portfoljlabbet.tid import STOCKHOLM, fran_iso, lokal, nu
from portfoljlabbet.tjanst import Labb

HAR = Path(__file__).parent
mallar = Jinja2Templates(directory=HAR / "mallar")
app = FastAPI(title="Sharpe", version=__version__, docs_url=None, redoc_url=None,
              openapi_url="/api/openapi.json")
app.mount("/statiskt", StaticFiles(directory=HAR / "statiskt"), name="statiskt")

_labb: Labb | None = None
livekurser = livemodul.Livekurser()


def labb() -> Labb:
    global _labb
    if _labb is None:
        _labb = Labb()
    return _labb


def satt_labb(l: Labb | None) -> None:
    global _labb
    _labb = l


def _commit() -> str:
    """Den commit som körs, så att alla kan se att det är den publicerade koden."""
    try:
        git = Path(__file__).resolve().parents[3] / ".git"
        ref = (git / "HEAD").read_text().strip()
        if ref.startswith("ref: "):
            return (git / ref[5:]).read_text().strip()[:12]
        return ref[:12]
    except OSError:
        return "okänd"


COMMIT = _commit()

# ---------- formatering ----------


def kr(x, decimaler: int = 2) -> str:
    if x is None:
        return "–"
    v = float(x)
    text = f"{abs(v):,.{decimaler}f}".replace(",", " ").replace(".", ",")
    return ("−" if v < 0 else "") + text + " kr"


def tal(x, decimaler: int = 2) -> str:
    if x is None:
        return "–"
    return f"{float(x):,.{decimaler}f}".replace(",", " ").replace(".", ",").replace("-", "−")


def procent(x, decimaler: int = 1, tecken: bool = False) -> str:
    if x is None:
        return "–"
    t = f"{float(x) * 100:{'+' if tecken else ''}.{decimaler}f}".replace(".", ",").replace("-", "−")
    return t + " %"


def kr_tecken(x, decimaler: int = 2) -> str:
    if x is None:
        return "–"
    return ("+" if float(x) > 0 else "") + kr(x, decimaler)


def riktning(x) -> str:
    if x is None:
        return ""
    v = float(x)
    return "upp" if v > 1e-12 else "ned" if v < -1e-12 else "oforandrad"


DAGAR = ["mån", "tis", "ons", "tors", "fre", "lör", "sön"]
MANADER = ["jan", "feb", "mars", "apr", "maj", "juni", "juli", "aug", "sep", "okt", "nov", "dec"]


def datum(x) -> str:
    if x is None or x == "":
        return ""
    if isinstance(x, str):
        if not x[:4].isdigit():
            return x
        x = date.fromisoformat(x[:10])
    ar = "" if x.year == nu().astimezone(STOCKHOLM).year else f" {x.year}"
    return f"{DAGAR[x.weekday()]} {x.day} {MANADER[x.month - 1]}{ar}"


def mdkr(x) -> str:
    if x is None:
        return "–"
    v = float(x)
    if v >= 1e9:
        return tal(v / 1e9, 0 if v >= 1e11 else 1) + " mdkr"
    return tal(v / 1e6, 0) + " mnkr"


def lokaltid(x) -> str:
    return lokal(fran_iso(x))[11:16] if x else ""


def lokaldag(x) -> str:
    return lokal(fran_iso(x))[:10] if x else ""


mallar.env.filters.update(kr=kr, tal=tal, procent=procent, kr_tecken=kr_tecken, riktning=riktning, datum=datum,
                          mdkr=mdkr, lokaltid=lokaltid, lokaldag=lokaldag)
mallar.env.globals.update(version=__version__, commit=COMMIT)

SIDA = {"kop": "Köp", "salj": "Sälj"}
MARKNADSNAMN = {"STO": "Stockholm", "US": "USA", "OSL": "Oslo"}
STATUS = {"oppen": "Väntar på fyllning", "fylld": "Fylld", "delvis": "Delvis fylld", "avvisad": "Avvisad",
          "makulerad": "Makulerad", "utgangen": "Utgången"}
OK = {"order": "Ordern är förseglad och lagd. Den öppnas efter ordertiden och fylls vid stängningen.", "makulerad": "Ordern är makulerad.",
      "overford": "Överföringen är registrerad. Den genomförs vid nästa stängning, före dagens affärer.",
      "lopande": "Ordern är lagd. Den fylls till första avslutet efter ungefär en minut, när börsen är öppen.",
      "med": "Du är med i ligan.", "losen": "Lösenordet är bytt.", "nyckel": "Nyckeln är återkallad."}
mallar.env.globals.update(SIDA=SIDA, STATUS=STATUS, MARKNADSNAMN=MARKNADSNAMN)


@app.middleware("http")
async def sakerhetshuvuden(request: Request, call_next):
    svar = await call_next(request)
    svar.headers["Content-Security-Policy"] = ("default-src 'self'; img-src 'self' data:; style-src 'self'; "
                                               "script-src 'self'; form-action 'self'; frame-ancestors 'none'; "
                                               "base-uri 'none'")
    svar.headers["X-Content-Type-Options"] = "nosniff"
    # same-origin, inte no-referrer: med no-referrer skickar webbläsaren Origin: null även för
    # sajtens egna formulär, och då går de inte att skilja från andras.
    svar.headers["Referrer-Policy"] = "same-origin"
    svar.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
    if labb().konfig.saker_cookie:
        svar.headers["Strict-Transport-Security"] = "max-age=31536000"
    if request.url.path.startswith(("/api/", "/liga/", "/konto", "/inbjudan/", "/aterstall/")):
        svar.headers["Cache-Control"] = "no-store"
    return svar


def eget_ursprung(request: Request) -> bool:
    """Kommer formuläret från en annan sajt avvisas det, även inloggningen (som saknar CSRF-token
    eftersom ingen session finns än). Sec-Fetch-Site sätts av webbläsaren och går inte att förfalska
    från en annan sida; äldre webbläsare saknar den, och då jämförs Origin."""
    plats = request.headers.get("sec-fetch-site")
    if plats is not None:
        return plats in ("same-origin", "none")
    ursprung = request.headers.get("origin")
    return ursprung is None or ursprung in (labb().konfig.bas_url,
                                            f"{request.url.scheme}://{request.headers.get('host', '')}")


@app.middleware("http")
async def samma_ursprung(request: Request, call_next):
    if request.method not in ("GET", "HEAD", "OPTIONS") and not request.url.path.startswith("/api/") \
            and not eget_ursprung(request):
        return HTMLResponse("<p>Formuläret skickades från en annan webbplats och avvisades.</p>", status_code=403)
    return await call_next(request)


# ---------- sessioner ----------


def cookienamn() -> str:
    return "__Host-labbet" if labb().konfig.saker_cookie else "labbet"


def inloggad(request: Request):
    return labb().session(request.cookies.get(cookienamn()))


def kraver_inloggning(request: Request):
    s = inloggad(request)
    if s is None:
        raise HTTPException(status_code=303, headers={"Location": "/logga-in"})
    return s


def kolla_csrf(s, csrf: str) -> None:
    if not s or not secrets.compare_digest(s["csrf"], csrf or ""):
        raise HTTPException(status_code=400, detail="Formuläret har gått ut. Ladda om sidan och försök igen.")


def sida(request: Request, mall: str, s=None, status: int = 200, **ctx) -> HTMLResponse:
    ctx.update(request=request, s=s, ok=OK.get(request.query_params.get("ok", "")),
               idag=nu().astimezone(STOCKHOLM).date().isoformat())
    l = ctx.get("liga")
    if l is not None and "ordertid_iso" not in ctx and mall != "inbjudan.html" and not l.lopande:
        tider = [t.ordertid(l.minuter_fore) for m in l.marknader if (t := labb().nasta(l, m))]
        if tider:
            ctx.update(ordertid=lokal(min(tider)), ordertid_iso=min(tider).isoformat())
    return mallar.TemplateResponse(request, mall, ctx, status_code=status)


def satt_session(svar: Response, anvandare_id: str) -> Response:
    token, _ = labb().ny_session(anvandare_id)
    svar.set_cookie(cookienamn(), token, max_age=30 * 86400, httponly=True, samesite="lax",
                    secure=labb().konfig.saker_cookie, path="/")
    return svar


def rensa_session(svar: Response) -> Response:
    """En __Host-kaka kan bara skrivas över med Secure satt, annars ignorerar webbläsaren raderingen."""
    svar.delete_cookie(cookienamn(), path="/", secure=labb().konfig.saker_cookie, httponly=True, samesite="lax")
    return svar


@app.exception_handler(HTTPException)
async def http_fel(request: Request, e: HTTPException):
    if e.status_code == 303:
        return RedirectResponse(e.headers["Location"], status_code=303)
    if request.url.path.startswith("/api/"):
        return JSONResponse({"fel": e.detail}, status_code=e.status_code)
    return sida(request, "fel.html", inloggad(request), status=e.status_code, fel=e.detail)


# ---------- vyer ----------


def liga_vy(l: Liga, anvandare_id: str) -> dict:
    t = labb().tillstand()
    dl = l.deltagare[anvandare_id]
    kurser = vy.kurser_alla(t)
    rader = vy.innehav(l, anvandare_id, t, kurser)
    varde = dl.kassa + sum((r["varde"] for r in rader), Decimal(0))
    dag, dag_kr = vy.dagsforandring(l, anvandare_id)
    nasta = labb().nasta(l, l.huvudmarknad)
    ordrar = sorted((o for o in l.ordrar.values() if o.anvandare_id == anvandare_id), key=lambda o: -o.nr)
    serie = vy.varde_serie(l, anvandare_id)
    ordertider = [] if l.lopande else sorted(((MARKNADSNAMN[m], t) for m in l.marknader if (t := labb().nasta(l, m))),
                                             key=lambda x: x[1].ordertid(l.minuter_fore))
    serie = [("Start" if d == "start" else d, v) for d, v in serie]
    return {
        # Tidsviktad avkastning: överföringar ändrar värdet men inte avkastningen.
        "liga": l, "kassa": dl.kassa, "varde": varde, "avkastning": statistik.index(l, anvandare_id) - 1,
        "avkastning_kr": varde - l.startkapital - vy.overfort(l, anvandare_id), "overfort": vy.overfort(l, anvandare_id),
        "overforingar": mina_overforingar(l, anvandare_id, vantande=True),
        **sektorvy(l, anvandare_id),
        "innehav": rader, "dag": dag, "dag_kr": dag_kr,
        "nasta": nasta, "ordertider": [(namn, lokal(t.ordertid(l.minuter_fore)), t.datum) for namn, t in ordertider],
        "oppna": [o for o in ordrar if o.status == "oppen"], "senaste": [o for o in ordrar if o.status != "oppen"][:20],
        "kursdag": max(kurser.values(), key=lambda k: k.dag).dag if kurser else None,
        "startat": nu() >= l.forsta_ordertid(), "slut": l.slutfort(),
        "graf": graf.linje([{"namn": "Portföljvärde", "punkter": serie, "klass": "s0"}], format="kr",
                           ton="upp" if varde >= l.startkapital else "ned", etikett="Portföljvärde per handelsdag",
                           fmt=lambda v: kr(v, 0), fmt_x=datum),
    }


def sektorvy(l: Liga, anvandare_id: str) -> dict:
    """Avkastning per sektor och de två mätarna för en deltagare."""
    t, profiler = labb().tillstand(), marknadsdata.las_profiler(labb().db)
    andelar = sektorer.andelar(l, t, profiler, anvandare_id)
    return {"sektorer": sektorer.per_sektor(l, t, profiler, anvandare_id),
            "mina_matare": {g: sektorer.matare(andelar, g) for g in sektorer.MATARE},
            "matarnamn": {g: v[0] for g, v in sektorer.MATARE.items()}}


def min_liga(liga_id: str, s) -> Liga:
    try:
        l = labb().liga(liga_id)
    except Fel:
        raise HTTPException(404, "Ligan finns inte.")
    if s["anvandare_id"] not in l.deltagare:
        raise HTTPException(403, "Du är inte med i den här ligan.")
    return l


PERIODER = {"1m": ("Senaste månaden", 30), "3m": ("3 månader", 91), "alla": ("Hela tiden", None)}


def topplista_vy(l: Liga, period: str = "alla") -> dict:
    """Topplistan för hela ligan eller de senaste 30/91 dagarna (räknat från senaste handelsdagen)."""
    namn = labb().smeknamn()
    dagar = PERIODER.get(period, PERIODER["alla"])[1]
    fran = (date.fromisoformat(l.varden[-1][0]) - timedelta(days=dagar)).isoformat() if dagar and l.varden else None
    efter = statistik.rankning(l)
    rader = topplista(l, fran, efter)
    andra = topplista(l, fran, "sharpe" if efter == "avkastning" else "avkastning")
    min_dagar = int(l.parametrar.get("min_dagar_for_rankning", 20))
    return {"rader": [(m, namn.get(m.anvandare_id, "?")) for m in rader], "period": period if dagar else "alla",
            "efter": efter, "andra": [(m, namn.get(m.anvandare_id, "?")) for m in andra],
            "preliminar": preliminar(l) if not fran else max((m.dagar for m in rader), default=0) < min_dagar,
            "dagar": len(l.varden), "krav": float(Decimal(l.parametrar["min_investeringsgrad"]))}


def mina_overforingar(l: Liga, anvandare_id: str, vantande: bool = False) -> list[dict]:
    namn = labb().smeknamn()
    ut = []
    for o in sorted(l.overforingar.values(), key=lambda o: -o.nr):
        if anvandare_id not in (o.fran, o.till) or (vantande and o.status != "vantar"):
            continue
        ut.append(dict(o.som_dict(), ut=o.fran == anvandare_id,
                       motpart=namn.get(o.till if o.fran == anvandare_id else o.fran, "?")))
    return ut


@app.get("/", response_class=HTMLResponse)
def start(request: Request):
    s = inloggad(request)
    if s is None:
        return sida(request, "valkommen.html")
    ligor = labb().mina_ligor(s["anvandare_id"])
    return sida(request, "start.html", s, ligor=[liga_vy(l, s["anvandare_id"]) for l in ligor])


_TILL = re.compile(r"/(inbjudan|liga)/[A-Za-z0-9_\-/]{1,100}")


def sakert_mal(till: str) -> str:
    """Vart inloggningen får skicka vidare: bara egna sidor för inbjudan och ligor, aldrig en annan sajt."""
    return till if _TILL.fullmatch(till or "") else ""


@app.get("/logga-in", response_class=HTMLResponse)
def logga_in_sida(request: Request, till: str = ""):
    return sida(request, "logga_in.html", till=sakert_mal(till))


@app.post("/logga-in")
def logga_in(request: Request, smeknamn: str = Form(""), losenord: str = Form(""), till: str = Form("")):
    try:
        aid = labb().logga_in(smeknamn.strip(), losenord)
    except Fel as e:
        return sida(request, "logga_in.html", status=400, fel=str(e), smeknamn=smeknamn, till=sakert_mal(till))
    return satt_session(RedirectResponse(sakert_mal(till) or "/", status_code=303), aid)


@app.post("/logga-ut")
def logga_ut(request: Request, csrf: str = Form(""), s=Depends(kraver_inloggning)):
    kolla_csrf(s, csrf)
    labb().avsluta_session(request.cookies.get(cookienamn()))
    return rensa_session(RedirectResponse("/", status_code=303))


@app.get("/inbjudan/{kod}", response_class=HTMLResponse)
def inbjudan_sida(request: Request, kod: str):
    s = inloggad(request)
    try:
        l = labb().inbjudan(kod)
    except Fel as e:
        return sida(request, "fel.html", s, status=404, fel=str(e))
    return sida(request, "inbjudan.html", s, **inbjudan_vy(l, kod))


def inbjudan_vy(l: Liga, kod: str) -> dict:
    tider = sorted(((MARKNADSNAMN[m], t) for m in l.marknader if (t := labb().nasta(l, m))),
                   key=lambda x: x[1].ordertid(l.minuter_fore))
    return {"liga": l, "kod": kod, "ordertider": [(namn, lokal(t.ordertid(l.minuter_fore)), t.datum) for namn, t in tider]}


@app.post("/inbjudan/{kod}")
def inbjudan(request: Request, kod: str, godkant: str = Form(""), smeknamn: str = Form(""),
             losenord: str = Form(""), losenord2: str = Form(""), csrf: str = Form("")):
    s = inloggad(request)
    try:
        l = labb().inbjudan(kod)
    except Fel as e:
        return sida(request, "fel.html", s, status=404, fel=str(e))
    try:
        if s:
            kolla_csrf(s, csrf)
            labb().anvand_inbjudan(kod, s["anvandare_id"], godkant)
            return RedirectResponse(f"/liga/{l.id}?ok=med", status_code=303)
        if losenord != losenord2:
            raise Fel("Lösenorden är inte lika.")
        if godkant != l.parametrar_hash:
            raise Fel("Du måste godkänna ligans regler och kostnader.")
        if not l.oppen and nu() >= l.forsta_ordertid():
            raise Fel("Ligan har redan startat.")
        aid = labb().skapa_anvandare(smeknamn.strip(), losenord)
        labb().anvand_inbjudan(kod, aid, godkant)
    except Fel as e:
        return sida(request, "inbjudan.html", s, status=400, fel=str(e), smeknamn=smeknamn, **inbjudan_vy(l, kod))
    return satt_session(RedirectResponse(f"/liga/{l.id}?ok=med", status_code=303), aid)


def live_vy(l: Liga, s, hamta: bool) -> dict:
    """Live-ställningen. Sidan renderas utan att vänta på Yahoo (cachade eller senaste
    stängningskurser); labbet.js hämtar sedan /live.json varje minut."""
    kurser = livekurser.hamta(livemodul.symboler_for(l)) if hamta else \
        {sym: v[:2] for sym, v in livekurser.cache.items()}
    st = livemodul.stallning(l, labb().tillstand(), labb().smeknamn(), s["anvandare_id"], kurser)
    st["fel"] = livekurser.fel if hamta else None
    return st


@app.get("/liga/{liga_id}", response_class=HTMLResponse)
def liga_sida(request: Request, liga_id: str, s=Depends(kraver_inloggning)):
    l = min_liga(liga_id, s)
    return sida(request, "liga.html", s, **liga_vy(l, s["anvandare_id"]), tl=topplista_vy(l), aktiv="oversikt",
                live=live_vy(l, s, False))


@app.get("/liga/{liga_id}/live.json")
def live_json(liga_id: str, s=Depends(kraver_inloggning)):
    l = min_liga(liga_id, s)
    st = live_vy(l, s, True)
    st["tid"] = nu().isoformat(timespec="seconds")
    st["oppet"] = [MARKNADSNAMN[m] for m in st["oppet"]]
    return st


def oversikt_med_fel(request: Request, l: Liga, s, fel: str) -> HTMLResponse:
    """Översikten med ett felmeddelande (när en order eller makulering avvisas)."""
    return sida(request, "liga.html", s, status=400, **liga_vy(l, s["anvandare_id"]), tl=topplista_vy(l),
                aktiv="oversikt", live=live_vy(l, s, False), fel=fel)


def tillbaka_till(liga_id: str, tillbaka: str, ok: str) -> str:
    """Bara sökvägar inom ligan, så att formuläret inte kan skicka vidare någon annanstans."""
    bas = f"/liga/{liga_id}"
    mal = tillbaka if tillbaka.startswith(bas) and "//" not in tillbaka and "\\" not in tillbaka else bas
    return f"{mal.split('?')[0]}?ok={ok}"


@app.post("/liga/{liga_id}/forseglad")
def forseglad_order(request: Request, liga_id: str, order_id: str = Form(""), runda: int = Form(0),
                    chiffer: str = Form(""), marknad: str = Form("STO"), tillbaka: str = Form(""),
                    csrf: str = Form(""), s=Depends(kraver_inloggning)):
    """Webbens order är alltid förseglade: servern får bara kryptotexten."""
    kolla_csrf(s, csrf)
    l = min_liga(liga_id, s)
    try:
        labb().lagg_forseglade(liga_id, s["anvandare_id"], [{"order_id": order_id, "runda": runda,
                                                            "chiffer": chiffer, "marknad": marknad}], "webb")
    except Fel as e:
        return oversikt_med_fel(request, l, s, str(e))
    return RedirectResponse(tillbaka_till(liga_id, tillbaka, "order"), status_code=303)


@app.post("/liga/{liga_id}/order")
def lopande_order(request: Request, liga_id: str, ticker: str = Form(""), sida_: str = Form("", alias="sida"),
                  antal: int = Form(0), tillbaka: str = Form(""), csrf: str = Form(""), s=Depends(kraver_inloggning)):
    """Order i ligor med löpande fyllning: skickas i klartext (en kopia får ändå ett senare pris)."""
    kolla_csrf(s, csrf)
    l = min_liga(liga_id, s)
    if not l.lopande:
        raise HTTPException(400, "Ligan fyller vid stängningen: order förseglas i webbläsaren.")
    try:
        labb().lagg_ordrar(liga_id, s["anvandare_id"], [{"ticker": ticker, "sida": sida_, "antal": antal}], "webb")
    except Fel as e:
        return oversikt_med_fel(request, l, s, str(e))
    return RedirectResponse(tillbaka_till(liga_id, tillbaka, "lopande"), status_code=303)


@app.post("/liga/{liga_id}/order/{order_id}/makulera")
def makulera(request: Request, liga_id: str, order_id: str, tillbaka: str = Form(""), csrf: str = Form(""),
             s=Depends(kraver_inloggning)):
    kolla_csrf(s, csrf)
    l = min_liga(liga_id, s)
    try:
        labb().makulera(liga_id, s["anvandare_id"], order_id)
    except Fel as e:
        return oversikt_med_fel(request, l, s, str(e))
    return RedirectResponse(tillbaka_till(liga_id, tillbaka, "makulerad"), status_code=303)


@app.get("/liga/{liga_id}/topplista", response_class=HTMLResponse)
def topplista_sida(request: Request, liga_id: str, period: str = "alla", s=Depends(kraver_inloggning)):
    l = min_liga(liga_id, s)
    namn = labb().smeknamn()
    serier = vy.index_serier(l, namn, s["anvandare_id"])
    t, profiler = labb().tillstand(), marknadsdata.las_profiler(labb().db)
    return sida(request, "topplista.html", s, liga=l, tl=topplista_vy(l, period), aktiv="topplista", serier=serier,
                perioder={k: v[0] for k, v in PERIODER.items()},
                matarlistor={g: [(a, namn.get(a, "?"), m) for a, m in rader]
                             for g, rader in sektorer.matarlistor(l, t, profiler).items()},
                matarnamn={g: v[0] for g, v in sektorer.MATARE.items()},
                kategorier={k: v[0] for k, v in sektorer.KATEGORIER.items()},
                sektorbidrag=[(a, namn.get(a, "?"), sektorer.per_sektor(l, t, profiler, a))
                              for a, _ in sorted(l.deltagare.items(), key=lambda x: namn.get(x[0], "").lower())],
                live=live_vy(l, s, False),
                graf=graf.linje(serier, format="index", etikett="Portföljvärde som index, start = 100",
                                fmt=lambda v: tal(v, 0), fmt_x=datum))


@app.get("/liga/{liga_id}/overfor", response_class=HTMLResponse)
def overfor_sida(request: Request, liga_id: str, s=Depends(kraver_inloggning), fel: str | None = None,
                 status: int = 200):
    l = min_liga(liga_id, s)
    if not l.parametrar.get("overforingar"):
        raise HTTPException(404, "Ligan har inga överföringar.")
    namn = labb().smeknamn()
    borttagna = {r["id"] for r in labb().db.execute("SELECT id FROM anvandare WHERE borttagen IS NOT NULL")}
    mottagare = sorted(((a, namn.get(a, "?")) for a in l.deltagare if a != s["anvandare_id"] and a not in borttagna),
                       key=lambda x: x[1].lower())
    t = labb().nasta_alla(l)
    return sida(request, "overfor.html", s, status=status, fel=fel, liga=l, aktiv="oversikt", mottagare=mottagare,
                kassa=l.deltagare[s["anvandare_id"]].kassa, overforingar=mina_overforingar(l, s["anvandare_id"]),
                nasta=t, nasta_ordertid=lokal(t.ordertid(l.minuter_fore)) if t else None,
                nasta_stangning=lokal(t.stangning()) if t else None, ny_id="t_" + secrets.token_hex(8))


@app.post("/liga/{liga_id}/overfor")
def overfor(request: Request, liga_id: str, till: str = Form(""), belopp: str = Form(""),
            overforing_id: str = Form(""), csrf: str = Form(""), s=Depends(kraver_inloggning)):
    kolla_csrf(s, csrf)
    min_liga(liga_id, s)
    try:
        labb().overfor(liga_id, s["anvandare_id"], till, belopp, overforing_id or None)
    except Fel as e:
        return overfor_sida(request, liga_id, s, fel=str(e), status=400)
    return RedirectResponse(f"/liga/{liga_id}/overfor?ok=overford", status_code=303)


@app.get("/liga/{liga_id}/regler", response_class=HTMLResponse)
def regler_sida(request: Request, liga_id: str, s=Depends(kraver_inloggning)):
    l = min_liga(liga_id, s)
    return sida(request, "regler.html", s, liga=l, aktiv="regler")


def aktielista(l: Liga) -> list[dict]:
    t = labb().tillstand()
    kurser = vy.kurser_alla(t)
    nyckeltal = marknadsdata.las_nyckeltal(labb().db)
    fx = vy.valutakurser(t)
    sdag = {m: (n.datum if (n := labb().nasta(l, m)) else l.slut) for m in l.marknader}
    ut = []
    for ticker, a in sorted(l.universum.items()):
        k = kurser.get(ticker) or vy.Kurs(None, None, None)
        n = nyckeltal.get(ticker, {})
        m, v = a.get("marknad", "STO"), a.get("valuta", "SEK")
        ut.append({"ticker": ticker, "namn": a["namn"], "isin": a["isin"], "marknad": m, "valuta": v,
                   "kurs": k.kurs, "dag": k.forandring, "kurs_sek": k.kurs * fx[v] if k.kurs and v in fx else None,
                   "spread_bps": t.spread_bps(l, ticker, sdag[m]), "borsvarde": n.get("borsvarde"), "pe": n.get("pe"),
                   "n": n})
    return ut


# Sortering: (namn, värde ur raden, störst först, kolumnens rubrik, format). Saknade värden hamnar sist.
SORTERINGAR = {
    "storst": ("Störst", lambda a: a["borsvarde"], True, "Börsvärde", "mdkr"),
    "upp": ("Upp mest", lambda a: a["dag"], True, "Börsvärde", "mdkr"),
    "ned": ("Ned mest", lambda a: a["dag"], False, "Börsvärde", "mdkr"),
    "pe": ("Lägst P/E", lambda a: a["n"].get("pe"), False, "P/E", "x"),
    "evebit": ("Lägst EV/EBIT", lambda a: a["n"].get("ev_ebit"), False, "EV/EBIT", "x"),
    "roic": ("Högst ROIC", lambda a: a["n"].get("roic"), True, "ROIC", "procent"),
    "direkt": ("Högst direktavk.", lambda a: a["n"].get("direktavkastning"), True, "Direktavk.", "procent"),
    "tillvaxt": ("Mest tillväxt", lambda a: a["n"].get("oms_tillvaxt_ar"), True, "Tillväxt", "tecken"),
    "namn": ("Namn", lambda a: a["namn"].lower(), False, "Börsvärde", "mdkr"),
}


# Värden som nästan alltid beror på engångsposter eller bolagstyp (investmentbolag, milstolpsintäkter).
# De visas, men sorteras sist så att de inte toppar listan.
EXTREM = {
    "pe": lambda v, n: n.get("engangspost") or v < 3,
    "peg": lambda v, n: n.get("engangspost"),
    "roe": lambda v, n: n.get("engangspost"),
    "vinstmarginal": lambda v, n: n.get("engangspost"),
    "roic": lambda v, n: n.get("engangspost") or v > 3,
    "oms_tillvaxt_ar": lambda v, n: v > 3,
    "ev_ebit": lambda v, n: v < 1,
}


def extrem(nyckel: str, n: dict) -> bool:
    v = n.get(nyckel)
    return v is not None and nyckel in EXTREM and bool(EXTREM[nyckel](v, n))


# Perioder i kalenderdagar, som hos mäklarna: "1 år" = från samma datum i fjol.
INTERVALL = {"1m": ("1 mån", 30), "3m": ("3 mån", 91), "6m": ("6 mån", 182), "1a": ("1 år", 365), "2a": ("2 år", 730)}
TOLERANS_DAGAR = 5  # helger och helgdagar i början av perioden

# (grupp, [(nyckel, namn, format, förklaring)]). Format: x = multipel, procent, tecken = procent med +/−,
# mdkr = belopp i SEK, pris = i aktiens valuta. Definitionerna står i marknad.py.
NYCKELTAL = [
    ("Värdering", [
        ("pe", "P/E", "x", "Kurs delad med vinst per aktie senaste 12 månaderna."),
        ("peg", "P/EG", "x", "P/E delat med vinsttillväxten i procent senaste helåret. Bara vid positiv tillväxt."),
        ("ps", "P/S", "x", "Börsvärde delat med omsättningen senaste 12 månaderna."),
        ("pek", "P/B (P/EK)", "x", "Börsvärde delat med eget kapital."),
        ("ev_ebit", "EV/EBIT", "x", "Företagsvärde (börsvärde + nettoskuld) delat med rörelseresultatet, 12 mån."),
        ("direktavkastning", "Direktavkastning", "procent", "Utdelningar senaste 12 månaderna delat med kursen."),
        ("borsvarde", "Börsvärde", "mdkr", "Kurs gånger antal aktier, i kronor."),
        ("ev", "Företagsvärde (EV)", "mdkr", "Börsvärde plus nettoskuld, i kronor."),
    ]),
    ("Lönsamhet", [
        ("bruttomarginal", "Bruttomarginal", "procent", "Bruttoresultat delat med omsättning, 12 mån."),
        ("rorelsemarginal", "Rörelsemarginal", "procent", "Rörelseresultat (EBIT) delat med omsättning, 12 mån."),
        ("vinstmarginal", "Vinstmarginal", "procent", "Nettoresultat delat med omsättning, 12 mån."),
        ("roe", "ROE", "procent", "Avkastning på eget kapital: nettoresultat 12 mån delat med eget kapital."),
        ("roce", "ROCE", "procent", "Avkastning på sysselsatt kapital: EBIT delat med totala tillgångar minus "
                                     "kortfristiga skulder."),
        ("roic", "ROIC", "procent", "Avkastning på investerat kapital: EBIT efter skatt delat med investerat kapital."),
    ]),
    ("Tillväxt", [
        ("oms_tillvaxt_kvartal", "Omsättning, kvartal", "tecken", "Senaste kvartalet mot samma kvartal i fjol."),
        ("oms_tillvaxt_ar", "Omsättning, helår", "tecken", "Senaste räkenskapsåret mot året före."),
        ("vinst_tillvaxt_ar", "Vinst per aktie, helår", "tecken", "Senaste räkenskapsåret mot året före."),
    ]),
    ("Finansiell styrka", [
        ("nettoskuld_ebitda", "Nettoskuld/EBITDA", "x", "Skulder minus kassa, delat med EBITDA 12 mån. "
                                                        "Negativt betyder nettokassa."),
        ("soliditet", "Soliditet", "procent", "Eget kapital delat med totala tillgångar."),
    ]),
    ("Aktien", [
        ("vinst_per_aktie", "Vinst per aktie, 12 mån", "pris", ""),
        ("utdelning_12m", "Utdelning, 12 mån", "pris", ""),
        ("hogsta_52v", "Högsta 52 veckor", "pris", ""),
        ("lagsta_52v", "Lägsta 52 veckor", "pris", ""),
    ]),
]


KOLUMN = {"storst": "borsvarde", "upp": "borsvarde", "ned": "borsvarde", "namn": "borsvarde", "pe": "pe",
          "evebit": "ev_ebit", "roic": "roic", "direkt": "direktavkastning", "tillvaxt": "oms_tillvaxt_ar"}


@dataclass(frozen=True)
class Villkor:
    """Ett nyckeltal i screeningen: högt eller lågt är bra, med en valfri gräns i visningsenhet
    (15 betyder 15 % för procenttal och 15 mdkr för belopp)."""
    nyckel: str
    hog: bool
    grans: float | None = None

    @property
    def format(self) -> str:
        return SKARMBARA[self.nyckel][1]

    @property
    def namn(self) -> str:
        return SKARMBARA[self.nyckel][0]

    @property
    def kort(self) -> str:
        return KORTNAMN.get(self.nyckel, self.namn)

    def klarar(self, v: float) -> bool:
        if self.grans is None:
            return True
        g = self.grans * SKALA[self.format]
        return v >= g if self.hog else v <= g

    def text(self) -> str:
        t = f"{self.kort} {'högt' if self.hog else 'lågt'}"
        if self.grans is not None:
            enhet = ENHET[self.format]
            t += f" {'≥' if self.hog else '≤'} {f'{self.grans:g}'.replace('.', ',').replace('-', '−')}" + \
                (f" {enhet}" if enhet else "")
        return t


# Nyckeltal som går att jämföra mellan aktier (inte belopp i aktiens egen valuta).
SKARMBAR = [(grupp, [(n, namn, fmt) for n, namn, fmt, _ in rader if fmt != "pris"]) for grupp, rader in NYCKELTAL]
SKARMBARA = {n: (namn, fmt) for _, rader in SKARMBAR for n, namn, fmt in rader}
KORTNAMN = {"direktavkastning": "Direktavk.", "borsvarde": "Börsvärde", "ev": "EV", "pek": "P/B",
            "bruttomarginal": "Bruttomarg.", "rorelsemarginal": "Rörelsemarg.", "vinstmarginal": "Vinstmarg.",
            "oms_tillvaxt_kvartal": "Oms. kvartal", "oms_tillvaxt_ar": "Oms. helår", "vinst_tillvaxt_ar": "Vinst helår",
            "nettoskuld_ebitda": "ND/EBITDA"}
SKALA = {"x": 1, "procent": 0.01, "tecken": 0.01, "mdkr": 1e9}
ENHET = {"x": "", "procent": "%", "tecken": "%", "mdkr": "mdkr"}


def las_villkor(params) -> tuple[list[Villkor], list[str]]:
    villkor, fel = [], []
    for n, (namn, _) in SKARMBARA.items():
        if params.get(n) not in ("hog", "lag"):
            continue
        text = params.get(f"{n}_grans", "").strip().replace(" ", "").replace(",", ".").replace("−", "-").rstrip("%")
        grans = None
        if text:
            try:
                grans = float(text)
                if not math.isfinite(grans):
                    raise ValueError
            except ValueError:
                fel.append(f"Gränsen för {namn} är inte ett tal.")
        villkor.append(Villkor(n, params[n] == "hog", grans))
    return villkor, fel


def fraga(villkor: list[Villkor], **extra: str) -> str:
    par = [(k, v) for k, v in extra.items() if v]
    for v in villkor:
        par.append((v.nyckel, "hog" if v.hog else "lag"))
        if v.grans is not None:
            par.append((f"{v.nyckel}_grans", f"{v.grans:g}"))
    return urlencode(par)


def screena(urval: list[dict], villkor: list[Villkor]) -> tuple[list[dict], int]:
    """Aktier som har alla nyckeltalen och klarar gränserna, i sammanvägd rangordning: varje
    nyckeltal ger en placering (0 = sämst, 1 = bäst) och listan sorteras efter snittet.
    Extremvärden klarar gränserna men hamnar sist. Svarar också med antalet som saknar något nyckeltal."""
    med, saknas = [], 0
    for a in urval:
        varden = [a["n"].get(v.nyckel) for v in villkor]
        if any(x is None for x in varden):
            saknas += 1
        elif all(v.klarar(x) for v, x in zip(villkor, varden)):
            med.append(a)
    rimliga = [a for a in med if not any(extrem(v.nyckel, a["n"]) for v in villkor)]
    poang = {a["ticker"]: 0.0 for a in rimliga}
    for v in villkor:
        ordnade = sorted(rimliga, key=lambda a: a["n"][v.nyckel], reverse=not v.hog)
        for i, a in enumerate(ordnade):
            poang[a["ticker"]] += i / max(len(ordnade) - 1, 1)
    rimliga.sort(key=lambda a: (-poang[a["ticker"]], a["namn"].lower()))
    return rimliga + [a for a in med if a not in rimliga], saknas


@app.get("/liga/{liga_id}/aktier", response_class=HTMLResponse)
def aktier_sida(request: Request, liga_id: str, sortera: str = "", marknad: str = "",
                s=Depends(kraver_inloggning)):
    l = min_liga(liga_id, s)
    villkor, fel = las_villkor(request.query_params)
    if marknad not in l.marknader:
        marknad = ""
    if sortera not in SORTERINGAR and not (villkor and sortera == "sammanvagt"):
        sortera = "sammanvagt" if villkor else "storst"
    if not fel and any(v == "" for _, v in request.query_params.multi_items()):
        # Formuläret skickar med tomma fält; adressen ska bara innehålla det som används.
        q = request.query_params.get("q", "")
        return RedirectResponse(f"{request.url.path}?{fraga(villkor, marknad=marknad, q=q)}", status_code=303)
    urval = [a for a in aktielista(l) if not marknad or a["marknad"] == marknad]
    saknas = 0
    if villkor:
        urval, saknas = screena(urval, villkor)
    if sortera == "sammanvagt":
        aktier = urval
    else:
        _, nyckel, omvant, _, _ = SORTERINGAR[sortera]
        rimliga = [a for a in urval if nyckel(a) is not None and not extrem(KOLUMN[sortera], a["n"])]
        aktier = sorted(rimliga, key=nyckel, reverse=omvant) + [a for a in urval if a not in rimliga]
    _, _, _, rubrik, fmt = SORTERINGAR.get(sortera, SORTERINGAR["storst"])
    sorteringar = ({"sammanvagt": "Sammanvägt"} if villkor else {}) | {k: v[0] for k, v in SORTERINGAR.items()}
    mina = set(l.deltagare[s["anvandare_id"]].innehav)
    t = labb().tillstand()
    dagar = vy.handelsdagar_med_kurser(t)
    return sida(request, "aktier.html", s, status=400 if fel else 200, fel=" ".join(fel) or None,
                liga=l, aktier=aktier, mina=mina, sortera=sortera, marknad=marknad,
                kolumn=KOLUMN.get(sortera, "borsvarde"), kolumn_rubrik=rubrik, kolumn_format=fmt,
                sorteringar=sorteringar, kursdag=dagar[-1] if dagar else None, aktiv="aktier",
                villkor=villkor, saknas=saknas, skarmbar=SKARMBAR, enhet=ENHET,
                valda={v.nyckel: v for v in villkor}, villkorsfraga=fraga(villkor),
                utan={v.nyckel: fraga([w for w in villkor if w != v], marknad=marknad) for v in villkor},
                extremnyckel=any(v.nyckel in EXTREM for v in villkor) or sortera in ("pe", "tillvaxt", "roic", "evebit"))


def senaste_kurs(l: Liga, ticker: str) -> dict | None:
    """I ligor med löpande fyllning: senaste kursen under dagen (Yahoo, cachad två minuter), så att
    priset man ser ligger nära det man får. Oslo är cirka 15 minuter fördröjt hos Yahoo."""
    sym = l.universum[ticker].get("yahoo")
    if not l.lopande or not sym:
        return None
    v = livekurser.hamta({sym}).get(sym)
    if not v or not v[1]:
        return None
    from datetime import datetime, timezone
    return {"kurs": Decimal(str(v[0])), "tid": datetime.fromtimestamp(v[1], timezone.utc).isoformat()}


@app.get("/liga/{liga_id}/aktie/{ticker}", response_class=HTMLResponse)
def aktie_sida(request: Request, liga_id: str, ticker: str, intervall: str = "3m", s=Depends(kraver_inloggning)):
    l = min_liga(liga_id, s)
    if ticker not in l.universum:
        raise HTTPException(404, "Aktien finns inte i ligans urval.")
    if intervall not in INTERVALL:
        intervall = "3m"
    aid = s["anvandare_id"]
    t = labb().tillstand()
    k = vy.kurs(t, ticker)
    md = marknadsdata.las(labb().db, ticker) or {}
    historik = [tuple(p) for p in md.get("historik") or []]
    registrerade = [(d.isoformat(), float(t.kurser[d][ticker]["stangning"])) for d in vy.handelsdagar_med_kurser(t)
                    if ticker in t.kurser[d]]
    if k.dag:
        historik = [p for p in historik if p[0] <= k.dag.isoformat()]
    sista = historik[-1][0] if historik else ""
    historik += [p for p in registrerade if p[0] > sista]
    # Bara perioder som historiken faktiskt täcker; annars visas den verkliga starten ("sedan 28 okt").
    slutdag = date.fromisoformat(historik[-1][0]) if historik else None
    tacker = {n: bool(historik) and date.fromisoformat(historik[0][0]) <= slutdag - timedelta(days=d - TOLERANS_DAGAR)
              for n, (_, d) in INTERVALL.items()}
    if historik and not tacker[intervall]:
        intervall = max((n for n in INTERVALL if tacker[n]), key=lambda n: INTERVALL[n][1], default=intervall)
    fran = (slutdag - timedelta(days=INTERVALL[intervall][1])).isoformat() if slutdag else ""
    punkter = [p for p in historik if p[0] >= fran] or historik
    if len(punkter) < len(historik):
        punkter = historik[historik.index(punkter[0]) - 1:]  # sista stängningen före periodens start som bas
    period = (punkter[-1][1] / punkter[0][1] - 1) if len(punkter) > 1 and punkter[0][1] else None
    period_text = INTERVALL[intervall][0] if tacker.get(intervall) else (f"sedan {datum(punkter[0][0])}" if punkter else "")
    marknad, valuta = l.marknad(ticker), l.valuta(ticker)
    nasta = labb().nasta(l, marknad)
    spread = t.spread_bps(l, ticker, nasta.datum if nasta else l.slut)
    fx = vy.valutakurser(t).get(valuta)
    rad = next((r for r in vy.innehav(l, aid, t, {ticker: k}) if r["ticker"] == ticker), None)
    nyckeltal = md.get("nyckeltal") or {}
    return sida(
        request, "aktie.html", s, liga=l, aktiv="aktier", ticker=ticker, aktie=l.universum[ticker], k=k,
        intervall=intervall, intervaller={n: v[0] for n, v in INTERVALL.items()}, period=period,
        period_text=period_text, tacker=tacker,
        graf=graf.linje([{"namn": ticker, "punkter": punkter, "klass": "s0"}], format="pris",
                        ton="ned" if period is not None and period < 0 else "upp", etikett=f"Kurs för {ticker}",
                        fmt=lambda v: tal(v, 2 if v < 1000 else 0), fmt_x=datum),
        engangspost=nyckeltal.get("engangspost"),
        nyckeltal=[(grupp, [(namn, nyckeltal.get(n), typ, forkl) for n, namn, typ, forkl in rader]
                    + ([("Omsatt per dag, 20 d", vy.omsattning_sek(t, ticker, fx), "mdkr",
                         "Median av daglig omsättning, som ligans spreadmodell använder."),
                        ("Spread enligt ligan", float(spread) / 10000, "procent2", "Modellerad skillnad mellan "
                         "köp- och säljkurs. Halva betalar du som slippage.")] if grupp == "Aktien" else []))
                   for grupp, rader in NYCKELTAL],
        marknad_hamtad=md.get("hamtad"),
        profil=md.get("profil") or {}, sektor_sv=sektorer.SEKTORER.get((md.get("profil") or {}).get("sektor", ""), ""),
        kategori=sektorer.KATEGORIER.get(sektorer.kategori({ticker: md.get("profil") or {}}, ticker) or "", ("",))[0],
        rad=rad, kassa=l.deltagare[aid].kassa, spread=spread, nasta=nasta,
        ordertid=lokal(nasta.ordertid(l.minuter_fore)) if nasta and not l.lopande else None,
        ordertid_iso=nasta.ordertid(l.minuter_fore).isoformat() if nasta and not l.lopande else None,
        senast=senaste_kurs(l, ticker), avnoterad=ticker in l.avnoterade,
        forsegling=labb().forsegling_info(l, marknad), courtage_bps=l.parametrar["kostnader"]["courtage_bps"],
        marknad=marknad, valuta=valuta, fx=fx, vaxling_bps=l.parametrar["kostnader"].get("vaxling_bps", "0"),
        mina_oppna=[o for o in l.ordrar.values() if o.anvandare_id == aid and o.status == "oppen"
                    and (o.ticker == ticker or (o.forseglad and not o.ticker))])


@app.get("/liga/{liga_id}/historik", response_class=HTMLResponse)
def historik_sida(request: Request, liga_id: str, s=Depends(kraver_inloggning)):
    l = min_liga(liga_id, s)
    ordrar = sorted((o for o in l.ordrar.values() if o.anvandare_id == s["anvandare_id"]), key=lambda o: -o.nr)
    return sida(request, "historik.html", s, liga=l, ordrar=ordrar, aktiv="historik", varden=[
        (d, v[s["anvandare_id"]]) for d, v, _ in l.varden if s["anvandare_id"] in v][::-1],
        overforingar=mina_overforingar(l, s["anvandare_id"]))


def mina_kvitton(l: Liga, anvandare_id: str) -> list[dict]:
    nr = {o.nr for o in l.ordrar.values() if o.anvandare_id == anvandare_id}
    nr |= {o.nr for o in l.overforingar.values() if o.fran == anvandare_id}
    return [{"order_id": h.data.get("order_id") or h.data.get("overforing_id"), "nr": h.nr, "tid": h.tid,
             "hash": h.hash, "innehall": h.innehall, "data": h.data} for h in kedja.alla(labb().db) if h.nr in nr]


@app.get("/liga/{liga_id}/kvitton.json")
def kvitton(liga_id: str, s=Depends(kraver_inloggning)):
    l = min_liga(liga_id, s)
    return JSONResponse(mina_kvitton(l, s["anvandare_id"]),
                        headers={"Content-Disposition": f'attachment; filename="kvitton-{liga_id}.json"'})


@app.get("/liga/{liga_id}/export.json")
def export(liga_id: str, s=Depends(kraver_inloggning)):
    min_liga(liga_id, s)
    return Response(json.dumps(granskning.exportera(labb(), liga_id, s["anvandare_id"]), ensure_ascii=False),
                    media_type="application/json",
                    headers={"Content-Disposition": f'attachment; filename="export-{liga_id}.json"'})


def konto_vy(request: Request, s, ny_nyckel: str | None = None, fel: str | None = None) -> HTMLResponse:
    nycklar = labb().db.execute("SELECT * FROM api_nyckel WHERE anvandare_id = ? AND aterkallad IS NULL ORDER BY id",
                                (s["anvandare_id"],)).fetchall()
    return sida(request, "konto.html", s, status=400 if fel else 200, nycklar=nycklar, ny_nyckel=ny_nyckel, fel=fel)


@app.get("/konto", response_class=HTMLResponse)
def konto_sida(request: Request, s=Depends(kraver_inloggning)):
    # Den nya nyckeln visas bara i svaret på POST, aldrig via en adress som någon annan kan skicka.
    return konto_vy(request, s)


@app.post("/konto/nyckel")
def ny_nyckel(request: Request, namn: str = Form(""), csrf: str = Form(""), s=Depends(kraver_inloggning)):
    kolla_csrf(s, csrf)
    nyckel = labb().ny_api_nyckel(s["anvandare_id"], namn.strip())
    return konto_vy(request, s, ny_nyckel=nyckel)


@app.post("/konto/nyckel/{nyckel_id}/aterkalla")
def aterkalla(nyckel_id: int, csrf: str = Form(""), s=Depends(kraver_inloggning)):
    kolla_csrf(s, csrf)
    labb().aterkalla_api_nyckel(s["anvandare_id"], nyckel_id)
    return RedirectResponse("/konto?ok=nyckel", status_code=303)


@app.post("/konto/losenord")
def byt_losenord(request: Request, nuvarande: str = Form(""), nytt: str = Form(""), nytt2: str = Form(""),
                 csrf: str = Form(""), s=Depends(kraver_inloggning)):
    kolla_csrf(s, csrf)
    try:
        labb().logga_in(s["smeknamn"], nuvarande)
        if nytt != nytt2:
            raise Fel("De nya lösenorden är inte lika.")
        labb().byt_losenord(s["anvandare_id"], nytt)
    except Fel as e:
        return konto_vy(request, s, fel=str(e))
    return satt_session(RedirectResponse("/konto?ok=losen", status_code=303), s["anvandare_id"])


@app.post("/konto/ta-bort")
def ta_bort(request: Request, bekrafta: str = Form(""), csrf: str = Form(""), s=Depends(kraver_inloggning)):
    kolla_csrf(s, csrf)
    if bekrafta != s["smeknamn"]:
        return konto_vy(request, s, fel="Skriv ditt smeknamn för att bekräfta.")
    labb().ta_bort_konto(s["anvandare_id"])
    return rensa_session(RedirectResponse("/", status_code=303))


@app.get("/aterstall/{kod}", response_class=HTMLResponse)
def aterstall_sida(request: Request, kod: str):
    return sida(request, "aterstall.html", kod=kod)


@app.post("/aterstall/{kod}")
def aterstall(request: Request, kod: str, nytt: str = Form(""), nytt2: str = Form("")):
    try:
        if nytt != nytt2:
            raise Fel("Lösenorden är inte lika.")
        aid = labb().anvand_aterstallning(kod, nytt)
    except Fel as e:
        return sida(request, "aterstall.html", status=400, kod=kod, fel=str(e))
    return satt_session(RedirectResponse("/", status_code=303), aid)


@app.get("/om", response_class=HTMLResponse)
def om(request: Request):
    return sida(request, "om.html", inloggad(request))


@app.get("/api", response_class=HTMLResponse)
def api_dok(request: Request):
    return sida(request, "api.html", inloggad(request), bas=labb().konfig.bas_url)


# ---------- API ----------


def api_anvandare(request: Request) -> str:
    auth = request.headers.get("authorization", "")
    if not auth.lower().startswith("bearer "):
        raise HTTPException(401, "Ange Authorization: Bearer <API-nyckel>.")
    aid = labb().api_anvandare(auth[7:].strip())
    if aid is None:
        raise HTTPException(401, "Ogiltig eller återkallad API-nyckel.")
    return aid


def api_liga(liga_id: str, aid: str) -> Liga:
    try:
        l = labb().liga(liga_id)
    except Fel:
        raise HTTPException(404, "Ligan finns inte.")
    if aid not in l.deltagare:
        raise HTTPException(403, "Du är inte med i ligan.")
    return l


class OrderIn(BaseModel):
    ticker: str
    sida: str
    antal: int
    ref: str = ""


class OverforingIn(BaseModel):
    till: str  # smeknamn
    belopp: str


class OrdrarIn(BaseModel):
    ordrar: list[OrderIn]


class ForsegladIn(BaseModel):
    order_id: str
    runda: int
    chiffer: str
    marknad: str = "STO"


class ForsegladeIn(BaseModel):
    ordrar: list[ForsegladIn]


def _liga_json(l: Liga) -> dict:
    p = {k: v for k, v in l.parametrar.items() if k != "universum"}
    t = labb().tillstand()
    marknader = {}
    for m in l.marknader:
        n = labb().nasta(l, m)
        marknader[m] = {"nasta_tillfalle": n.nyckel if n else None,
                        "ordertid": n.ordertid(l.minuter_fore).isoformat() if n else None,
                        "forsegling": labb().forsegling_info(l, m)}
    return {"liga_id": l.id, "namn": l.namn, "parametrar": p, "parametrar_hash": l.parametrar_hash,
            "antal_aktier": len(l.universum), "marknader": marknader,
            "valutakurser": {k: str(v) for k, v in vy.valutakurser(t).items()},
            "nasta_tillfalle": marknader[l.huvudmarknad]["nasta_tillfalle"],
            "ordertid": marknader[l.huvudmarknad]["ordertid"]}


@app.get("/api/v1/ligor")
def api_ligor(aid: str = Depends(api_anvandare)):
    return [_liga_json(l) for l in labb().mina_ligor(aid)]


@app.get("/api/v1/ligor/{liga_id}")
def api_liga_info(liga_id: str, aid: str = Depends(api_anvandare)):
    return _liga_json(api_liga(liga_id, aid))


@app.get("/api/v1/ligor/{liga_id}/aktier")
def api_aktier(liga_id: str, aid: str = Depends(api_anvandare)):
    """Ligans aktieurval med senaste registrerade stängningskurs och modellerad spread för nästa tillfälle."""
    l = api_liga(liga_id, aid)
    profiler = marknadsdata.las_profiler(labb().db)
    return [dict(a, kurs=str(a["kurs"]) if a["kurs"] is not None else None, spread_bps=str(a["spread_bps"]),
                 kurs_sek=str(a["kurs_sek"]) if a["kurs_sek"] is not None else None,
                 sektor=(profiler.get(a["ticker"]) or {}).get("sektor"),
                 bransch=(profiler.get(a["ticker"]) or {}).get("bransch"))
            for a in aktielista(l)]


@app.get("/api/v1/kurser")
def api_kurser(fran: date | None = None, ticker: str | None = None, aid: str = Depends(api_anvandare)):
    """Registrerade stängningskurser och volymer (samma som motorn använder), alla marknader per datum."""
    t = labb().tillstand()
    ut = {}
    for d in sorted(t.kurser):
        # Metadata ligger per datum och marknad; en dag utan handel på alla marknader har inga kurser.
        if fran and d < fran or not t.kurser[d]:
            continue
        k = t.kurser[d]
        ut[d.isoformat()] = {ticker: k[ticker]} if ticker and ticker in k else ({} if ticker else k)
    return ut


@app.get("/api/v1/kursmeta")
def api_kursmeta(fran: date | None = None, aid: str = Depends(api_anvandare)):
    """Per datum och marknad: utdelningar och splittar (x-dag = datum), valutakurser (SEK per enhet),
    om börsen var stängd, handelns slut och källans råa svar (SHA-256). Samma som motorn använder."""
    t = labb().tillstand()
    ut: dict[str, dict] = {}
    for (d, m), meta in sorted(t.kursmeta.items()):
        if fran and d < fran:
            continue
        ut.setdefault(d.isoformat(), {})[m] = {k: meta.get(k) for k in (
            "utdelningar", "splittar", "valutor", "ingen_handel", "handelns_slut", "senast_handlad", "kalla",
            "ra_sha256") if meta.get(k) is not None}
    return ut


@app.get("/api/v1/ligor/{liga_id}/portfolj")
def api_portfolj(liga_id: str, aid: str = Depends(api_anvandare)):
    v = liga_vy(api_liga(liga_id, aid), aid)
    return {"kassa": str(v["kassa"]), "varde": str(v["varde"]), "kursdag": str(v["kursdag"]) if v["kursdag"] else None,
            "avkastning": v["avkastning"], "overfort": str(v["overfort"]),
            "innehav": [{"ticker": i["ticker"], "antal": i["antal"], "kurs": str(i["kurs"]), "varde": str(i["varde"])}
                        for i in v["innehav"]]}


@app.get("/api/v1/ligor/{liga_id}/order")
def api_ordrar(liga_id: str, status: str | None = None, aid: str = Depends(api_anvandare)):
    l = api_liga(liga_id, aid)
    return [o.som_dict() for o in sorted(l.ordrar.values(), key=lambda o: o.nr)
            if o.anvandare_id == aid and (status is None or o.status == status)]


@app.post("/api/v1/ligor/{liga_id}/order")
def api_lagg_order(liga_id: str, body: OrdrarIn, aid: str = Depends(api_anvandare)):
    """Lägg 1–500 order på en gång (allt eller inget). Svaret är kvitton: spara dem."""
    api_liga(liga_id, aid)
    try:
        kv = labb().lagg_ordrar(liga_id, aid, [o.model_dump() for o in body.ordrar], "api")
    except Fel as e:
        raise HTTPException(400, str(e))
    return {"kvitton": [k.som_dict() for k in kv]}


@app.post("/api/v1/ligor/{liga_id}/forseglade")
def api_forseglade(liga_id: str, body: ForsegladeIn, aid: str = Depends(api_anvandare)):
    """Förseglade order (tlock mot drand quicknet, runda enligt `forsegling` i ligans info)."""
    api_liga(liga_id, aid)
    try:
        kv = labb().lagg_forseglade(liga_id, aid, [o.model_dump() for o in body.ordrar], "api")
    except Fel as e:
        raise HTTPException(400, str(e))
    return {"kvitton": [k.som_dict() for k in kv]}


@app.delete("/api/v1/ligor/{liga_id}/order/{order_id}")
def api_makulera(liga_id: str, order_id: str, aid: str = Depends(api_anvandare)):
    api_liga(liga_id, aid)
    try:
        h = labb().makulera(liga_id, aid, order_id)
    except Fel as e:
        raise HTTPException(400, str(e))
    return {"nr": h.nr, "hash": h.hash}


@app.get("/api/v1/ligor/{liga_id}/overforingar")
def api_overforingar(liga_id: str, aid: str = Depends(api_anvandare)):
    """Dina överföringar, in och ut."""
    return mina_overforingar(api_liga(liga_id, aid), aid)


@app.post("/api/v1/ligor/{liga_id}/overforingar")
def api_overfor(liga_id: str, body: OverforingIn, aid: str = Depends(api_anvandare)):
    """Skicka pengar till en annan deltagare (smeknamn). Genomförs vid nästa stängning."""
    l = api_liga(liga_id, aid)
    namn = labb().smeknamn()
    till = [a for a in l.deltagare if namn.get(a, "").lower() == body.till.strip().lower()]
    if len(till) != 1:
        raise HTTPException(400, "Ingen deltagare i ligan har det smeknamnet.")
    try:
        k = labb().overfor(liga_id, aid, till[0], body.belopp, kanal="api")
    except Fel as e:
        raise HTTPException(400, str(e))
    return {"kvitto": k.som_dict()}


@app.get("/api/v1/ligor/{liga_id}/topplista")
def api_topplista(liga_id: str, period: str = "alla", aid: str = Depends(api_anvandare)):
    tl = topplista_vy(api_liga(liga_id, aid), period)
    return {"preliminar": tl["preliminar"], "dagar": tl["dagar"],
            "rader": [dict(m.__dict__, smeknamn=n) for m, n in tl["rader"]]}


@app.get("/api/v1/ligor/{liga_id}/kvitton")
def api_kvitton(liga_id: str, aid: str = Depends(api_anvandare)):
    return mina_kvitton(api_liga(liga_id, aid), aid)


@app.get("/api/v1/ligor/{liga_id}/export")
def api_export(liga_id: str, aid: str = Depends(api_anvandare)):
    api_liga(liga_id, aid)
    return granskning.exportera(labb(), liga_id, aid)


@app.get("/halsa")
def halsa():
    h = kedja.huvud(labb().db)
    return {"version": __version__, "commit": COMMIT, "huvud": h.hash if h else None, "nr": h.nr if h else 0,
            "tid": nu().astimezone(STOCKHOLM).isoformat(timespec="seconds")}


