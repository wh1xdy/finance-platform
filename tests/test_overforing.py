"""Öppna ligor (ingen slutdag) och överföringar mellan deltagare (december 2026)."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from portfoljlabbet import Fel, granskning, statistik
from portfoljlabbet.webb import vy
from tests.conftest import stockholm
from tests.test_motor import forbered, kor_dag, tyst

OPPEN = {"slut": None, "overforingar": "true"}


def test_overforing_genomfors_vid_stangningen_och_andrar_inte_avkastningen(labb, ligafil, klocka):
    lid, a, b = forbered(labb, ligafil, klocka, **OPPEN)
    klocka(stockholm(2026, 12, 7, 10))
    labb.lagg_ordrar(lid, a, [{"ticker": "AAA", "sida": "kop", "antal": 500}], "webb")
    kor_dag(labb, klocka, date(2026, 12, 7))
    klocka(stockholm(2026, 12, 8, 10))
    k = labb.overfor(lid, a, b, "10 000,50")
    assert k.data["tillfalle"] == "2026-12-08/stangning" and k.data["belopp"] == "10000.50"
    liga = labb.liga(lid)
    fore_a, fore_b = liga.deltagare[a].kassa, liga.deltagare[b].kassa
    assert liga.overforingar[k.order_id].status == "vantar" and liga.deltagare[b].kassa == fore_b
    kor_dag(labb, klocka, date(2026, 12, 8))
    liga = labb.liga(lid)
    assert liga.overforingar[k.order_id].status == "genomford"
    assert liga.deltagare[b].kassa == fore_b + Decimal("10000.50")
    assert liga.deltagare[a].kassa == fore_a - Decimal("10000.50")
    assert liga.floden["2026-12-08"] == {a: Decimal("-10000.50"), b: Decimal("10000.50")}
    # Kompis har bara kassa (räntan 0): värdet ökade men avkastningen är noll.
    mb = statistik.matt(liga, b)
    assert mb.varde == pytest.approx(110000.50) and mb.avkastning == pytest.approx(0)
    # Alex avkastning räknas som om pengarna fanns kvar: AAA 136 -> 137 -> 138.
    va = [float(v[a]) for _, v, _ in liga.varden]
    r2 = (va[1] + 10000.50) / va[0] - 1
    assert statistik.matt(liga, a).avkastning == pytest.approx((va[0] / 100000) * (1 + r2) - 1)
    dag, kr_ = vy.dagsforandring(liga, a)
    assert dag == pytest.approx(r2) and float(kr_) == pytest.approx(va[1] + 10000.50 - va[0])
    assert vy.overfort(liga, a) == Decimal("-10000.50")
    assert granskning.kontrollera_allt(labb) == []


def test_overforing_efter_ordertiden_galler_nasta_dag_och_kan_avvisas(labb, ligafil, klocka):
    lid, a, b = forbered(labb, ligafil, klocka, **OPPEN)
    klocka(stockholm(2026, 12, 7, 10))
    labb.lagg_ordrar(lid, a, [{"ticker": "AAA", "sida": "kop", "antal": 500}], "webb")  # cirka 68 000 kr
    klocka(stockholm(2026, 12, 7, 17, 16))
    labb.tick(tyst)
    klocka(stockholm(2026, 12, 7, 17, 20))
    k = labb.overfor(lid, a, b, "90000")  # kassan är fortfarande 100 000 när den läggs
    assert k.data["tillfalle"] == "2026-12-08/stangning"
    klocka(stockholm(2026, 12, 7, 18, 20))
    labb.tick(tyst)
    assert labb.liga(lid).overforingar[k.order_id].status == "vantar"
    kor_dag(labb, klocka, date(2026, 12, 8))
    o = labb.liga(lid).overforingar[k.order_id]
    assert (o.status, o.kommentar, o.datum) == ("avvisad", "otillräcklig kassa", "2026-12-08")
    assert not labb.liga(lid).floden
    assert granskning.kontrollera_allt(labb) == []


def test_regler_for_overforingar(labb, ligafil, klocka):
    lid, a, b = forbered(labb, ligafil, klocka, **OPPEN)
    klocka(stockholm(2026, 12, 7, 10))
    for till, belopp, fel in ((a, "100", "annan deltagare"), (b, "-5", "positivt"), (b, "1,234", "två decimaler"),
                              (b, "hundra", "inte ett tal"), (b, "100001", "Kassan räcker inte")):
        with pytest.raises(Fel, match=fel):
            labb.overfor(lid, a, till, belopp)
    labb.overfor(lid, a, b, "60000")
    with pytest.raises(Fel, match="väntande"):
        labb.overfor(lid, a, b, "50000")
    with pytest.raises(Fel, match="redan registrerad"):
        oid = next(iter(labb.liga(lid).overforingar))
        labb.overfor(lid, a, b, "1", overforing_id=oid)


def test_liga_med_slutdag_tillater_inte_overforingar(labb, ligafil, klocka):
    lid, a, b = forbered(labb, ligafil, klocka)
    assert not labb.liga(lid).oppen
    klocka(stockholm(2026, 12, 7, 10))
    with pytest.raises(Fel, match="tillåter inte"):
        labb.overfor(lid, a, b, "100")
    # En handgjord händelse godtas inte av motorn.
    labb.logga("overforing", {"liga_id": lid, "anvandare_id": a, "overforing_id": "t_" + "0" * 16, "till": b,
                              "belopp": "100.00", "tillfalle": "2026-12-07/stangning"})
    assert not labb.liga(lid).overforingar
    assert any("tillåter inte överföringar" in p for p in granskning.kontrollera_allt(labb))


def test_oppen_liga_utan_slut_och_med_sena_deltagare(labb, ligafil, klocka):
    lid, a, b = forbered(labb, ligafil, klocka, **OPPEN)
    liga = labb.liga(lid)
    assert liga.oppen and not liga.slutfort()
    klocka(stockholm(2026, 12, 7, 10))
    labb.lagg_ordrar(lid, a, [{"ticker": "AAA", "sida": "kop", "antal": 100}], "webb")
    for d in (7, 8, 9):
        kor_dag(labb, klocka, date(2026, 12, d))
    # Någon går med efter start, får samma startkapital och syns från sin första dag.
    klocka(stockholm(2026, 12, 10, 9))
    c = labb.skapa_anvandare("Sen", "hemligt-losen-3")
    labb.ga_med(lid, c, liga.parametrar_hash)
    for d in (10, 11, 14):
        kor_dag(labb, klocka, date(2026, 12, d))
    liga = labb.liga(lid)
    assert liga.deltagare[c].kassa == Decimal("100000")
    assert [d for d, v, _ in liga.varden if c in v] == ["2026-12-10", "2026-12-11", "2026-12-14"]
    assert statistik.matt(liga, c).dagar == 3
    # Fredagen 11 dec var slutdagen i testligan med slut; här går order vidare och ligan fortsätter.
    assert labb.nasta(liga, "STO").nyckel == "2026-12-15/stangning"
    klocka(stockholm(2027, 6, 1, 10))
    assert labb.nasta(liga, "STO").datum == date(2027, 6, 1)
    # Grafen: alla serier har samma datum; den sena står på 100 fram till sin första dag.
    serier = vy.index_serier(liga, labb.smeknamn(), a)
    assert len({len(s["punkter"]) for s in serier}) == 1
    sen = next(s for s in serier if s["namn"] == "Sen")
    assert [v for _, v in sen["punkter"][:4]] == [100.0] * 4
    # Topplistan för en period räknar bara dagarna efter periodens början.
    assert {m.dagar for m in statistik.topplista(liga, "2026-12-10")} == {2}
    assert granskning.kontrollera_allt(labb) == []


def test_overforing_syns_for_mottagaren_men_inte_for_andra_fore_fyllningen(labb, ligafil, klocka):
    lid, a, b = forbered(labb, ligafil, klocka, **OPPEN)
    c = labb.skapa_anvandare("Tredje", "hemligt-losen-3")
    labb.ga_med(lid, c, labb.liga(lid).parametrar_hash)
    klocka(stockholm(2026, 12, 7, 10))
    k = labb.overfor(lid, a, b, "500")

    def synlig(vem):
        return {p["nr"]: p for p in granskning.exportera(labb, lid, vem)["kedja"]}[k.nr]["data"] is not None

    assert synlig(a) and synlig(b) and not synlig(c)
    kor_dag(labb, klocka, date(2026, 12, 7))
    assert synlig(c)


def test_overforing_i_webben_och_api(labb, ligafil, klocka):
    import re

    from fastapi.testclient import TestClient

    from portfoljlabbet.webb import app as webbapp

    lid, a, b = forbered(labb, ligafil, klocka, **OPPEN)
    klocka(stockholm(2026, 12, 7, 10))
    webbapp.satt_labb(labb)
    try:
        k = TestClient(webbapp.app)
        k.post("/logga-in", data={"smeknamn": "Alex", "losenord": "hemligt-losen-1"})
        sida = k.get(f"/liga/{lid}/overfor").text
        assert "Kompis" in sida and "Lägg före kl. 17:15" in sida
        falt = dict(re.findall(r'name="(csrf|overforing_id)" value="([^"]+)"', sida))
        data = dict(falt, till=b, belopp="2 500")
        r = k.post(f"/liga/{lid}/overfor", data=data)
        assert "Överföringen är registrerad" in r.text and "Till Kompis" in r.text
        # Samma formulär två gånger (dubbeltryck) blir inte två överföringar.
        r = k.post(f"/liga/{lid}/overfor", data=data)
        assert r.status_code == 400 and "redan registrerad" in r.text
        assert "Väntande överföringar" in k.get(f"/liga/{lid}").text
        kor_dag(labb, klocka, date(2026, 12, 7))
        klocka(stockholm(2026, 12, 8, 10))
        oversikt = k.get(f"/liga/{lid}").text
        assert "−2 500 kr" in oversikt and "överfört" in oversikt
        assert "Genomförd" in k.get(f"/liga/{lid}/historik").text
        assert 'aria-current="true">Senaste månaden' in k.get(f"/liga/{lid}/topplista?period=1m").text
        assert "ingen slutdag" in k.get(f"/liga/{lid}/regler").text
        # API: mottagaren anges med smeknamn.
        nyckel = labb.ny_api_nyckel(a, "bot")
        h = {"Authorization": f"Bearer {nyckel}"}
        r = k.post(f"/api/v1/ligor/{lid}/overforingar", json={"till": "kompis", "belopp": "100"}, headers=h)
        assert r.status_code == 200 and r.json()["kvitto"]["data"]["belopp"] == "100.00"
        assert k.post(f"/api/v1/ligor/{lid}/overforingar", json={"till": "ingen", "belopp": "1"},
                      headers=h).status_code == 400
        assert [o["status"] for o in k.get(f"/api/v1/ligor/{lid}/overforingar", headers=h).json()] == \
            ["vantar", "genomford"]
        assert k.get(f"/api/v1/ligor/{lid}/portfolj", headers=h).json()["overfort"] == "-2500.00"
    finally:
        webbapp.satt_labb(None)


def test_rankning_efter_avkastning(labb, ligafil, klocka):
    from portfoljlabbet.webb import app as webbapp
    from fastapi.testclient import TestClient

    lid, a, b = forbered(labb, ligafil, klocka, slut=None, rankning='"avkastning"', riskfri_ranta_ar='"0.02"')
    klocka(stockholm(2026, 12, 7, 10))
    labb.lagg_ordrar(lid, a, [{"ticker": "AAA", "sida": "kop", "antal": 500}], "webb")  # AAA stiger varje dag
    for d in (7, 8, 9):
        kor_dag(labb, klocka, date(2026, 12, d))
    liga = labb.liga(lid)
    assert statistik.rankning(liga) == "avkastning"
    assert [m.anvandare_id for m in statistik.topplista(liga)][0] == a
    webbapp.satt_labb(labb)
    try:
        k = TestClient(webbapp.app)
        k.post("/logga-in", data={"smeknamn": "Kompis", "losenord": "hemligt-losen-2"})
        sida = k.get(f"/liga/{lid}/topplista").text
        assert "Mest pengar" in sida and "Bäst Sharpe" in sida
        assert "Allt utanför sajten är tillåtet" in k.get(f"/liga/{lid}/regler").text
    finally:
        webbapp.satt_labb(None)
