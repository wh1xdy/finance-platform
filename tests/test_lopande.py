"""Löpande fyllning ("Investopedia-läget", december 2026): en order fylls till första avslutet i
första hela minuten minst 30 sekunder efter tidsstämpeln som bevisar att den fanns."""

from __future__ import annotations

from datetime import date, datetime, timezone

import pytest

from portfoljlabbet import Fel, granskning
from portfoljlabbet.tid import STOCKHOLM, fran_iso
from tests.conftest import stockholm
from tests.test_motor import forbered, kor_dag, tyst

LOPANDE = {"slut": None, "fyllning": '{ typ = "lopande", minuter_fore = 15 }'}


def epok(y, m, d, hh, mm) -> int:
    return int(stockholm(y, m, d, hh, mm).timestamp())


def lokal(iso_tid: str) -> str:
    return fran_iso(iso_tid).astimezone(STOCKHOLM).strftime("%Y-%m-%d %H:%M")


def kop(labb, lid, a, ticker="AAA", antal=10, sida="kop"):
    return labb.lagg_ordrar(lid, a, [{"ticker": ticker, "sida": sida, "antal": antal}], "api")[0]


def test_order_fylls_forsta_minuten_efter_stampeln(labb, ligafil, klocka):
    lid, a, b = forbered(labb, ligafil, klocka, **LOPANDE)
    klocka(datetime(2026, 12, 7, 11, 32, 5, tzinfo=STOCKHOLM))
    k = kop(labb, lid, a)
    assert k.data.get("tillfalle") is None
    o = labb.liga(lid).ordrar[k.order_id]
    assert o.lopande and lokal(o.fylls_fran) == "2026-12-07 11:33"
    # Innan minuten passerat hämtas inget.
    klocka(datetime(2026, 12, 7, 11, 33, 30, tzinfo=STOCKHOLM))
    labb.tick(tyst)
    assert labb.liga(lid).ordrar[k.order_id].status == "oppen" and labb.kalla.minutanrop == 0
    klocka(stockholm(2026, 12, 7, 11, 40))
    labb.tick(tyst)
    o = labb.liga(lid).ordrar[k.order_id]
    assert o.status == "fylld" and o.fylld_antal == 10
    rad = next(r for r in labb.liga(lid).affarer if r["order_id"] == k.order_id)
    assert rad["stangning"] == "201.53" and rad["lopande"] is True  # 200 + 153 minuter / 100
    assert lokal(rad["tid"]) == "2026-12-07 11:33"
    assert labb.liga(lid).deltagare[a].innehav == {"AAA": 10}
    # Dagens värdering vid stängningen fungerar som vanligt.
    kor_dag(labb, klocka, date(2026, 12, 7))
    assert [d for d, _, _ in labb.liga(lid).varden] == ["2026-12-07"]
    assert granskning.kontrollera_allt(labb) == []


def test_fyllningstid_utanfor_oppettiderna(labb, ligafil, klocka):
    lid, a, _ = forbered(labb, ligafil, klocka, **LOPANDE)
    klocka(stockholm(2026, 12, 7, 8, 10))
    fore = kop(labb, lid, a)
    klocka(datetime(2026, 12, 7, 17, 29, 50, tzinfo=STOCKHOLM))
    sent = kop(labb, lid, a)
    l = labb.liga(lid)
    assert lokal(l.ordrar[fore.order_id].fylls_fran) == "2026-12-07 09:00"
    assert lokal(l.ordrar[sent.order_id].fylls_fran) == "2026-12-08 09:00"


def test_stampeln_ar_beviset_inte_serverns_klocka(labb, ligafil, klocka, tsa):
    """Kommer stämpeln senare (TSA nere) räknas fyllningstiden från stämpeln."""
    lid, a, _ = forbered(labb, ligafil, klocka, **LOPANDE)
    klocka(stockholm(2026, 12, 7, 11, 0))
    tsa["tid"] = datetime(2026, 12, 7, 10, 20, 10, tzinfo=timezone.utc).isoformat()  # 11:20:10
    k = kop(labb, lid, a)
    tsa["tid"] = None
    assert lokal(labb.liga(lid).ordrar[k.order_id].fylls_fran) == "2026-12-07 11:21"


