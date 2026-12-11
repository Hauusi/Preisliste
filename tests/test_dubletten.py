"""Doppelte Artikelnummern im Jahresabgleich: gleicher EK = einmal, unterschiedlicher EK = Prüfung von Hand.

Gilt für unsere Liste und für die Herstellerliste; die neue Preisliste enthält jede Nummer nur einmal.
"""

import io
import re
from decimal import Decimal

import openpyxl
from sqlalchemy import select

from backend.database.engine import session_scope
from backend.models.entities import Article, MatchDecision, PriceUpdate
from tests.test_price_update import _import, _items, _ours, _setup

D = Decimal


def _start(c):
    r = c.post("/hersteller/1/abgleich", data={"csrf_token": c.csrf}, follow_redirects=False)
    assert r.status_code == 303, r.text
    return r.headers["location"]


def _new_list_rows(c, url):
    wb = openpyxl.load_workbook(io.BytesIO(c.get(f"{url}/export").content))
    return [r for r in wb["Neue Preisliste"].iter_rows(min_row=2, values_only=True)]


def test_unsere_liste_gleicher_preis_zaehlt_einmal(admin_client, tmp_path, app):
    c = admin_client
    _setup(c)
    _ours(c, app, tmp_path, 1, [["LED1", "Leuchte", "10,00", "20,00"], ["LED2", "Modul", "5,00", "10,00"],
                                ["LED1", "Leuchte (Katalog S. 12)", "10,00", "20,00"]])
    _import(c, app, tmp_path, "h", [["Artikelnummer", "Bezeichnung", "EK"], ["LED1", "a", "10,20"],
                                    ["LED2", "b", "5,10"]], 1, "HERSTELLER")
    url = _start(c)
    upd, items = _items()
    assert upd.summary["artikel"] == 2
    led1 = items["LED1"]
    assert (led1.status, led1.needs_review, led1.final_ek, led1.final_vk) == ("OK", False, D("10.20"), D("20.40"))
    assert "Steht 2× in unserer Liste (Zeilen 2, 4) mit gleichem Preis – zählt einmal" in led1.note

    c.post(f"{url}/abschliessen", data={"csrf_token": c.csrf})
    rows = _new_list_rows(c, url)
    assert [r[0] for r in rows] == ["RALED1", "RALED2"]
    with session_scope() as db:
        adopted = db.get(PriceUpdate, upd.id).adopted_list_id
        assert sorted(a.article_number for a in db.scalars(select(Article).where(
            Article.price_list_id == adopted))) == ["LED1", "LED2"]


def test_unsere_liste_unterschiedlicher_ek_wird_geprueft(admin_client, tmp_path, app):
    c = admin_client
    _setup(c)
    _ours(c, app, tmp_path, 1, [["LED1", "Leuchte", "10,00", "20,00"], ["LED1", "Leuchte alt", "12,00", "24,00"]])
    _import(c, app, tmp_path, "h", [["Artikelnummer", "Bezeichnung", "EK"], ["LED1", "a", "10,20"]], 1, "HERSTELLER")
    url = _start(c)
    upd, items = _items()
    assert upd.summary["artikel"] == 1 and upd.summary["offen"] == 1
    led1 = items["LED1"]
    assert led1.status == "PRUEFEN" and led1.reasons == ["DOPPELT"] and led1.needs_review
    assert "unterschiedlichem EK (Zeile 2: EK 10,00 VK 20,00; Zeile 3: EK 12,00 VK 24,00)" in led1.note
    assert "Zeile 2 gilt, die anderen entfallen" in led1.note
    assert (led1.old_amount, led1.final_ek, led1.final_vk) == (D("10.00"), D("10.20"), D("20.40"))
    page = c.get(url).text
    assert "Artikelnummer doppelt mit unterschiedlichem Preis" in page

    # erst nach Bestätigung abschließbar
    r = c.post(f"{url}/abschliessen", data={"csrf_token": c.csrf})
    assert "ungeprüft" in r.text
    c.post(f"{url}/positionen/{led1.id}", data={"csrf_token": c.csrf, "action": "bestaetigen"})
    c.post(f"{url}/abschliessen", data={"csrf_token": c.csrf})
    assert [r[0] for r in _new_list_rows(c, url)] == ["RALED1"]


