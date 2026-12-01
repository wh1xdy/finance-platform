from __future__ import annotations

from datetime import date

import pytest
from fastapi.testclient import TestClient

from portfoljlabbet import live, marknad
from portfoljlabbet.webb import app as webbapp
from tests.conftest import stockholm
from tests.test_motor import forbered, kor_dag


def serie(typ: str, varden: list[tuple[str, float]], valuta: str = "SEK") -> dict:
    return {"meta": {"type": [typ]}, typ: [{"asOfDate": d, "currencyCode": valuta, "reportedValue": {"raw": v}}
                                          for d, v in varden]}


KVARTAL = ["2025-09-30", "2025-12-31", "2026-03-31", "2026-06-30", "2026-09-30"]


def kv(typ: str, varden: list[float], valuta: str = "SEK") -> dict:
    return serie(f"quarterly{typ}", list(zip(KVARTAL, varden)), valuta)


def rapport(valuta: str = "SEK") -> list[dict]:
    return [
        kv("DilutedEPS", [1, 1, 1, 1, 1.5], valuta),            # 12 mån: 4,5
        kv("TotalRevenue", [80, 100, 100, 100, 100], valuta),     # 12 mån: 400, kvartal +25 %
        kv("NetIncome", [10, 10, 10, 10, 10], valuta),            # 40
        kv("EBIT", [15, 15, 15, 15, 15], valuta),                 # 60
        kv("EBITDA", [20, 20, 20, 20, 20], valuta),               # 80
        kv("GrossProfit", [40, 40, 40, 40, 40], valuta),          # 160
        kv("PretaxIncome", [12.5] * 5, valuta), kv("TaxProvision", [2.5] * 5, valuta),  # skatt 20 %
        kv("StockholdersEquity", [180, 190, 195, 198, 220], valuta),  # snitt (220+180)/2 = 200
        kv("OrdinarySharesNumber", [10] * 5, valuta),
        kv("TotalAssets", [500] * 5, valuta), kv("CurrentLiabilities", [100] * 5, valuta),
        kv("NetDebt", [40] * 5, valuta), kv("InvestedCapital", [300] * 5, valuta),
        serie("annualTotalRevenue", [("2024-12-31", 300), ("2025-12-31", 360)], valuta),
        serie("annualDilutedEPS", [("2024-12-31", 3), ("2025-12-31", 4)], valuta),
    ]


def test_albins_nyckeltal():
    n = marknad.berakna([["2026-11-30", 90.0]], [["2026-05-01", 4.5]], rapport(), {"SEK": 1.0}, date(2026, 12, 1))
    assert n["pe"] == pytest.approx(20)                    # 90 / 4,5
    assert n["borsvarde"] == pytest.approx(900)            # 90 × 10
    assert n["ps"] == pytest.approx(900 / 400)
    assert n["pek"] == pytest.approx(900 / 220)
    assert n["ev_ebit"] == pytest.approx(940 / 60)         # (900 + 40) / 60
    assert n["bruttomarginal"] == pytest.approx(0.4)
    assert n["rorelsemarginal"] == pytest.approx(0.15)
    assert n["vinstmarginal"] == pytest.approx(0.1)
    assert n["roe"] == pytest.approx(40 / 200)
    assert n["roce"] == pytest.approx(60 / 400)            # 500 − 100
    assert n["roic"] == pytest.approx(60 * 0.8 / 300)
    assert n["oms_tillvaxt_kvartal"] == pytest.approx(0.25)
    assert n["oms_tillvaxt_ar"] == pytest.approx(0.2)
    assert n["vinst_tillvaxt_ar"] == pytest.approx(1 / 3)
    assert n["peg"] == pytest.approx(20 / (100 / 3))
    assert n["nettoskuld_ebitda"] == pytest.approx(0.5)
    assert n["soliditet"] == pytest.approx(220 / 500)
    assert n["direktavkastning"] == pytest.approx(0.05)


