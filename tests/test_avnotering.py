"""Avnoterade bolag i en liga utan slutdag: innehavet blir kassa till sista kursen."""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal

import pytest

from portfoljlabbet import Fel, granskning, kalender, sektorer
from tests.conftest import stockholm
from tests.test_motor import forbered, kor_dag

OPPEN = {"slut": None}


def handelsdagar(fran: date, antal: int) -> list[date]:
    ut, d = [], fran
    while len(ut) < antal:
        if kalender.handelsdag(d, "STO"):
            ut.append(d)
        d += timedelta(days=1)
    return ut


def test_avnoterad_aktie_blir_kassa_till_sista_kursen(labb, ligafil, klocka):
    lid, a, b = forbered(labb, ligafil, klocka, **OPPEN)
    assert labb.liga(lid).parametrar["avnotering_dagar"] == 10
    klocka(stockholm(2026, 12, 7, 10))
    labb.lagg_ordrar(lid, a, [{"ticker": "BBB B", "sida": "kop", "antal": 100}], "webb")
    kor_dag(labb, klocka, date(2026, 12, 7))
    labb.kalla.borta["BBB B"] = date(2026, 12, 8)
    klocka(stockholm(2026, 12, 8, 10))
    salj = labb.lagg_ordrar(lid, a, [{"ticker": "BBB B", "sida": "salj", "antal": 100}], "webb")[0]
    # Med tre aktier i testet registreras en dag där en aktie saknas först nästa dag (spärren kräver
    # nästan full täckning samma dag), så räkna registrerade dagar utan kurs i stället för kalenderdagar.
    fore = None
    for d in handelsdagar(date(2026, 12, 8), 12):
        kor_dag(labb, klocka, d)
        t, l = labb.tillstand(), labb.liga(lid)
        utan = sum(1 for (dag, m) in t.kursmeta if dag >= date(2026, 12, 8) and "BBB B" not in t.kurser[dag])
        if utan < 10:
            assert l.deltagare[a].innehav == {"BBB B": 100} and "BBB B" not in l.avnoterade
            fore = l.varden[-1][1][a]
        else:
            break
    l = labb.liga(lid)
    assert l.deltagare[a].innehav == {} and "BBB B" in l.avnoterade
    rad = next(x for x in l.bolagshandelser if x["typ"] == "avnotering")
    assert (rad["antal"], rad["kurs"], rad["belopp"]) == (100, "50", "5000.00")
    assert l.ordrar[salj.order_id].status == "avvisad" and "avnoterad" in l.ordrar[salj.order_id].kommentar
    assert l.varden[-1][1][a] == pytest.approx(fore)  # värdet hoppar inte
    with pytest.raises(Fel, match="avnoterad"):
        labb.lagg_ordrar(lid, a, [{"ticker": "BBB B", "sida": "kop", "antal": 1}], "webb")
    # Resultatet per sektor räknar avnoteringen som en försäljning.
    profiler = {"BBB B": {"sektor": "Industrials", "bransch": "x"}}
    bidrag = dict(sektorer.per_sektor(l, labb.tillstand(), profiler, a))
    assert bidrag["Industri"] == pytest.approx(Decimal("5000.00") - next(
        Decimal(x["belopp"]) + Decimal(x["courtage"]) for x in l.affarer if x["ticker"] == "BBB B"))
    assert granskning.kontrollera_allt(labb) == []


def test_liga_utan_parametern_fryser_som_forut(labb, ligafil, klocka):
    lid, a, _ = forbered(labb, ligafil, klocka, **OPPEN)
    l = labb.liga(lid)
    del l.parametrar["avnotering_dagar"]  # som en liga skapad före regeln
    klocka(stockholm(2026, 12, 7, 10))
    labb.lagg_ordrar(lid, a, [{"ticker": "BBB B", "sida": "kop", "antal": 100}], "webb")
    kor_dag(labb, klocka, date(2026, 12, 7))
    labb.kalla.borta["BBB B"] = date(2026, 12, 8)
    for d in handelsdagar(date(2026, 12, 8), 11):
        kor_dag(labb, klocka, d)
    assert labb.liga(lid).deltagare[a].innehav == {"BBB B": 100}


def test_api_kurser_och_kursmeta(labb, ligafil, klocka):
    """Felet: /api/v1/kurser slog upp metadata per datum, men den ligger per datum och marknad."""
    from fastapi.testclient import TestClient

    from portfoljlabbet.webb import app as webbapp

    lid, a, _ = forbered(labb, ligafil, klocka, usa=True, **OPPEN)
    labb.kalla.meta[date(2026, 12, 7)] = {"utdelningar": {"AAA": "2"}}
    klocka(stockholm(2026, 12, 7, 10))
    kor_dag(labb, klocka, date(2026, 12, 7))
    klocka(stockholm(2026, 12, 8, 1))
    labb.tick(lambda *x: None)
    nyckel = labb.ny_api_nyckel(a, "bot")
    webbapp.satt_labb(labb)
    try:
        k = TestClient(webbapp.app)
        h = {"Authorization": f"Bearer {nyckel}"}
        r = k.get("/api/v1/kurser?fran=2026-12-07", headers=h)
        assert r.status_code == 200 and set(r.json()["2026-12-07"]) == {"AAA", "BBB B", "CCC", "AAPL"}
        assert k.get("/api/v1/kurser?ticker=AAPL", headers=h).json()["2026-12-07"]["AAPL"]["stangning"] == "200"
        meta = k.get("/api/v1/kursmeta?fran=2026-12-07", headers=h).json()["2026-12-07"]
        assert meta["STO"]["utdelningar"] == {"AAA": "2"} and meta["US"]["valutor"] == {"USD": "10"}
    finally:
        webbapp.satt_labb(None)


def test_luckor_i_historiken_fore_start_avnoterar_inte(labb, ligafil, klocka):
    """En aktie som saknas i hela historiken före start (tillfälligt fel hos källan) och första dagen
    avnoteras inte: bara ligans egna handelsdagar räknas."""
    labb.kalla.borta["CCC"] = date(2026, 11, 1)
    lid, a, b = forbered(labb, ligafil, klocka, **OPPEN)
    kor_dag(labb, klocka, date(2026, 12, 7))
    kor_dag(labb, klocka, date(2026, 12, 8))  # med tre aktier registreras 7 december först nu
    l = labb.liga(lid)
    assert "2026-12-07/stangning" in l.fyllda
    assert "CCC" not in l.avnoterade
