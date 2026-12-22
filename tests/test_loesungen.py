"""Zuordnung unklar: fünf Lösungen (inaktiv 0/1, Vorjahrespreis, Anfrage beim Hersteller, richtiger Preis, Sonderpreis)."""

import io
from decimal import Decimal

import openpyxl
from sqlalchemy import select

from backend.database.engine import session_scope
from backend.models.entities import Article, MatchDecision
from tests.test_dubletten import _start
from tests.test_price_update import _import, _items, _ours, _setup

D = Decimal


def _case(c, app, tmp_path):
    """LED1–LED6 stehen doppelt mit anderem Preis beim Hersteller (= Zuordnung unklar), FEHLT1 fehlt dort."""
    _setup(c)
    nrs = [f"LED{i}" for i in range(1, 7)]
    _ours(c, app, tmp_path, 1, [[n, "Leuchte", "10,00", "20,00"] for n in nrs] + [["FEHLT1", "Alt", "4,00", "8,00"]])
    _import(c, app, tmp_path, "h", [["Artikelnummer", "Bezeichnung", "EK"]]
            + [[n, "x", p] for n in nrs for p in ("10,20", "11,00")], 1, "HERSTELLER")
    url = _start(c)
    return url, _items()[1]


def _solve(c, url, item, loesung, **kw):
    r = c.post(f"{url}/positionen/{item.id}", data={"csrf_token": c.csrf, "action": "loesung", "loesung": loesung,
                                                    "status": "alle", **kw})
    assert r.status_code == 200, r.text
    return r.text, _items()[1][item.article_number]


def _book(c, url, art=""):
    r = c.get(f"{url}/export{art}")
    assert r.status_code == 200, r.text
    return openpyxl.load_workbook(io.BytesIO(r.content))


def _dicts(ws):
    rows = list(ws.iter_rows(values_only=True))
    return {r[0]: dict(zip(rows[0], r)) for r in rows[1:]}


def test_alle_loesungen_bis_zur_neuen_liste(admin_client, tmp_path, app):
    c = admin_client
    url, items = _case(c, app, tmp_path)
    assert all(items[f"LED{i}"].status == "NICHT_EINDEUTIG" for i in range(1, 7))
    page = c.get(url).text
    for text in ("Artikel inaktiv? (0/1)", "Preis vom Vorjahr behalten", "beim Hersteller anfragen",
                 "richtigen Preis eintragen", "Sonderpreis eintragen", "Andere Lösung"):
        assert text in page
    assert c.get(f"{url}/export?art=anfrage").status_code == 409  # noch nichts anzufragen

    page, i = _solve(c, url, items["LED1"], "aktiv", aktiv="1")
    assert i.active and i.reviewed_at is None and "bitte noch eine Lösung" in page
    page, i = _solve(c, url, items["LED1"], "aktiv", aktiv="7")
    assert i.reviewed_at is None and "Bitte 0 (inaktiv) oder 1 (aktiv) eingeben" in page
    _, i = _solve(c, url, items["LED1"], "aktiv", aktiv="0")
    assert not i.active and i.reviewed_at and (i.final_ek, i.final_vk) == (D("10.00"), D("20.00"))
    _, i = _solve(c, url, items["LED2"], "vorjahr")
    assert i.reviewed_at and (i.final_ek, i.final_vk, i.decision) == (D("10.00"), D("20.00"), "ALT")
    _, i = _solve(c, url, items["LED3"], "anfrage")
    assert i.reviewed_at and i.final_vk == D("20.00")
    _, i = _solve(c, url, items["LED4"], "preis", ek="12,50")  # VK leer: Regel EK × 2
    assert (i.final_ek, i.final_vk, i.decision, i.factor) == (D("12.50"), D("25.00"), "MANUELL", D("2.00"))
    assert (i.difference_percent, i.vk_difference_percent) == (D("25"), D("25"))
    _, i = _solve(c, url, items["LED5"], "preis", ek="12,50", vk="30")
    assert (i.final_ek, i.final_vk) == (D("12.50"), D("30.00"))
    _, i = _solve(c, url, items["LED6"], "sonderpreis", ek="7", vk="9,90")
    assert (i.final_ek, i.final_vk) == (D("7.00"), D("9.90"))
    _solve(c, url, items["FEHLT1"], "anfrage")
    upd, _ = _items()
    assert (upd.summary["offen"], upd.summary["anfrage"]) == (0, 2)
    with session_scope() as db:
        assert db.scalars(select(MatchDecision)).all() == []

    ask = _book(c, url, "?art=anfrage")["Preisanfrage"]
    rows = _dicts(ask)
    assert list(rows) == ["LED3", "FEHLT1"]  # Original-Nummern, ohne unser Kürzel
    assert rows["LED3"]["Preis (EK)"] is None and "10,20 EUR / 11,00 EUR" in rows["LED3"]["Grund der Anfrage"]
    assert rows["FEHLT1"]["Grund der Anfrage"] == "nicht in Ihrer Liste enthalten"
    assert not any("VK" in str(h) for h in next(ask.iter_rows(values_only=True)))
    listed = c.get(f"{url}?status=anfrage").text
    assert "LED3" in listed and "LED4" not in listed

    c.post(f"{url}/abschliessen", data={"csrf_token": c.csrf})
    rows = _dicts(_book(c, url)["Neue Preisliste"])
    assert (rows["RALED1"]["Aktiv"], rows["RALED2"]["Aktiv"]) == (0, 1)
    assert (rows["RALED6"]["Kennzeichnung"], rows["RALED5"]["Kennzeichnung"]) == ("Sonderpreis", None)
    assert rows["RALED4"]["VK neu"] == 25
    adopted = _items()[0].adopted_list_id
    with session_scope() as db:
        arts = db.scalars(select(Article).where(Article.price_list_id == adopted)).all()
        assert {a.article_number for a in arts if not a.active} == {"LED1"} and len(arts) == 7
    assert _dicts(_book(c, f"/listen/{adopted}")["Preisliste"])["RALED1"]["Aktiv"] == 0
    # abgeschlossen: nichts mehr änderbar, Anfrageliste bleibt abrufbar
    page, i = _solve(c, url, items["LED2"], "preis", ek="99")
    assert "Abgleich ist abgeschlossen" in page and i.final_ek == D("10.00")
    assert c.get(f"{url}/export?art=anfrage").status_code == 200