def test_rapport_i_annan_valuta_och_bank():
    # Rapport i EUR (11 kr), aktien handlas i SEK: P/E räknas i SEK.
    n = marknad.berakna([["2026-11-30", 99.0]], [], rapport("EUR"), {"SEK": 1.0, "EUR": 11.0}, date(2026, 12, 1))
    assert n["pe"] == pytest.approx(99 / (4.5 * 11))
    assert n["roe"] == pytest.approx(0.2)  # kvoter mellan rapportposter påverkas inte
    bank = [s for s in rapport() if not s["meta"]["type"][0].endswith(("EBIT", "EBITDA", "GrossProfit"))]
    n = marknad.berakna([["2026-11-30", 90.0]], [], bank, {"SEK": 1.0}, date(2026, 12, 1))
    assert n["ev_ebit"] is None and n["ev"] is None and n["roce"] is None and n["nettoskuld_ebitda"] is None
    assert n["pe"] == pytest.approx(20)


def test_live_stallning(labb, ligafil, klocka, monkeypatch):
    lid, a, b = forbered(labb, ligafil, klocka)
    klocka(stockholm(2026, 12, 7, 10))
    labb.lagg_ordrar(lid, a, [{"ticker": "AAA", "sida": "kop", "antal": 100}], "webb")
    kor_dag(labb, klocka, date(2026, 12, 7))
    klocka(stockholm(2026, 12, 8, 11))
    anrop = []

    def falsk(self, symboler):
        anrop.append(list(symboler))
        return {"AAA.ST": (150.0, 1796200000)}

    monkeypatch.setattr(live.Livekurser, "_hamta_batch", falsk)
    webbapp.livekurser = live.Livekurser()
    webbapp.satt_labb(labb)
    try:
        k = TestClient(webbapp.app)
        r = k.post("/logga-in", data={"smeknamn": "Alex", "losenord": "hemligt-losen-1"})
        assert r.status_code == 200
        d = k.get(f"/liga/{lid}/live.json").json()
        k.get(f"/liga/{lid}/live.json")  # andra anropet inom cachetiden går inte till Yahoo
    finally:
        webbapp.satt_labb(None)
    assert anrop == [["AAA.ST"]]
    alex = next(r for r in d["rader"] if r["egen"])
    kassa = labb.liga(lid).deltagare[a].kassa
    assert alex["varde"] == pytest.approx(float(kassa) + 100 * 150)
    gar = labb.liga(lid).varden[-1][1][a]
    assert alex["idag"] == pytest.approx((float(kassa) + 15000) / float(gar) - 1)
    assert d["oppet"] == ["Stockholm"]
    assert [r["namn"] for r in d["rader"]] == ["Alex", "Kompis"]  # högst värde först


def test_kursgrafen_paastar_aldrig_mer_historik_an_den_har(labb, ligafil, klocka):
    """Albins fynd: utan marknadsdata visade "1 år" bara ligans 25 dagar."""
    import json
    from datetime import timedelta

    from portfoljlabbet.marknad import SCHEMA

    lid, a, _ = forbered(labb, ligafil, klocka)
    klocka(stockholm(2026, 12, 7, 19))
    webbapp.satt_labb(labb)
    try:
        k = TestClient(webbapp.app)
        k.post("/logga-in", data={"smeknamn": "Alex", "losenord": "hemligt-losen-1"})
        sida = k.get(f"/liga/{lid}/aktie/AAA?intervall=1a").text
        assert 'aria-current="true">1 mån' in sida and 'chip saknas" title="Kurshistoriken räcker inte så långt bakåt">1 år' in sida
        # Med två års historik: 1 år räknas från stängningen närmast före samma datum i fjol.
        start = date(2024, 12, 1)
        hist = [[(start + timedelta(days=i)).isoformat(), 100.0 + i * 0.1] for i in range(735)]
        labb.db.execute(SCHEMA)
        labb.db.execute("INSERT INTO marknadsdata VALUES (?, ?, ?)",
                        ("AAA", "2026-12-07", json.dumps({"historik": hist, "nyckeltal": {}})))
        sida = k.get(f"/liga/{lid}/aktie/AAA?intervall=1a").text
    finally:
        webbapp.satt_labb(None)
    assert 'aria-current="true">1 år' in sida and ">1 år</span>" in sida
