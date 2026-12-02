"""Granskning: export av kedjan för en ligamedlem, och kontroll av export och kvitton.

Exporten visar ligans händelser i klartext. Andras order, öppningar och makuleringar
syns först när orderns eget tillfälle har fyllts; en fyllning i Stockholm visar alltså
inte kvällens USA-order. Andra ligors händelser och kontohändelser för andra visas bara
som hashar – kedjan går ändå att räkna om från första händelsen.
"""

from __future__ import annotations

import base64
from pathlib import Path

from portfoljlabbet import Fel, forsegling, kedja, stampel
from portfoljlabbet.kedja import Handelse
from portfoljlabbet.motor import Liga, Tillstand
from portfoljlabbet.statistik import topplista

OPPNA_TYPER = {"kurser", "ordertid_stangd", "tidsstampel", "minutkurser"}
LIGATYPER = {"liga_skapad", "medlem", "order", "order_forseglad", "order_oppnad", "order_makulerad", "fyllning",
             "overforing", "order_lopande"}


def synlig(h: Handelse, liga: Liga, anvandare_id: str | None, medlemmar: set[str]) -> bool:
    if h.typ in OPPNA_TYPER:
        return True
    d = h.data or {}
    if h.typ in LIGATYPER and d.get("liga_id") == liga.id:
        if h.typ in ("liga_skapad", "medlem", "fyllning"):
            return True
        o = liga.ordrar.get(d.get("order_id"))
        agare = d.get("anvandare_id") or (o.anvandare_id if o else None)
        if o is not None and o.lopande:
            return agare == anvandare_id or o.status != "oppen"
        tillfalle = d.get("tillfalle") or (o.tillfalle if o else None)
        return agare == anvandare_id or d.get("till") == anvandare_id or tillfalle in liga.fyllda
    if h.typ == "losenord_aterstallning":
        return d.get("anvandare_id") in medlemmar
    return False


def exportera(labb, liga_id: str, anvandare_id: str | None) -> dict:
    liga = labb.liga(liga_id)
    medlemmar = set(liga.deltagare)
    poster = [h.som_dict(dold=not synlig(h, liga, anvandare_id, medlemmar))
              for h in kedja.alla(labb.db)]
    stamplar = []
    for p in poster:
        if p["typ"] == "tidsstampel" and p["data"]:
            fil = labb.konfig.stamplar / p["data"]["fil"]
            if fil.exists():
                stamplar.append({"handelse": p["nr"], "fil": p["data"]["fil"],
                                 "tsr_base64": base64.b64encode(fil.read_bytes()).decode()})
    return {"format": "portfoljlabbet-export-1", "liga_id": liga_id, "kedja": poster, "stamplar": stamplar}


def ombyggt(poster: list[dict]) -> Tillstand:
    t = Tillstand()
    for p in poster:
        t.tillampa(Handelse(p["nr"], p["tid"], p["typ"], p["data"], p["innehall"], p["foregaende"], p["hash"]))
    return t


def kontrollera_export(export: dict, kvitton: list[dict] | None = None, openssl: bool = False,
                       tmp: Path | None = None, tlock: bool = False) -> tuple[list[str], Tillstand]:
    poster = export["kedja"]
    problem = kedja.kontrollera(poster)
    t = ombyggt(poster)
    problem += t.avvikelser
    if tlock:
        problem += kontrollera_forseglade(poster)
    per_nr = {p["nr"]: p for p in poster}
    for s in export.get("stamplar", []):
        h = per_nr.get(s["handelse"])
        der = base64.b64decode(s["tsr_base64"])
        stamplad = per_nr.get(h["data"]["handelse"]) if h and h["data"] else None
        if stamplad is None:
            problem.append(f"stämpel {s['fil']}: hör inte till kedjan")
            continue
        try:
            info = stampel.tolka_svar(der, bytes.fromhex(stamplad["hash"]))
            if info.tid != h["data"]["tid"]:
                problem.append(f"stämpel {s['fil']}: tiden i händelsen stämmer inte med stämpeln")
        except Exception as e:
            problem.append(f"stämpel {s['fil']}: {e}")
            continue
        if openssl and tmp is not None:
            f = tmp / s["fil"]
            f.write_bytes(der)
            r = stampel.kontrollera_openssl(f, stamplad["hash"])
            if r != "OK":
                problem.append(f"stämpel {s['fil']}: openssl: {r}")
    for k in kvitton or []:
        p = per_nr.get(k["nr"])
        if p is None or p["hash"] != k["hash"] or p["innehall"] != k["innehall"]:
            problem.append(f"kvitto för order {k['order_id']}: ordern finns inte oförändrad i kedjan")
        elif kedja.innehallshash(k["data"]) != k["innehall"]:
            problem.append(f"kvitto för order {k['order_id']}: kvittots data stämmer inte med dess hash")
    return problem, t