def test_illikvid_aktie_fylls_till_stangningskursen(labb, ligafil, klocka):
    lid, a, _ = forbered(labb, ligafil, klocka, **LOPANDE)
    klocka(stockholm(2026, 12, 7, 11, 0))
    k = kop(labb, lid, a, "CCC", 100)
    klocka(stockholm(2026, 12, 7, 15, 0))
    labb.tick(tyst)
    assert labb.liga(lid).ordrar[k.order_id].status == "oppen"
    kor_dag(labb, klocka, date(2026, 12, 7))
    o = labb.liga(lid).ordrar[k.order_id]
    rad = next(r for r in labb.liga(lid).affarer if r["order_id"] == k.order_id)
    assert o.status == "fylld" and rad["stangning"] == "10" and rad["lopande"] is True
    assert granskning.kontrollera_allt(labb) == []


def test_kan_inte_makuleras_eller_forseglas(labb, ligafil, klocka):
    lid, a, _ = forbered(labb, ligafil, klocka, **LOPANDE)
    klocka(stockholm(2026, 12, 7, 11, 0))
    k = kop(labb, lid, a)
    with pytest.raises(Fel, match="kan inte makuleras"):
        labb.makulera(lid, a, k.order_id)
    with pytest.raises(Fel, match="löpande fyllning"):
        labb.lagg_forseglade(lid, a, [{"order_id": "f_" + "0" * 16, "runda": 1, "chiffer": "x"}], "webb")
    assert labb.forsegling_info(labb.liga(lid), "STO") is None


def test_salj_fore_kop_i_samma_minut(labb, ligafil, klocka):
    lid, a, _ = forbered(labb, ligafil, klocka, **LOPANDE)
    klocka(stockholm(2026, 12, 7, 10, 0))
    kop(labb, lid, a, "AAA", 450)  # cirka 91 000 kr
    klocka(stockholm(2026, 12, 7, 10, 10))
    labb.tick(tyst)
    assert labb.liga(lid).deltagare[a].kassa < 10_000
    labb.kalla.minuter["BBB B"] = {epok(2026, 12, 7, 11, m): ("50", 500) for m in range(0, 60)}
    klocka(stockholm(2026, 12, 7, 11, 0))
    kv = labb.lagg_ordrar(lid, a, [{"ticker": "BBB B", "sida": "kop", "antal": 1000},
                                   {"ticker": "AAA", "sida": "salj", "antal": 450}], "api")
    klocka(stockholm(2026, 12, 7, 11, 10))
    labb.tick(tyst)
    l = labb.liga(lid)
    assert l.ordrar[kv[1].order_id].status == "fylld" and l.ordrar[kv[0].order_id].status == "fylld"
    assert l.deltagare[a].innehav == {"BBB B": 1000}


def test_utdelning_raknas_pa_innehavet_vid_dagens_borjan(labb, ligafil, klocka):
    lid, a, _ = forbered(labb, ligafil, klocka, **LOPANDE)
    klocka(stockholm(2026, 12, 7, 10, 0))
    kop(labb, lid, a, "AAA", 100)
    kor_dag(labb, klocka, date(2026, 12, 7))
    labb.kalla.meta[date(2026, 12, 8)] = {"utdelningar": {"AAA": "2"}}
    klocka(stockholm(2026, 12, 8, 10, 0))
    kop(labb, lid, a, "AAA", 100)  # köpt på x-dagen: ingen utdelning för dessa
    klocka(stockholm(2026, 12, 8, 10, 10))
    labb.tick(tyst)
    kor_dag(labb, klocka, date(2026, 12, 8))
    l = labb.liga(lid)
    assert l.deltagare[a].innehav == {"AAA": 200}
    utd = [b for b in l.bolagshandelser if b["typ"] == "utdelning"]
    assert [(b["antal"], b["belopp"]) for b in utd] == [(100, "200.00")]
    assert granskning.kontrollera_allt(labb) == []


