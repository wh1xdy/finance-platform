"""Yahoos dagsstaplar utan stängningskurs (close = null) efter stängningen."""

from __future__ import annotations

import json
from datetime import date, datetime, timezone

from portfoljlabbet.kurser.yahoo import tolka
from tests.conftest import stockholm
from tests.test_motor import forbered, kor_dag, tyst


def _svar(stang, meta_tid, meta_pris):
    """Som Yahoos svar för VOLV-B.ST morgonen 2026-12-09: sista stapeln (8 dec) har volym men close null."""
    ts = [int(datetime(2026, 12, d, 8, tzinfo=timezone.utc).timestamp()) for d in (4, 7, 8)]
    return json.dumps({"chart": {"result": [{
        "meta": {"regularMarketTime": int(meta_tid.timestamp()), "regularMarketPrice": meta_pris},
        "timestamp": ts, "indicators": {"quote": [{"close": stang, "volume": [3401388, 2602327, 1904419]}]}}]}})


def test_sista_stapeln_utan_close_far_kursen_ur_meta():
    dagar, utan = {}, {}
    text = _svar([345.3, 346.1, None], datetime(2026, 12, 8, 16, 29, 40, tzinfo=timezone.utc), 343.2)
    tolka("VOLV B", text, date(2026, 12, 4), date(2026, 12, 8), dagar, {}, {}, utan)
    assert dagar[date(2026, 12, 8)].kurser["VOLV B"] == {"stangning": "343.2", "volym": 1904419}
    assert dagar[date(2026, 12, 7)].kurser["VOLV B"]["stangning"] == "346.1"
    assert utan == {}


def test_stapel_utan_close_annan_dag_an_meta_raknas_som_utan_kurs():
    dagar, utan = {}, {}
    text = _svar([345.3, None, 343.2], datetime(2026, 12, 8, 16, 29, 40, tzinfo=timezone.utc), 343.2)
    tolka("VOLV B", text, date(2026, 12, 4), date(2026, 12, 8), dagar, {}, {}, utan)
    assert date(2026, 12, 7) not in dagar and utan == {date(2026, 12, 7): 1}


def test_dag_med_staplar_utan_kurs_blir_inte_ingen_handel(labb, ligafil, klocka):
    """Som i produktion 2026-12-09: flera dagar hämtas på en gång och en av dem har staplar utan kurs."""
    lid, a, b = forbered(labb, ligafil, klocka)
    klocka(stockholm(2026, 12, 7, 10))
    labb.lagg_ordrar(lid, a, [{"ticker": "AAA", "sida": "kop", "antal": 10}], "webb")
    labb.kalla.utan_kurs = {date(2026, 12, 7)}
    kor_dag(labb, klocka, date(2026, 12, 7))  # ordertiden stängs; kvällen ger inga kurser
    klocka(stockholm(2026, 12, 8, 18, 20))
    labb.tick(tyst)  # hämtar 7 och 8 december; 7 december har bara staplar utan kurs
    assert (date(2026, 12, 7), "STO") not in labb.tillstand().kursmeta
    assert labb.liga(lid).deltagare[a].innehav == {}
    labb.kalla.utan_kurs = set()
    labb.tick(tyst)
    meta = labb.tillstand().kursmeta[(date(2026, 12, 7), "STO")]
    assert not meta.get("ingen_handel")
    assert labb.liga(lid).deltagare[a].innehav == {"AAA": 10}
    assert labb.liga(lid).affarer[0]["datum"] == "2026-12-07"