def test_ungueltige_eingaben_und_zuruecknehmen(admin_client, tmp_path, app):
    c = admin_client
    url, items = _case(c, app, tmp_path)
    for kind, kw, text in [("preis", {}, "Bitte den EK eintragen"), ("preis", {"ek": "abc"}, "keine gültige Zahl"),
                           ("preis", {"ek": "0"}, "größer als 0"),
                           ("preis", {"ek": "10", "vk": "9"}, "liegt unter dem EK"),
                           ("sonderpreis", {"ek": "7"}, "EK und VK eintragen"), ("", {}, "Bitte eine Lösung wählen")]:
        page, i = _solve(c, url, items["LED1"], kind, **kw)
        assert text in page and i.reviewed_at is None and i.final_ek == D("10.00"), kind
    for nr, kind, kw in [("LED1", "sonderpreis", {"ek": "7", "vk": "9"}), ("LED2", "aktiv", {"aktiv": "0"}),
                         ("FEHLT1", "preis", {"ek": "5"})]:
        old = items[nr]
        _solve(c, url, old, kind, **kw)
        c.post(f"{url}/positionen/{old.id}", data={"csrf_token": c.csrf, "action": "zuruecknehmen"})
        i = _items()[1][nr]
        for f in ("status", "final_ek", "final_vk", "decision", "factor", "difference_percent", "active",
                  "candidates", "note", "resolution", "reviewed_at"):
            assert getattr(i, f) == getattr(old, f), (nr, f)
    # Treffer aus der Herstellerliste geht im selben Auswahlfeld weiterhin
    _, i = _solve(c, url, items["LED1"], str(items["LED1"].candidates[1]["new_id"]))
    assert (i.final_ek, i.match_method) == (D("11.00"), "ZEILE_GEWAEHLT")


def test_inaktiv_bleibt_im_naechsten_abgleich_und_laesst_sich_aktivieren(admin_client, tmp_path, app):
    c = admin_client
    url, items = _case(c, app, tmp_path)
    _solve(c, url, items["LED1"], "aktiv", aktiv="0")
    for i in items.values():
        if i.article_number != "LED1":
            _solve(c, url, i, "vorjahr")
    c.post(f"{url}/abschliessen", data={"csrf_token": c.csrf})
    _import(c, app, tmp_path, "h2", [["Artikelnummer", "Bezeichnung", "EK"], ["LED1", "x", "10,10"]], 1, "HERSTELLER")
    url = _start(c)
    led1 = _items()[1]["LED1"]
    assert not led1.active and led1.status == "OK"
    assert "wieder aktiv setzen" in c.get(f"{url}?status=alle").text
    c.post(f"{url}/positionen/{led1.id}", data={"csrf_token": c.csrf, "action": "aktivieren"})
    assert _items()[1]["LED1"].active