def kontrollera_forseglade(poster: list[dict]) -> list[str]:
    """Öppnar varje förseglad order på nytt via drand och jämför med serverns `order_oppnad`.
    Fångar en operatör som påstår fel innehåll, eller att en order inte gick att öppna."""
    chiffer = {p["data"]["order_id"]: p["data"]["chiffer"] for p in poster
               if p["typ"] == "order_forseglad" and p["data"]}
    oppnade = [p for p in poster if p["typ"] == "order_oppnad" and p["data"] and p["data"]["order_id"] in chiffer]
    if not oppnade:
        return []
    try:
        svar = forsegling.oppna([chiffer[p["data"]["order_id"]] for p in oppnade])
    except Fel as e:
        return [f"förseglade order kunde inte kontrolleras: {e}"]
    problem = []
    for p, s_ in zip(oppnade, svar):
        d = p["data"]
        if bool(d.get("ok")) != s_["ok"] or (s_["ok"] and d.get("klartext") != s_["text"]):
            problem.append(f"händelse {p['nr']}: förseglad order {d['order_id']} öppnades inte till det servern påstår")
    return problem


def kontrollera_allt(labb, openssl: bool = False, tlock: bool = False) -> list[str]:
    """Hela databasen: kedjan, omräkning av alla fyllningar, arkiv och stämplar."""
    poster = [h.som_dict() for h in kedja.alla(labb.db)]
    problem = kedja.kontrollera(poster)
    t = ombyggt(poster)
    problem += t.avvikelser
    if tlock:
        problem += kontrollera_forseglade(poster)
    per_nr = {p["nr"]: p for p in poster}
    for p in poster:
        d = p["data"]
        if p["typ"] == "kurser" and d.get("ra_fil"):
            fil = labb.konfig.arkiv / d["ra_fil"]
            if not fil.exists():
                problem.append(f"händelse {p['nr']}: råsvaret {d['ra_fil']} saknas")
            elif kedja.sha256(fil.read_bytes()) != d["ra_sha256"]:
                problem.append(f"händelse {p['nr']}: råsvaret har ändrats")
        if p["typ"] == "tidsstampel":
            fil = labb.konfig.stamplar / d["fil"]
            stamplad = per_nr.get(d["handelse"])
            if not fil.exists() or stamplad is None:
                problem.append(f"händelse {p['nr']}: stämpelfilen eller den stämplade händelsen saknas")
                continue
            try:
                info = stampel.tolka_svar(fil.read_bytes(), bytes.fromhex(stamplad["hash"]))
                if info.tid != d["tid"]:
                    problem.append(f"händelse {p['nr']}: stämpelns tid stämmer inte")
            except Exception as e:
                problem.append(f"händelse {p['nr']}: {e}")
                continue
            if openssl:
                r = stampel.kontrollera_openssl(fil, stamplad["hash"])
                if r != "OK":
                    problem.append(f"händelse {p['nr']}: openssl: {r}")
    return problem


def topplista_text(t: Tillstand, liga_id: str, namn: dict[str, str] | None = None) -> str:
    liga = t.ligor[liga_id]
    namn = namn or {}
    rader = [f"{liga.namn} – {len(liga.varden)} handelsdagar"]
    for i, m in enumerate(topplista(liga), 1):
        sh = f"{m.sharpe:6.2f}" if m.sharpe is not None else "     –"
        rader.append(f"{i:2d}. {namn.get(m.anvandare_id, m.anvandare_id):20s} Sharpe {sh}  "
                     f"avkastning {m.avkastning:+.2%}  värde {m.varde:,.2f}")
    return "\n".join(rader)
