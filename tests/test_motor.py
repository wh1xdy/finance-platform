from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal

import pytest

from portfoljlabbet import Fel, granskning, kedja
from portfoljlabbet.kalender import Tillfalle
from portfoljlabbet.statistik import matt, topplista
from tests.conftest import stockholm


def tyst(*_):
    pass


def forbered(labb, ligafil, klocka, **over):
    klocka(stockholm(2026, 12, 2))
    liga = labb.skapa_liga(ligafil(**over))
    a = labb.skapa_anvandare("Alex", "hemligt-losen-1")
    b = labb.skapa_anvandare("Kompis", "hemligt-losen-2")
    labb.ga_med(liga.id, a, liga.parametrar_hash)
    labb.ga_med(liga.id, b, liga.parametrar_hash)
    klocka(stockholm(2026, 12, 4, 20))
    labb.tick(tyst)  # historik för spreadmodellen
    return liga.id, a, b


def kor_dag(labb, klocka, d: date):
    klocka(stockholm(d.year, d.month, d.day, 17, 16))
    labb.tick(tyst)
    klocka(stockholm(d.year, d.month, d.day, 18, 20))
    labb.tick(tyst)


def test_kop_fylls_till_stangning_med_slippage_och_courtage(labb, ligafil, klocka):
    lid, a, b = forbered(labb, ligafil, klocka)
    klocka(stockholm(2026, 12, 7, 10))
    labb.lagg_ordrar(lid, a, [{"ticker": "AAA", "sida": "kop", "antal": 100}], "webb")
    kor_dag(labb, klocka, date(2026, 12, 7))
    liga = labb.liga(lid)
    assert liga.deltagare[a].innehav == {"AAA": 100}
    # AAA stänger 136, omsättning 816 MSEK -> spread 5 bps, slippage 2,5 bps; courtage 5 bps.
    assert liga.deltagare[a].kassa == Decimal("100000") - Decimal("13603.40") - Decimal("6.80")
    assert liga.deltagare[b].kassa == Decimal("100000")
    assert liga.ordrar[next(iter(liga.ordrar))].status == "fylld"
    assert granskning.kontrollera_allt(labb) == []


def test_order_efter_ordertid_galler_nasta_dag(labb, ligafil, klocka):
    lid, a, _ = forbered(labb, ligafil, klocka)
    klocka(stockholm(2026, 12, 7, 17, 20))
    k = labb.lagg_ordrar(lid, a, [{"ticker": "AAA", "sida": "kop", "antal": 1}], "api")
    assert k[0].data["tillfalle"] == "2026-12-08/stangning"
    klocka(stockholm(2026, 12, 7, 18, 20))
    labb.tick(tyst)
    assert labb.liga(lid).deltagare[a].innehav == {}
    kor_dag(labb, klocka, date(2026, 12, 8))
    assert labb.liga(lid).deltagare[a].innehav == {"AAA": 1}


def test_makulering_efter_ordertid_vagras_och_galler_inte_i_motorn(labb, ligafil, klocka):
    lid, a, _ = forbered(labb, ligafil, klocka)
    klocka(stockholm(2026, 12, 7, 10))
    k = labb.lagg_ordrar(lid, a, [{"ticker": "AAA", "sida": "kop", "antal": 10}], "webb")
    klocka(stockholm(2026, 12, 7, 17, 16))
    labb.tick(tyst)
    with pytest.raises(Fel):
        labb.makulera(lid, a, k[0].order_id)
    # Även om operatören loggar en makulering direkt i kedjan gäller den inte för dagens fyllning.
    labb.logga("order_makulerad", {"liga_id": lid, "anvandare_id": a, "order_id": k[0].order_id})
    klocka(stockholm(2026, 12, 7, 18, 20))
    labb.tick(tyst)
    assert labb.liga(lid).deltagare[a].innehav == {"AAA": 10}


def test_makulering_fore_ordertid(labb, ligafil, klocka):
    lid, a, _ = forbered(labb, ligafil, klocka)
    klocka(stockholm(2026, 12, 7, 10))
    k = labb.lagg_ordrar(lid, a, [{"ticker": "AAA", "sida": "kop", "antal": 10}], "webb")
    labb.makulera(lid, a, k[0].order_id)
    kor_dag(labb, klocka, date(2026, 12, 7))
    liga = labb.liga(lid)
    assert liga.deltagare[a].innehav == {}
    assert liga.ordrar[k[0].order_id].status == "makulerad"