def test_andra_ser_ordern_forst_nar_den_fyllts(labb, ligafil, klocka):
    lid, a, b = forbered(labb, ligafil, klocka, **LOPANDE)
    klocka(stockholm(2026, 12, 7, 11, 0))
    k = kop(labb, lid, a)

    def synlig(vem):
        return {p["nr"]: p for p in granskning.exportera(labb, lid, vem)["kedja"]}[k.nr]["data"] is not None

    assert synlig(a) and not synlig(b)
    klocka(stockholm(2026, 12, 7, 11, 10))
    labb.tick(tyst)
    assert synlig(b)
    ut = granskning.exportera(labb, lid, b)
    assert granskning.kontrollera_export(ut)[0] == []


def test_usa_med_valuta_ur_minutdatan(labb, ligafil, klocka):
    lid, a, _ = forbered(labb, ligafil, klocka, usa=True, **LOPANDE)
    klocka(stockholm(2026, 12, 7, 11, 0))
    k = kop(labb, lid, a, "AAPL", 10)  # New York är stängt: fylls vid öppningen 15.30
    assert lokal(labb.liga(lid).ordrar[k.order_id].fylls_fran) == "2026-12-07 15:30"
    klocka(stockholm(2026, 12, 7, 15, 40))
    labb.tick(tyst)
    rad = next(r for r in labb.liga(lid).affarer if r["order_id"] == k.order_id)
    assert (rad["stangning"], rad["valutakurs"], rad["valuta"]) == ("300", "10", "USD")
    assert granskning.kontrollera_allt(labb) == []


def test_lopande_order_i_webben(labb, ligafil, klocka):
    import re

    from fastapi.testclient import TestClient

    from portfoljlabbet.webb import app as webbapp

    lid, a, _ = forbered(labb, ligafil, klocka, **LOPANDE)
    klocka(stockholm(2026, 12, 7, 11, 0))
    webbapp.satt_labb(labb)
    try:
        k = TestClient(webbapp.app)
        k.post("/logga-in", data={"smeknamn": "Alex", "losenord": "hemligt-losen-1"})
        sida = k.get(f"/liga/{lid}/aktie/AAA").text
        assert 'data-lopande="1"' in sida and "kan inte ångras" in sida and "data-runda" not in sida
        csrf = re.search(r'name="csrf" value="([^"]+)"', sida).group(1)
        r = k.post(f"/liga/{lid}/order", data={"ticker": "AAA", "sida": "kop", "antal": "5", "csrf": csrf,
                                               "tillbaka": f"/liga/{lid}/aktie/AAA"})
        assert "Ordern är lagd" in r.text and "Fylls till första avslutet från kl. 11:01" in r.text
        assert "Makulera" not in k.get(f"/liga/{lid}").text
        assert "Löpande" in k.get(f"/liga/{lid}/regler").text
        assert k.post(f"/liga/{lid}/forseglad", data={"csrf": csrf, "order_id": "f_" + "0" * 16, "runda": "1",
                                                      "chiffer": "x"}).status_code == 400
    finally:
        webbapp.satt_labb(None)


def test_yahoos_minutdata_tolkas_ratt(monkeypatch):
    """Yahoo: första stapeln i svaret har volym 0 och sista är en ofullständig stapel för pågående minut."""
    import json as _json

    import httpx

    from portfoljlabbet.kurser.yahoo import Yahoo

    start = datetime(2026, 12, 2, 15, 29, tzinfo=timezone.utc)
    s0 = int(start.timestamp())
    svar = {"chart": {"result": [{"timestamp": [s0 - 1800, s0 - 60, s0, s0 + 60, s0 + 101],
                                  "indicators": {"quote": [{"open": [330.0, 338.1, 338.5, None, 338.5],
                                                            "volume": [0, 9000, 4857, None, 0]}]}}]}}

    class Svar:
        status_code = 200
        text = _json.dumps(svar)

    monkeypatch.setattr(httpx.Client, "get", lambda self, url, params=None: Svar())
    m = Yahoo(paus=0).hamta_minuter({"VOLV B": "VOLV-B.ST"}, start, start)
    assert m.kurser["VOLV B"] == [[s0, "338.5", 4857]]
