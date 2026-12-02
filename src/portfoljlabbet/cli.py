"""Kommandon för den som driver servern: labbet <kommando>."""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

import click

from portfoljlabbet import Fel, granskning, kedja
from portfoljlabbet.tjanst import Labb


def _labb() -> Labb:
    return Labb()


def _kor(f):
    try:
        return f()
    except Fel as e:
        click.echo(f"Fel: {e}", err=True)
        sys.exit(1)


@click.group()
def main():
    """Sharpe – simulator för aktieinvesteringar med påhittat kapital."""


@main.command()
def init():
    """Skapa datakatalog och databas."""
    labb = _labb()
    click.echo(f"Datakatalog: {labb.konfig.hem}")


@main.command("skapa-admin")
@click.argument("smeknamn")
def skapa_admin(smeknamn):
    """Skapa ett administratörskonto (frågar efter lösenord)."""
    losen = click.prompt("Lösenord (minst 10 tecken)", hide_input=True, confirmation_prompt=True)
    _kor(lambda: click.echo(_labb().skapa_anvandare(smeknamn, losen, admin=True)))


@main.group()
def universum():
    """Aktieurval."""


@universum.command("hamta")
@click.option("--marknad", type=click.Choice(["sto", "usa", "osl"]), default="sto")
@click.option("--namn", default=None)
def universum_hamta(marknad, namn):
    """Hämta urvalet och kontrollera symbolerna mot Yahoo.
    sto: Large Cap + Mid Cap från Nasdaq Nordic. usa: S&P 500 (Wikipedia) + Nasdaq-100 (Nasdaq).
    osl: de 60 mest omsatta på Oslo Børs (Wikipedia + omsättning från Yahoo)."""
    from portfoljlabbet import universum as u

    namn = namn or {"sto": "stockholm-large-mid", "usa": "usa-sp500-ndx100", "osl": "oslo-60"}[marknad]
    aktier = {"sto": u.hamta_nasdaq, "usa": u.hamta_usa, "osl": u.hamta_oslo}[marknad]()
    ok, fel = u.kontrollera_symboler(aktier)
    for a in fel:
        click.echo(f"Utan kurser hos Yahoo, utesluten: {a['ticker']} ({a['yahoo']})")
    kalla = {"sto": "Nasdaq Nordic", "usa": "Wikipedia (S&P 500) och Nasdaq (Nasdaq-100)",
             "osl": "Wikipedia och OSLO_EXTRA, de mest omsatta enligt Yahoo"}[marknad]
    click.echo(f"Sparad: {u.spara(namn, ok, kalla + ', kontrollerad mot Yahoo')} ({len(ok)} aktier)")


@main.group()
def liga():
    """Ligor."""


@liga.command("skapa")
@click.argument("fil", type=click.Path(exists=True, dir_okay=False, path_type=Path))
def liga_skapa(fil):
    """Skapa en liga ur en TOML-fil. Parametrarna låses i kedjan och kan inte ändras."""
    import tomllib

    from portfoljlabbet.tjanst import bygg_parametrar
    from portfoljlabbet.tid import idag_stockholm

    with open(fil, "rb") as f:
        p = _kor(lambda: bygg_parametrar(tomllib.load(f), idag_stockholm()))
    k = p["kostnader"]
    period = f"{p['start']} – {p['slut']}" if "slut" in p else f"från {p['start']}, ingen slutdag (öppen liga)"
    click.echo(f"{p['namn']}: {period}, startkapital {p['startkapital']} {p['valuta']}"
               + (", överföringar mellan deltagare tillåtna" if p.get("overforingar") else ""))
    click.echo(f"Aktier: {len(p['universum']['aktier'])} ({p['universum']['namn']})")
    click.echo(f"Courtage {k['courtage_bps']} punkter (minst {k['courtage_min_kr']} kr), slippage halv spread: "
               + ", ".join(f"≥{int(g) / 1e6:g} MSEK → {b}" for g, b in k["spread_nivaer"]))
    click.echo(f"Ordertid {p['fyllning']['minuter_fore']} min före stängning, riskfri ränta {p['riskfri_ranta_ar']}, "
               f"investeringskrav {p['min_investeringsgrad']}")
    if not click.confirm("Parametrarna kan aldrig ändras. Skapa ligan?"):
        return
    l = _kor(lambda: _labb().skapa_liga(fil))
    click.echo(f"Liga {l.id} skapad. Parametrarnas hash: {l.parametrar_hash}")
    click.echo(f"Bjud in: labbet liga inbjudan {l.id} --antal 4")


