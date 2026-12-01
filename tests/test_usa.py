from __future__ import annotations

from datetime import date
from decimal import Decimal

from portfoljlabbet import granskning
from tests.conftest import stockholm
from tests.test_motor import forbered, tyst


def kor_dygn(labb, klocka, d: date):
    for hh, mm in ((17, 16), (18, 20), (21, 46), (22, 50)):
        klocka(stockholm(d.year, d.month, d.day, hh, mm))
        labb.tick(tyst)


def test_amerikansk_aktie_fylls_i_new_york_och_vaxlas(labb, ligafil, klocka):
    lid, a, b = forbered(labb, ligafil, klocka, usa=True)
    liga = labb.liga(lid)
    assert liga.marknader == ["STO", "US"]
    klocka(stockholm(2026, 12, 7, 10))
    k = labb.lagg_ordrar(lid, a, [{"ticker": "AAPL", "sida": "kop", "antal": 10},
                                  {"ticker": "AAA", "sida": "kop", "antal": 10}], "api")
    assert k[0].data["tillfalle"] == "2026-12-07/stangning_us"
    assert k[1].data["tillfalle"] == "2026-12-07/stangning"
    kor_dygn(labb, klocka, date(2026, 12, 7))
    liga = labb.liga(lid)
    assert liga.deltagare[a].innehav == {"AAA": 10, "AAPL": 10}
    # AAPL 200 USD, omsättning 200 × 50 M × 10 kr = 100 mdkr -> slippage 2,5 punkter: 200,05 USD.
    # 10 st = 2 000,50 USD = 20 005,00 kr; växling 0,25 % = 50,01; courtage 0,05 % = 10,00.
    aapl = [x for x in liga.affarer if x["ticker"] == "AAPL"][0]
    assert (aapl["pris"], aapl["belopp_lokal"], aapl["belopp"], aapl["vaxling"], aapl["courtage"]) == \
        ("200.0500", "2000.50", "20005.00", "50.01", "10.00")
    aaa = [x for x in liga.affarer if x["ticker"] == "AAA"][0]
    kassa = Decimal(100000) - Decimal("20065.01") - Decimal(aaa["belopp"]) - Decimal(aaa["courtage"])
    assert liga.deltagare[a].kassa == kassa
    assert [d for d, _, _ in liga.varden] == ["2026-12-07"]  # ett värde per dag
    assert liga.varden[-1][1][a] == kassa + 10 * 200 * 10 + 10 * Decimal(aaa["stangning"])
    assert granskning.kontrollera_allt(labb) == []


def test_order_efter_stockholms_ordertid_hinner_till_usa(labb, ligafil, klocka):
    lid, a, _ = forbered(labb, ligafil, klocka, usa=True)
    klocka(stockholm(2026, 12, 7, 19, 0))
    k = labb.lagg_ordrar(lid, a, [{"ticker": "AAPL", "sida": "kop", "antal": 1},
                                  {"ticker": "AAA", "sida": "kop", "antal": 1}], "api")
    assert k[0].data["tillfalle"] == "2026-12-07/stangning_us"
    assert k[1].data["tillfalle"] == "2026-12-08/stangning"


def test_strypning_ger_ingen_lucka(labb, ligafil, klocka, monkeypatch):
    """Ger kurskällan 429 för många aktier registreras inget; nästa körning hämtar om allt."""
    from portfoljlabbet.kurser import Svar

    riktig = labb.kalla.hamta

    def strypt(symboler, fran, till):
        svar = riktig(symboler, fran, till)
        for dag in svar.dagar.values():
            dag.kurser.pop("BBB B", None)
            dag.kurser.pop("CCC", None)
        return Svar(svar.kalla, svar.dagar, svar.ra, svar.ra_typ, {"BBB B": "HTTP 429", "CCC": "HTTP 429"})

    klocka(stockholm(2026, 12, 2))
    lid = labb.skapa_liga(ligafil()).id
    monkeypatch.setattr(labb.kalla, "hamta", strypt)
    klocka(stockholm(2026, 12, 4, 20))
    labb.tick(tyst)
    assert not labb.tillstand().kursmeta
    monkeypatch.setattr(labb.kalla, "hamta", riktig)
    labb.tick(tyst)
    t = labb.tillstand()
    assert t.kursmeta and all({"AAA", "BBB B", "CCC"} <= set(k) for k in t.kurser.values())
    assert lid in t.ligor


def test_status_kommandot(labb, ligafil, klocka, monkeypatch):
    from click.testing import CliRunner

    from portfoljlabbet import cli

    lid, a, _ = forbered(labb, ligafil, klocka, usa=True)
    klocka(stockholm(2026, 12, 7, 10))
    labb.lagg_ordrar(lid, a, [{"ticker": "AAPL", "sida": "kop", "antal": 1}], "api")
    kor_dygn(labb, klocka, date(2026, 12, 7))
    monkeypatch.setattr(cli, "_labb", lambda: labb)
    ut = CliRunner().invoke(cli.main, ["status"]).output
    assert "2026-12-07/stangning_us" in ut and "giltig, 1 affärer" in ut and "USD 10" in ut
    assert "Verifiering: allt stämmer." in ut