def test_sen_tidsstampel_gor_tillfallet_ogiltigt(labb, ligafil, klocka, tsa):
    lid, a, _ = forbered(labb, ligafil, klocka)
    klocka(stockholm(2026, 12, 7, 10))
    labb.lagg_ordrar(lid, a, [{"ticker": "AAA", "sida": "kop", "antal": 10}], "webb")
    tsa["tid"] = datetime(2026, 12, 7, 16, 45, tzinfo=timezone.utc).isoformat(timespec="milliseconds")  # 17:45
    kor_dag(labb, klocka, date(2026, 12, 7))
    tsa["tid"] = None
    liga = labb.liga(lid)
    assert liga.deltagare[a].innehav == {}
    assert len(liga.varden) == 1  # värderingen görs ändå
    kor_dag(labb, klocka, date(2026, 12, 8))
    assert labb.liga(lid).deltagare[a].innehav == {"AAA": 10}


def test_halvdag_enligt_kursdatan_ger_ingen_fyllning(labb, ligafil, klocka):
    lid, a, _ = forbered(labb, ligafil, klocka)
    labb.kalla.meta[date(2026, 12, 7)] = {"handelns_slut": "2026-12-07T12:00:00+00:00",
                                          "senast_handlad": "2026-12-07T11:59:58+00:00"}
    klocka(stockholm(2026, 12, 7, 10))
    labb.lagg_ordrar(lid, a, [{"ticker": "AAA", "sida": "kop", "antal": 10}], "webb")
    kor_dag(labb, klocka, date(2026, 12, 7))
    liga = labb.liga(lid)
    assert liga.deltagare[a].innehav == {}
    fyllning = [h for h in kedja.alla(labb.db) if h.typ == "fyllning"][-1]
    assert not fyllning.data["giltig"]
    assert "efter handelns slut" in fyllning.data["orsak"]


def test_salj_och_otillracklig_kassa(labb, ligafil, klocka):
    lid, a, _ = forbered(labb, ligafil, klocka)
    klocka(stockholm(2026, 12, 7, 10))
    labb.lagg_ordrar(lid, a, [{"ticker": "AAA", "sida": "kop", "antal": 1000},
                              {"ticker": "CCC", "sida": "salj", "antal": 5}], "api")
    kor_dag(labb, klocka, date(2026, 12, 7))
    liga = labb.liga(lid)
    statusar = sorted(o.status for o in liga.ordrar.values())
    assert statusar == ["avvisad", "delvis"]
    assert liga.deltagare[a].kassa >= 0
    assert 700 < liga.deltagare[a].innehav["AAA"] < 1000


def test_utdelning_och_split(labb, ligafil, klocka):
    lid, a, _ = forbered(labb, ligafil, klocka)
    klocka(stockholm(2026, 12, 7, 10))
    labb.lagg_ordrar(lid, a, [{"ticker": "BBB B", "sida": "kop", "antal": 101}], "webb")
    kor_dag(labb, klocka, date(2026, 12, 7))
    kassa = labb.liga(lid).deltagare[a].kassa
    labb.kalla.meta[date(2026, 12, 8)] = {"utdelningar": {"BBB B": "2.5"}}
    labb.kalla.meta[date(2026, 12, 9)] = {"splittar": {"BBB B": [1, 2]}}
    kor_dag(labb, klocka, date(2026, 12, 8))
    assert labb.liga(lid).deltagare[a].kassa == kassa + Decimal("252.50")
    kor_dag(labb, klocka, date(2026, 12, 9))
    liga = labb.liga(lid)
    assert liga.deltagare[a].innehav == {"BBB B": 50}
    assert liga.deltagare[a].kassa == kassa + Decimal("252.50") + Decimal("25.00")


def test_omrakning_upptacker_fel_fyllning_och_andrad_kedja(labb, ligafil, klocka):
    lid, a, _ = forbered(labb, ligafil, klocka)
    klocka(stockholm(2026, 12, 7, 10))
    labb.lagg_ordrar(lid, a, [{"ticker": "AAA", "sida": "kop", "antal": 100}], "webb")
    klocka(stockholm(2026, 12, 7, 17, 16))
    labb.tick(tyst)
    klocka(stockholm(2026, 12, 7, 18, 20))
    t = labb.tillstand()
    labb.registrera_kurser({"AAA": "AAA.ST", "BBB B": "x", "CCC": "y"}, [date(2026, 12, 7)], date(2026, 12, 7), tyst)
    falsk = t.berakna_fyllning(t.ligor[lid], Tillfalle(date(2026, 12, 7))).data
    falsk["affarer"][0]["pris"] = "1.0000"  # operatören påstår ett förmånligt pris
    labb.logga("fyllning", falsk)
    assert any("omräkningen gäller" in p for p in granskning.kontrollera_allt(labb))
    assert labb.liga(lid).deltagare[a].innehav == {"AAA": 100}
    labb.db.execute("DROP TRIGGER handelse_ingen_andring")
    labb.db.execute("UPDATE handelse SET data = replace(data, '\"antal\":100', '\"antal\":1') WHERE typ = 'order'")
    assert any("innehållet stämmer inte" in p for p in granskning.kontrollera_allt(labb))