@liga.command("inbjudan")
@click.argument("liga_id")
@click.option("--antal", default=1)
@click.option("--dagar", default=14)
def liga_inbjudan(liga_id, antal, dagar):
    """Skapa engångslänkar för inbjudan."""
    for lank in _kor(lambda: _labb().skapa_inbjudningar(liga_id, antal, dagar)):
        click.echo(lank)


@liga.command("lista")
def liga_lista():
    labb = _labb()
    namn = labb.smeknamn()
    for l in labb.tillstand().ligor.values():
        click.echo(f"{l.id}  {l.namn}  {l.start} – {'' if l.oppen else l.slut}  deltagare: "
                   + ", ".join(namn.get(a, a) for a in l.deltagare))


@liga.command("topplista")
@click.argument("liga_id")
def liga_topplista(liga_id):
    labb = _labb()
    click.echo(granskning.topplista_text(labb.tillstand(), liga_id, labb.smeknamn()))


@main.command()
def tick():
    """Körs av systemd var femte minut: stänger ordertid, hämtar kurser, fyller, stämplar."""
    _kor(lambda: _labb().tick())


@main.command()
@click.option("--paus", default=1.0, help="Sekunder mellan anropen till Yahoo.")
@click.option("--kopiera-fran", type=click.Path(exists=True, dir_okay=False, path_type=Path),
              help="Kopiera i stället marknadsdatan från en annan instans databas (t.ex. till en provinstans).")
def marknadsdata(paus, kopiera_fran):
    """Hämta kurshistorik och nyckeltal för aktiesidorna (information, inte del av kedjan)."""
    from portfoljlabbet import marknad

    labb = _labb()
    if kopiera_fran:
        import sqlite3

        labb.db.execute(marknad.SCHEMA)
        kalla = sqlite3.connect(f"file:{kopiera_fran}?mode=ro", uri=True)
        rader = kalla.execute("SELECT ticker, hamtad, data FROM marknadsdata").fetchall()
        labb.db.executemany("INSERT OR REPLACE INTO marknadsdata VALUES (?, ?, ?)", rader)
        click.echo(f"{len(rader)} aktiers marknadsdata kopierade.")
        return
    aktier: list[dict] = []
    for l in labb.tillstand().ligor.values():
        if not l.slutfort():
            aktier += l.parametrar["universum"]["aktier"]
    if not aktier:
        from portfoljlabbet import Fel, universum as u
        for namn in ("stockholm-large-mid", "usa-sp500-ndx100", "oslo-60"):
            try:
                aktier += u.ladda(namn)
            except Fel:
                pass
    marknad.hamta(labb.db, {a["ticker"]: a["yahoo"] for a in aktier}, paus,
                  valutor_per_ticker={a["ticker"]: a.get("valuta", "SEK") for a in aktier})