def test_unsere_liste_gleicher_ek_anderer_vk_wird_geprueft(admin_client, tmp_path, app):
    c = admin_client
    _setup(c)
    _ours(c, app, tmp_path, 1, [["LED1", "Leuchte", "10,00", "20,00"], ["LED1", "Leuchte", "10,00", "25,00"]])
    _import(c, app, tmp_path, "h", [["Artikelnummer", "Bezeichnung", "EK"], ["LED1", "a", "10,20"]], 1, "HERSTELLER")
    _start(c)
    _, items = _items()
    assert items["LED1"].reasons == ["DOPPELT"] and "unterschiedlichem VK/Kalk" in items["LED1"].note


def test_herstellerliste_unterschiedlicher_ek_zeile_von_hand_waehlen(admin_client, tmp_path, app):
    c = admin_client
    _setup(c)
    _ours(c, app, tmp_path, 1, [["LED1", "Leuchte", "10,00", "20,00"], ["LED2", "Modul", "5,00", "10,00"]])
    _import(c, app, tmp_path, "h", [["Artikelnummer", "Bezeichnung", "EK"], ["LED1", "Leuchte 12V", "10,20"],
                                    ["LED2", "b", "5,00"], ["LED1", "Leuchte 24V", "11,00"]], 1, "HERSTELLER")
    url = _start(c)
    upd, items = _items()
    led1 = items["LED1"]
    assert led1.status == "NICHT_EINDEUTIG" and led1.reasons == ["DOPPELT"] and led1.decision == "ALT"
    assert "Steht 2× in der Herstellerliste mit unterschiedlichem Preis (Zeilen 2, 4)" in led1.note
    assert [(c_["row"], c_["price"]) for c_ in led1.candidates] == [(2, "10.20"), (4, "11.00")]
    page = c.get(url).text
    assert "Zeile 4: 11,00 EUR – Leuchte 24V" in page and "– Zeile wählen –" in page

    # Sammelbestätigung lässt die Dublette offen
    c.post(f"{url}/alle-bestaetigen", data={"csrf_token": c.csrf, "bestaetigt": "ja"})
    assert _items()[0].summary["offen"] == 1
    second = led1.candidates[1]["new_id"]
    r = c.post(f"{url}/positionen/{led1.id}", data={"csrf_token": c.csrf, "action": "zuordnen",
                                                    "new_id": str(second)})
    assert r.status_code in (200, 303), r.text
    _, items = _items()
    led1 = items["LED1"]
    assert (led1.final_ek, led1.final_vk, led1.match_method) == (D("11.00"), D("22.00"), "ZEILE_GEWAEHLT")
    with session_scope() as db:
        assert db.scalars(select(MatchDecision)).all() == []  # gleiche Nummer: nichts für künftige Abgleiche merken
    if led1.needs_review:
        c.post(f"{url}/positionen/{led1.id}", data={"csrf_token": c.csrf, "action": "bestaetigen"})
    c.post(f"{url}/abschliessen", data={"csrf_token": c.csrf})
    rows = {r[0]: r for r in _new_list_rows(c, url)}
    assert list(rows) == ["RALED1", "RALED2"]


def test_herstellerliste_gleicher_preis_auch_mit_fuehrenden_nullen(admin_client, tmp_path, app):
    c = admin_client
    _setup(c, ignore_leading_zeros="1")
    _ours(c, app, tmp_path, 1, [["123", "Leuchte", "10,00", "20,00"]])
    _import(c, app, tmp_path, "h", [["Artikelnummer", "Bezeichnung", "EK"], ["00123", "a", "10,20"],
                                    ["0123", "a", "10,20"]], 1, "HERSTELLER")
    _start(c)
    _, items = _items()
    assert items["123"].status == "OK" and items["123"].final_ek == D("10.20")


def test_neue_artikel_doppelt_in_herstellerliste(admin_client, tmp_path, app):
    c = admin_client
    _setup(c, factor="2")
    _ours(c, app, tmp_path, 1, [["LED1", "a", "10,00", "20,00"]])
    _import(c, app, tmp_path, "h", [["Artikelnummer", "Bezeichnung", "EK"], ["LED1", "a", "10,00"],
                                    ["NEU1", "gleich", "20,00"], ["NEU1", "gleich", "20,00"],
                                    ["NEU2", "anders", "20,00"], ["NEU2", "anders", "25,00"]], 1, "HERSTELLER")
    page = c.post("/neue-artikel", data={"csrf_token": c.csrf, "text": "RANEU1\nRANEU2"}).text
    assert "1 von 2 Zeilen aufnehmbar" in page
    assert "mit gleichem Preis – zählt einmal" in page
    assert re.search(r"mehrfach mit unterschiedlichem Preis – EK in der Zeile mit angeben", page)
