"""Säkerhetsgenomgången inför Vinterligan (2 dec 2026)."""

from __future__ import annotations

from portfoljlabbet import Fel, granskning
from portfoljlabbet.webb import app as webbapp
from tests.conftest import stockholm
from tests.test_motor import forbered, tyst
from tests.test_webb import csrf, klient  # noqa: F401  (fixturen)


def test_stockholms_fyllning_visar_inte_kvallens_usa_order(labb, ligafil, klocka):
    """Exporten visade allt fram till senaste fyllningen. Med två marknader fylls Stockholm
    18.15 och då syntes andras USA-order i klartext fram till ordertiden 21.45."""
    lid, a, b = forbered(labb, ligafil, klocka, usa=True)
    klocka(stockholm(2026, 12, 7, 10))
    k = labb.lagg_ordrar(lid, a, [{"ticker": "AAPL", "sida": "kop", "antal": 3}], "api")[0]
    m = labb.lagg_ordrar(lid, a, [{"ticker": "AAPL", "sida": "kop", "antal": 1}], "api")[0]
    labb.makulera(lid, a, m.order_id)
    for hh, mm in ((17, 16), (18, 20)):
        klocka(stockholm(2026, 12, 7, hh, mm))
        labb.tick(tyst)
    assert "2026-12-07/stangning" in labb.liga(lid).fyllda

    def synliga(vem):
        ut = granskning.exportera(labb, lid, vem)
        return {p["nr"] for p in ut["kedja"] if p["data"] is not None}, ut

    for_b, ut = synliga(b)
    assert k.nr not in for_b and m.nr not in for_b
    assert {k.nr, m.nr} <= synliga(a)[0]  # egna order syns alltid
    problem, _ = granskning.kontrollera_export(ut)
    assert problem == []

    for hh, mm in ((21, 46), (22, 50)):
        klocka(stockholm(2026, 12, 7, hh, mm))
        labb.tick(tyst)
    for_b, ut = synliga(b)
    assert {k.nr, m.nr} <= for_b
    assert granskning.kontrollera_export(ut)[0] == []


def test_order_efter_ordertiden_syns_inte_vid_kvallens_fyllning(labb, ligafil, klocka):
    """En order 17.20 hör till morgondagen men låg före 18.15-fyllningen i kedjan."""
    lid, a, b = forbered(labb, ligafil, klocka)
    klocka(stockholm(2026, 12, 7, 17, 16))
    labb.tick(tyst)
    klocka(stockholm(2026, 12, 7, 17, 20))
    k = labb.lagg_ordrar(lid, a, [{"ticker": "AAA", "sida": "kop", "antal": 2}], "api")[0]
    assert k.data["tillfalle"] == "2026-12-08/stangning"
    klocka(stockholm(2026, 12, 7, 18, 20))
    labb.tick(tyst)
    ut = granskning.exportera(labb, lid, b)
    assert {p["nr"]: p for p in ut["kedja"]}[k.nr]["data"] is None


def test_formular_fran_annan_sajt_avvisas(labb, klient):  # noqa: F811
    labb.skapa_anvandare("Alex", "hemligt-losen-1")
    data = {"smeknamn": "Alex", "losenord": "hemligt-losen-1"}
    assert klient.post("/logga-in", data=data, headers={"Origin": "https://ond.example"}).status_code == 403
    assert klient.post("/logga-in", data=data, headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403
    assert klient.post("/logga-in", data=data, headers={"Origin": "null"}).status_code == 403
    # Så skickar en riktig webbläsare sajtens eget formulär (Origin kan vara null beroende på policy).
    r = klient.post("/logga-in", data=data, headers={"Origin": "null", "Sec-Fetch-Site": "same-origin"})
    assert "Mina ligor" in r.text
    r = klient.post("/logga-in", data=data, headers={"Origin": "http://testserver"})
    assert "Mina ligor" in r.text
    assert klient.get("/").headers["referrer-policy"] == "same-origin"
    # API:et använder nycklar, inte kakor, och påverkas inte.
    assert klient.get("/api/v1/ligor", headers={"Origin": "https://ond.example"}).status_code == 401


def test_nyckel_kan_inte_planteras_via_adressen(labb, klient):  # noqa: F811
    labb.skapa_anvandare("Alex", "hemligt-losen-1")
    klient.post("/logga-in", data={"smeknamn": "Alex", "losenord": "hemligt-losen-1"})
    assert "lab_PLANTERAD" not in klient.get("/konto?ny_nyckel=lab_PLANTERAD").text
    sida = klient.get("/konto").text
    r = klient.post("/konto/nyckel", data={"namn": "bot", "csrf": csrf(sida)})
    assert "Din nya nyckel visas bara nu" in r.text and "bot" in r.text


def test_utloggning_raderar_saker_kaka(labb, klient, monkeypatch):  # noqa: F811
    labb.skapa_anvandare("Alex", "hemligt-losen-1")
    klient.post("/logga-in", data={"smeknamn": "Alex", "losenord": "hemligt-losen-1"})
    sida = klient.get("/konto").text
    monkeypatch.setattr(webbapp, "cookienamn", lambda: "labbet")
    r = klient.post("/logga-ut", data={"csrf": csrf(sida)}, follow_redirects=False)
    kaka = r.headers["set-cookie"].lower()
    assert "max-age=0" in kaka and "httponly" in kaka and "path=/" in kaka


def test_inloggningsspärr_per_konto(labb, klocka):
    klocka(stockholm(2026, 12, 2, 10))
    labb.skapa_anvandare("Alex", "hemligt-losen-1")
    for _ in range(10):
        try:
            labb.logga_in("alex", "fel-losen-xx")
        except Fel:
            pass
    try:
        labb.logga_in("Alex", "hemligt-losen-1")
        raise AssertionError("spärren gällde bara en stavning")
    except Fel as e:
        assert "Vänta en kvart" in str(e)
    # Påhittade namn lämnar inga spår i minnet.
    for i in range(50):
        try:
            labb.logga_in(f"finns-inte-{i}", "x" * 12)
        except Fel:
            pass
    assert len(labb._inloggningsfel) == 1
    klocka(stockholm(2026, 12, 2, 10, 16))
    assert labb.logga_in("Alex", "hemligt-losen-1")


def test_for_langt_losenord(labb):
    try:
        labb.skapa_anvandare("Alex", "x" * 1000)
        raise AssertionError
    except Fel as e:
        assert "högst" in str(e)


def test_hsts(labb, klient):  # noqa: F811
    import dataclasses
    assert "strict-transport-security" not in klient.get("/").headers  # http lokalt
    labb.konfig = dataclasses.replace(labb.konfig, saker_cookie=True)
    assert "max-age" in klient.get("/").headers["strict-transport-security"]

