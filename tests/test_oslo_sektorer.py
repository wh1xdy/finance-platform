"""Oslo Børs, avkastning per sektor och hållbarhet (december 2026)."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from portfoljlabbet import granskning, kalender, sektorer
from portfoljlabbet.webb import vy
from tests.conftest import stockholm
from tests.test_motor import forbered, tyst


def test_oslos_kalender_stammer_med_euronext():
    """Euronexts kalender för 2026 och 2027 (kontrollerad 2026-12-02)."""
    stangt_2026 = {date(2026, 1, 1), date(2026, 4, 2), date(2026, 4, 3), date(2026, 4, 6), date(2026, 5, 1),
                   date(2026, 5, 14), date(2026, 5, 25), date(2026, 12, 24), date(2026, 12, 25), date(2026, 12, 31)}
    stangt_2027 = {date(2027, 1, 1), date(2027, 3, 25), date(2027, 3, 26), date(2027, 3, 29), date(2027, 5, 6),
                   date(2027, 5, 17), date(2027, 12, 24), date(2027, 12, 31)}
    for ar, stangt in ((2026, stangt_2026), (2027, stangt_2027)):
        vardagar = [d for d in (date(ar, 1, 1) + kalender.timedelta(days=i) for i in range(365)) if d.weekday() < 5]
        assert {d for d in vardagar if not kalender.handelsdag(d, "OSL")} == stangt
    assert kalender.handelsdag(date(2027, 12, 27), "OSL")  # ingen ersättningsdag för juldagen
    assert kalender.stangningstid(date(2026, 12, 7), "OSL").strftime("%H:%M") == "16:25"
    assert kalender.stangningstid(date(2026, 4, 1), "OSL").strftime("%H:%M") == "13:05"
    t = kalender.Tillfalle.for_marknad(date(2026, 12, 7), "OSL")
    assert t.nyckel == "2026-12-07/stangning_osl" and t.ordertid(15).strftime("%H:%M") == "16:10"


def kor_dygn(labb, klocka, d: date, fran: tuple[int, int] = (0, 0)):
    """Oslos ordertid 16.10, kurser efter 17.10; Stockholm 17.15/18.15; USA 21.45/22.45."""
    for hh, mm in ((16, 11), (17, 16), (18, 20), (21, 46), (22, 50)):
        if (hh, mm) > fran:
            klocka(stockholm(d.year, d.month, d.day, hh, mm))
            labb.tick(tyst)


def test_norsk_aktie_fylls_i_oslo_i_nok(labb, ligafil, klocka):
    lid, a, b = forbered(labb, ligafil, klocka, oslo=True, usa=True, slut=None, overforingar="true")
    liga = labb.liga(lid)
    assert liga.marknader == ["OSL", "STO", "US"]
    klocka(stockholm(2026, 12, 7, 10))
    k = labb.lagg_ordrar(lid, a, [{"ticker": "EQNR", "sida": "kop", "antal": 10}], "api")
    assert k[0].data["tillfalle"] == "2026-12-07/stangning_osl"
    klocka(stockholm(2026, 12, 7, 16, 11))
    labb.tick(tyst)
    # En överföring 16.30 (efter Oslos ordertid) hör till Stockholms stängning, inte Oslos.
    klocka(stockholm(2026, 12, 7, 16, 30))
    ov = labb.overfor(lid, a, b, "100")
    assert ov.data["tillfalle"] == "2026-12-07/stangning"
    kor_dygn(labb, klocka, date(2026, 12, 7), fran=(16, 30))
    liga = labb.liga(lid)
    eq = next(x for x in liga.affarer if x["ticker"] == "EQNR")
    assert eq["valuta"] == "NOK" and eq["valutakurs"] == "0.9" and eq["antal"] == 10
    assert liga.overforingar[ov.order_id].status == "genomford"
    assert granskning.kontrollera_allt(labb) == []


def test_avkastning_per_sektor_och_hallbarhet(labb, ligafil, klocka):
    lid, a, b = forbered(labb, ligafil, klocka, oslo=True, slut=None, riskfri_ranta_ar='"0.02"')
    klocka(stockholm(2026, 12, 7, 10))
    labb.lagg_ordrar(lid, a, [{"ticker": "EQNR", "sida": "kop", "antal": 100},
                              {"ticker": "AAA", "sida": "kop", "antal": 100}], "api")
    for d in (7, 8):
        kor_dygn(labb, klocka, date(2026, 12, d))
    klocka(stockholm(2026, 12, 9, 10))
    labb.lagg_ordrar(lid, a, [{"ticker": "AAA", "sida": "salj", "antal": 100}], "api")
    kor_dygn(labb, klocka, date(2026, 12, 9))
    liga, t = labb.liga(lid), labb.tillstand()
    profiler = {"EQNR": {"sektor": "Energy", "bransch": "Oil & Gas Integrated"},
                "AAA": {"sektor": "Technology", "bransch": "Software - Application"}}
    rader = dict(sektorer.per_sektor(liga, t, profiler, a))
    assert set(rader) == {"Energi", "Teknik", "Ränta på kassan"}
    # Summan är värdet minus startkapital och överföringar.
    varde = liga.varden[-1][1][a]
    assert float(sum(rader.values())) == pytest.approx(float(varde - liga.startkapital - vy.overfort(liga, a)), abs=0.05)
    assert rader["Teknik"] > 0  # AAA steg 1 kr per dag
    # Hållbarhet: dag 1 och 2 ungefär hälften i olja, dag 3 bara olja.
    andel = sektorer.andelar(liga, t, profiler, a)
    h = sektorer.matare(andel, "hallbarhet")
    assert h["dagar"] == 3 and h["poang_nu"] == 0
    eq = 100 * 250 * 0.9
    dag1 = eq / (eq + 100 * float(t.kurs("AAA", date(2026, 12, 7))))
    assert dag1 < h["andel"] < 1 and h["poang"] == round(100 * (1 - h["andel"]))
    assert h["per_kategori"]["fossil"] == pytest.approx(h["andel"])
    # Etik: inget i vapen och försvar.
    assert sektorer.matare(andel, "etik")["poang"] == 100
    # Räknas AAA som försvar blir etikpoängen 100 minus AAA:s andel i snitt.
    forsvar = dict(profiler, AAA={"sektor": "Industrials", "bransch": "Aerospace & Defense"})
    e = sektorer.matare(sektorer.andelar(liga, t, forsvar, a), "etik")
    assert 0 < e["poang"] < 100 and e["poang_nu"] == 100  # AAA är såld
    listor = sektorer.matarlistor(liga, t, profiler)
    assert set(listor) == {"hallbarhet", "etik"}
    assert listor["hallbarhet"][-1][0] == b and listor["hallbarhet"][-1][1]["poang"] is None  # bara kassa
    assert sektorer.sektor(profiler, "OKAND") == "Okänd sektor"
    assert liga.ranta[a] > Decimal(0)