@main.command()
@click.option("--verifiera/--utan-verifiering", "kor_verifiering", default=True)
def status(kor_verifiering):
    """Varje fyllningstillfälle i aktiva ligor: stängning, stämpel, kurser, fyllning."""
    from portfoljlabbet import kalender
    from portfoljlabbet.tid import STOCKHOLM, fran_iso, idag_stockholm

    labb = _labb()
    t = labb.tillstand()
    kl = lambda iso: fran_iso(iso).astimezone(STOCKHOLM).strftime("%H:%M:%S") if iso else "–"
    for l in t.ligor.values():
        oppna = sum(1 for o in l.ordrar.values() if o.status == "oppen")
        forseglade = sum(1 for o in l.ordrar.values() if o.forseglad and not o.oppnad and o.status == "oppen")
        click.echo(f"{l.namn} ({l.id}): {len(l.deltagare)} deltagare, {len(l.ordrar)} order "
                   f"({oppna} öppna, varav {forseglade} oöppnade förseglade), {len(l.varden)} värderade dagar")
        for tf in kalender.tillfallen(l.start, min(idag_stockholm(), l.slut), l.marknader):
            st = t.stangningar.get(tf.nyckel)
            stampel = min((tid for hnr, tid in t.stamplar if st and hnr >= st.nr), default=None)
            meta = t.kursmeta.get((tf.datum, tf.marknad))
            kurser = "–" if meta is None else "ingen handel" if meta.get("ingen_handel") else \
                f"{len(t.kurser.get(tf.datum, {}))} kurser" + "".join(f", {v} {x}" for v, x in (meta.get("valutor") or {}).items())
            fyll = "ej fylld än"
            if tf.nyckel in l.fyllda:
                d = next(kedja.alla(labb.db, l.fyllda[tf.nyckel] - 1)).data
                fyll = (f"giltig, {len(d['affarer'])} affärer" if d["giltig"] else f"OGILTIG: {d['orsak']}")
            click.echo(f"  {tf.nyckel:28s} stängd {kl(st.tid) if st else '–':8s}  stämpel {kl(stampel):8s}  "
                       f"{kurser:24s}  {fyll}")
    if kor_verifiering:
        problem = granskning.kontrollera_allt(labb, openssl=False)
        click.echo("Verifiering: allt stämmer." if not problem else f"Verifiering: {len(problem)} problem:")
        for p_ in problem:
            click.echo(f"  {p_}")


@main.command()
def stampla():
    """Tidsstämpla kedjans huvud nu."""
    h = _kor(lambda: _labb().stampla())
    click.echo(f"Stämplad: händelse {h.data['handelse']} {h.data['tid']}" if h else "Inget nytt att stämpla.")


@main.command()
@click.option("--openssl", is_flag=True, help="Kontrollera stämplarnas signaturer med openssl.")
@click.option("--tlock", is_flag=True, help="Öppna förseglade order på nytt via drand (kräver Node.js).")
def verifiera(openssl, tlock):
    """Räkna om hela kedjan, alla fyllningar, arkivet och stämplarna."""
    labb = _labb()
    problem = granskning.kontrollera_allt(labb, openssl, tlock)
    h = kedja.huvud(labb.db)
    click.echo(f"{h.nr if h else 0} händelser, huvud {h.hash if h else '-'}")
    for p in problem:
        click.echo(f"  PROBLEM: {p}")
    click.echo("Allt stämmer." if not problem else f"{len(problem)} problem.")
    sys.exit(1 if problem else 0)


@main.command("verifiera-export")
@click.argument("fil", type=click.Path(exists=True, dir_okay=False, path_type=Path))
@click.option("--kvitton", type=click.Path(exists=True, dir_okay=False, path_type=Path))
@click.option("--openssl", is_flag=True)
@click.option("--tlock", is_flag=True, help="Öppna förseglade order på nytt via drand (kräver Node.js).")
def verifiera_export(fil, kvitton, openssl, tlock):
    """Kontrollera en export (från ligasidan) och dina kvitton. Kräver ingen server."""
    export = json.loads(fil.read_text())
    kv = json.loads(kvitton.read_text()) if kvitton else None
    with tempfile.TemporaryDirectory() as tmp:
        problem, t = granskning.kontrollera_export(export, kv, openssl, Path(tmp), tlock)
    click.echo(f"{len(export['kedja'])} händelser kontrollerade, {len(kv or [])} kvitton.")
    for p in problem:
        click.echo(f"  PROBLEM: {p}")
    if export["liga_id"] in t.ligor:
        click.echo(granskning.topplista_text(t, export["liga_id"]))
    click.echo("Allt stämmer." if not problem else f"{len(problem)} problem.")
    sys.exit(1 if problem else 0)


@main.command()
@click.argument("smeknamn")
def aterstall(smeknamn):
    """Skapa en länk för nytt lösenord (loggas öppet i kedjan)."""
    click.echo(_kor(lambda: _labb().skapa_aterstallning(smeknamn)))


@main.command()
@click.option("--port", default=8080)
@click.option("--vard", default="127.0.0.1")
def webb(port, vard):
    """Starta webbservern (bakom Cloudflare Tunnel i drift)."""
    import uvicorn

    uvicorn.run("portfoljlabbet.webb.app:app", host=vard, port=port, access_log=False, proxy_headers=False)
