from __future__ import annotations

import re
from datetime import date

import pytest
from fastapi.testclient import TestClient

from portfoljlabbet.webb import app as webbapp
from tests.conftest import stockholm
from tests.test_motor import kor_dag, tyst


@pytest.fixture
def klient(labb):
    webbapp.satt_labb(labb)
    yield TestClient(webbapp.app)
    webbapp.satt_labb(None)


def csrf(html: str) -> str:
    return re.search(r'name="csrf" value="([^"]+)"', html).group(1)


def test_hela_flodet(labb, ligafil, klocka, klient, falsk_forsegling):
    klocka(stockholm(2026, 12, 2))
    liga = labb.skapa_liga(ligafil())
    lank = labb.skapa_inbjudningar(liga.id, 1)[0]
    kod = lank.rsplit("/", 1)[1]

    r = klient.get(f"/inbjudan/{kod}")
    assert r.status_code == 200 and "Courtage" in r.text and liga.parametrar_hash in r.text
    r = klient.post(f"/inbjudan/{kod}", data={"smeknamn": "Kompis", "losenord": "hemligt-losen-9",
                                              "losenord2": "hemligt-losen-9", "godkant": "fel"})
    assert r.status_code == 400
    r = klient.post(f"/inbjudan/{kod}", data={"smeknamn": "Kompis", "losenord": "hemligt-losen-9",
                                              "losenord2": "hemligt-losen-9", "godkant": liga.parametrar_hash})
    assert r.status_code == 200 and "Du är med i ligan" in r.text
    assert klient.get(f"/inbjudan/{kod}").status_code == 404  # engångslänk

    klocka(stockholm(2026, 12, 4, 20))
    labb.tick(tyst)
    klocka(stockholm(2026, 12, 7, 10))
    sida = klient.get(f"/liga/{liga.id}").text
    assert "17:15" in sida
    aktiesida = klient.get(f"/liga/{liga.id}/aktie/AAA").text
    assert "Nyckeltal" in aktiesida and "orderformular" in aktiesida
    runda = int(re.search(r'data-runda="(\d+)"', aktiesida).group(1))
    aid = re.search(r'data-anvandare="([^"]+)"', aktiesida).group(1)
    oid = "f_" + "1" * 16
    chiffer = falsk_forsegling.forsegla(runda, {"liga_id": liga.id, "anvandare_id": aid, "order_id": oid,
                                                "ticker": "AAA", "sida": "kop", "antal": 10})
    falt = {"order_id": oid, "runda": str(runda), "chiffer": chiffer}
    r = klient.post(f"/liga/{liga.id}/forseglad", data=dict(falt, csrf="fel"))
    assert r.status_code == 400
    r = klient.post(f"/liga/{liga.id}/forseglad", data=dict(falt, csrf=csrf(sida)))
    assert "förseglad och lagd" in r.text and "Förseglad order" in r.text

    # API
    r = klient.post("/konto/nyckel", data={"namn": "bot", "csrf": csrf(sida)})
    nyckel = re.search(r"(lab_[A-Za-z0-9_\-]+)", r.text).group(1)
    h = {"Authorization": f"Bearer {nyckel}"}
    assert klient.get("/api/v1/ligor").status_code == 401
    assert klient.get("/api/v1/ligor", headers=h).json()[0]["nasta_tillfalle"] == "2026-12-07/stangning"
    r = klient.post(f"/api/v1/ligor/{liga.id}/order", headers=h, json={"ordrar": [
        {"ticker": "BBB B", "sida": "kop", "antal": 20}, {"ticker": "CCC", "sida": "kop", "antal": 100}]})
    assert r.status_code == 200
    kvitton = r.json()["kvitton"]
    oid = kvitton[1]["order_id"]
    assert klient.delete(f"/api/v1/ligor/{liga.id}/order/{oid}", headers=h).status_code == 200
    r = klient.post(f"/api/v1/ligor/{liga.id}/order", headers=h, json={"ordrar": [
        {"ticker": "FINNS EJ", "sida": "kop", "antal": 1}]})
    assert r.status_code == 400 and "aktieurval" in r.json()["fel"]

    kor_dag(labb, klocka, date(2026, 12, 7))
    p = klient.get(f"/api/v1/ligor/{liga.id}/portfolj", headers=h).json()
    assert {i["ticker"]: i["antal"] for i in p["innehav"]} == {"AAA": 10, "BBB B": 20}
    for url in ("", "/topplista", "/aktier", "/aktier?sortera=upp", "/historik", "/regler", "/aktie/BBB%20B",
                "/aktie/AAA?intervall=1a"):
        r = klient.get(f"/liga/{liga.id}{url}")
        assert r.status_code == 200, url
    assert "Content-Security-Policy" in r.headers
    assert klient.get("/om").status_code == 200 and klient.get("/api").status_code == 200
    assert klient.get(f"/api/v1/ligor/{liga.id}/topplista", headers=h).json()["rader"][0]["smeknamn"] == "Kompis"
    export = klient.get(f"/liga/{liga.id}/export.json").json()
    from portfoljlabbet import granskning
    problem, _ = granskning.kontrollera_export(export, klient.get(f"/liga/{liga.id}/kvitton.json").json())
    assert problem == []


def test_inloggning_och_ta_bort_konto(labb, klient):
    labb.skapa_anvandare("Alex", "hemligt-losen-1")
    assert klient.post("/logga-in", data={"smeknamn": "Alex", "losenord": "fel-losen-xx"}).status_code == 400
    r = klient.post("/logga-in", data={"smeknamn": "alex", "losenord": "hemligt-losen-1"})
    assert "Mina ligor" in r.text
    sida = klient.get("/konto").text
    r = klient.post("/konto/ta-bort", data={"bekrafta": "Alex", "csrf": csrf(sida)})
    assert "Logga in" in r.text
    assert klient.post("/logga-in", data={"smeknamn": "Alex", "losenord": "hemligt-losen-1"}).status_code == 400
