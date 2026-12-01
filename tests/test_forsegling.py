from __future__ import annotations

import os
import shutil
import time
from datetime import date

import pytest

from portfoljlabbet import Fel, forsegling, granskning
from tests.conftest import stockholm
from tests.test_motor import forbered, kor_dag


def lagg(labb, f, lid, aid, ticker="AAA", sida="kop", antal=10, **over):
    info = labb.forsegling_info(labb.liga(lid))
    oid = over.pop("order_id", "f_" + os.urandom(8).hex())
    klartext = {"liga_id": lid, "anvandare_id": aid, "order_id": oid, "ticker": ticker, "sida": sida, "antal": antal}
    klartext.update(over)
    c = f.forsegla(info["runda"], klartext)
    return labb.lagg_forseglade(lid, aid, [{"order_id": oid, "runda": info["runda"], "chiffer": c}], "webb")[0]


def test_forseglad_order_fylls_efter_oppning(labb, ligafil, klocka, falsk_forsegling):
    lid, a, _ = forbered(labb, ligafil, klocka)
    klocka(stockholm(2026, 12, 7, 10))
    k = lagg(labb, falsk_forsegling, lid, a, antal=10)
    o = labb.liga(lid).ordrar[k.order_id]
    assert o.forseglad and o.ticker == "" and o.runda == forsegling.runda_for_ordertid(stockholm(2026, 12, 7, 17, 15))
    kor_dag(labb, klocka, date(2026, 12, 7))
    liga = labb.liga(lid)
    assert liga.ordrar[k.order_id].status == "fylld"
    assert liga.deltagare[a].innehav == {"AAA": 10}
    assert granskning.kontrollera_allt(labb, tlock=True) == []


def test_fel_runda_vagras(labb, ligafil, klocka, falsk_forsegling):
    lid, a, _ = forbered(labb, ligafil, klocka)
    klocka(stockholm(2026, 12, 7, 10))
    info = labb.forsegling_info(labb.liga(lid))
    c = falsk_forsegling.forsegla(info["runda"] + 1000, {"x": 1})
    with pytest.raises(Fel):
        labb.lagg_forseglade(lid, a, [{"order_id": "f_" + "a" * 16, "runda": info["runda"], "chiffer": c}], "webb")


def test_kopierad_kryptotext_blir_ogiltig(labb, ligafil, klocka, falsk_forsegling):
    """Operatören kopierar en kompis kryptotext till sin egen order: klartexten hör till kompisen."""
    lid, a, b = forbered(labb, ligafil, klocka)
    klocka(stockholm(2026, 12, 7, 10))
    kompis = lagg(labb, falsk_forsegling, lid, b, antal=7)
    info = labb.forsegling_info(labb.liga(lid))
    labb.lagg_forseglade(lid, a, [{"order_id": "f_" + "b" * 16, "runda": info["runda"],
                                   "chiffer": kompis.data["chiffer"]}], "webb")
    kor_dag(labb, klocka, date(2026, 12, 7))
    liga = labb.liga(lid)
    assert liga.deltagare[b].innehav == {"AAA": 7}
    assert liga.deltagare[a].innehav == {}
    assert liga.ordrar["f_" + "b" * 16].status == "avvisad"


def test_fyllning_vantar_tills_ordern_oppnats(labb, ligafil, klocka, falsk_forsegling, monkeypatch):
    lid, a, _ = forbered(labb, ligafil, klocka)
    klocka(stockholm(2026, 12, 7, 10))
    lagg(labb, falsk_forsegling, lid, a)

    def nere(_):
        raise Fel("drand kan inte nås")
    monkeypatch.setattr(forsegling, "oppna", nere)
    kor_dag(labb, klocka, date(2026, 12, 7))
    assert "2026-12-07/stangning" not in labb.liga(lid).fyllda
    monkeypatch.setattr(forsegling, "oppna", falsk_forsegling.oppna)
    labb.tick(lambda *_: None)
    liga = labb.liga(lid)
    assert "2026-12-07/stangning" in liga.fyllda and liga.deltagare[a].innehav == {"AAA": 10}


def test_falsk_oppning_upptacks(labb, ligafil, klocka, falsk_forsegling):
    """Operatören påstår ett annat innehåll än kryptotexten ger."""
    lid, a, b = forbered(labb, ligafil, klocka)
    klocka(stockholm(2026, 12, 7, 10))
    k = lagg(labb, falsk_forsegling, lid, b, antal=7)
    klocka(stockholm(2026, 12, 7, 17, 16))
    labb.tick(lambda *_: None)
    klartext = falsk_forsegling.register[k.data["chiffer"]].replace('"antal": 7', '"antal": 1')
    labb.logga("order_oppnad", {"liga_id": lid, "order_id": k.order_id, "ok": True, "klartext": klartext})
    assert any("öppnades inte till det servern påstår" in p for p in granskning.kontrollera_allt(labb, tlock=True))


def test_export_doljer_forseglad_order(labb, ligafil, klocka, falsk_forsegling):
    lid, a, b = forbered(labb, ligafil, klocka)
    klocka(stockholm(2026, 12, 7, 10))
    k = lagg(labb, falsk_forsegling, lid, b)
    ut = granskning.exportera(labb, lid, a)
    assert {p["nr"]: p for p in ut["kedja"]}[k.nr]["data"] is None


@pytest.mark.skipif(not shutil.which("node") or os.environ.get("LABBET_NATVERKSTEST") != "ja",
                    reason="kräver Node.js och nätverk (LABBET_NATVERKSTEST=ja)")
def test_riktig_tlock_mot_drand(monkeypatch):
    """Krypterar med webbläsarens bundle och öppnar via drand när rundan passerat."""
    import subprocess

    monkeypatch.undo()
    from datetime import datetime, timezone
    runda = forsegling.runda_vid(datetime.now(timezone.utc)) + 1
    js = ("const fs=require('fs');globalThis.window=globalThis;eval(fs.readFileSync(process.argv[1],'utf8')+"
          "';globalThis.T=labbetTlock;');T.forsegla(+process.argv[2],'hej').then(c=>process.stdout.write(c));")
    c = subprocess.run(["node", "-e", js, str(forsegling.HAR / "webb/statiskt/tlock.min.js"), str(runda)],
                       capture_output=True, text=True, check=True).stdout
    assert forsegling.rubrik(c) == (runda, forsegling.KEDJA)
    time.sleep(max(0.0, forsegling.rundans_tid(runda) - time.time()) + 4)
    assert forsegling.oppna([c]) == [{"ok": True, "text": "hej"}]