def test_order_inlagd_i_efterhand_fylls_inte(labb, ligafil, klocka):
    """Operatören kan inte backdatera en order: den hamnar efter stängningen i kedjan."""
    lid, a, _ = forbered(labb, ligafil, klocka)
    klocka(stockholm(2026, 12, 7, 17, 16))
    labb.tick(tyst)
    labb.logga("order", {"liga_id": lid, "anvandare_id": a, "order_id": "o_fusk", "ticker": "AAA", "sida": "kop",
                         "antal": 10, "tillfalle": "2026-12-07/stangning", "kanal": "fusk", "ref": ""})
    klocka(stockholm(2026, 12, 7, 18, 20))
    labb.tick(tyst)
    liga = labb.liga(lid)
    assert liga.deltagare[a].innehav == {}
    assert any("efter ordertiden" in p for p in granskning.kontrollera_allt(labb))


def test_export_doljer_andras_oppna_order_och_kvitton_stammer(labb, ligafil, klocka):
    lid, a, b = forbered(labb, ligafil, klocka)
    klocka(stockholm(2026, 12, 7, 10))
    ka = labb.lagg_ordrar(lid, a, [{"ticker": "AAA", "sida": "kop", "antal": 5}], "webb")
    kor_dag(labb, klocka, date(2026, 12, 7))
    klocka(stockholm(2026, 12, 8, 10))
    kb = labb.lagg_ordrar(lid, b, [{"ticker": "CCC", "sida": "kop", "antal": 5}], "webb")
    ut = granskning.exportera(labb, lid, a)
    per_nr = {p["nr"]: p for p in ut["kedja"]}
    assert per_nr[ka[0].nr]["data"] is not None
    assert per_nr[kb[0].nr]["data"] is None
    problem, t = granskning.kontrollera_export(ut, [k.som_dict() for k in ka])
    assert problem == []
    assert t.ligor[lid].deltagare[a].innehav == {"AAA": 5}
    falskt = dict(ka[0].som_dict(), hash="0" * 64)
    problem, _ = granskning.kontrollera_export(ut, [falskt])
    assert problem


def test_bara_kassa_ger_sharpe_noll_med_ranta(labb, ligafil, klocka):
    lid, a, b = forbered(labb, ligafil, klocka, riskfri_ranta_ar='"0.02"')
    klocka(stockholm(2026, 12, 7, 10))
    labb.lagg_ordrar(lid, a, [{"ticker": "AAA", "sida": "kop", "antal": 500}], "webb")
    for d in range(7, 12):
        kor_dag(labb, klocka, date(2026, 12, d))
    liga = labb.liga(lid)
    mb = matt(liga, b)
    assert mb.sharpe == pytest.approx(0, abs=1e-6)
    assert liga.deltagare[b].kassa > Decimal("100000")
    ma = matt(liga, a)
    assert ma.avkastning > 0 and ma.sharpe > 0
    assert [m.anvandare_id for m in topplista(liga)][0] == a
    # Ligan är slut: inga fler order.
    with pytest.raises(Fel):
        labb.lagg_ordrar(lid, a, [{"ticker": "AAA", "sida": "kop", "antal": 1}], "webb")


def test_parametrar_ar_lasta(labb, ligafil, klocka):
    lid, a, _ = forbered(labb, ligafil, klocka)
    liga = labb.liga(lid)
    labb.logga("liga_skapad", {"liga_id": lid, "parametrar": dict(liga.parametrar, startkapital="1"),
                               "parametrar_hash": "x"})
    assert labb.liga(lid).startkapital == Decimal("100000")
    assert any("kan inte ändras" in p for p in granskning.kontrollera_allt(labb))


def test_kedjan_kan_inte_andras_i_databasen(labb, ligafil, klocka):
    forbered(labb, ligafil, klocka)
    import sqlite3
    with pytest.raises(sqlite3.DatabaseError):
        labb.db.execute("UPDATE handelse SET typ = 'x' WHERE nr = 1")
    assert kedja.kontrollera([h.som_dict() for h in kedja.alla(labb.db)]) == []


def test_kan_inte_ga_med_efter_start(labb, ligafil, klocka):
    lid, _, _ = forbered(labb, ligafil, klocka)
    c = labb.skapa_anvandare("Sen", "hemligt-losen-3")
    klocka(stockholm(2026, 12, 7, 17, 20))
    with pytest.raises(Fel):
        labb.ga_med(lid, c, labb.liga(lid).parametrar_hash)
