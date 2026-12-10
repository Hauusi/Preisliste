"""Herstellerartikelnummer: Schalter beim Hersteller, Spalte wird beim Einspielen automatisch erkannt,
steht in der neuen Preisliste als eigene Spalte und vor der Bezeichnung („12345 Bezeichnung“)."""

import io
from pathlib import Path

import openpyxl
import pytest
from sqlalchemy import select

from backend.config import get_settings
from backend.database.engine import session_scope
from backend.excel import columns as col
from backend.excel.export import with_extra_number
from backend.excel.reader import SheetData
from backend.models.entities import Article, Manufacturer, PriceList, PriceUpdate
from tests.conftest import make_xlsx
from tests.test_e2e_szenarien import items_of, new_manufacturer, start
from tests.test_import_web import upload


@pytest.mark.parametrize("value", ["1234", "12345", 12345, 12345.0, "A1234", "AB12345", "1234B", "12345CD",
                                   "ab1234", " 12345 "])
def test_format_passt(value):
    assert col.is_extra_number(value)


@pytest.mark.parametrize("value", [None, "", "123", "123456", "ABC1234", "12345CDE", "12.5", 2200.5, "12-345",
                                   "LED1", True])
def test_format_passt_nicht(value):
    assert not col.is_extra_number(value)


def _detect(rows):
    sheet = SheetData(name="Preise", rows=rows, merged=[])
    synonyms = col.load_synonyms(get_settings().config_dir)
    det = col.detect_columns(sheet, synonyms)
    return sheet, det


def test_spalte_ohne_passende_ueberschrift_wird_gefunden():
    sheet, det = _detect([["Artikelnummer", "Bezeichnung", "Code", "Lumen", "EK"],
                          ["LED1", "Leuchte 1", "12345", 2200, "10,00"],
                          ["LED2", "Leuchte 2", "A1234", 2200, "11,00"],
                          ["LED3", "Leuchte 3", "4711B", 4500, "12,00"],
                          ["LED4", "Leuchte 4", 54321, 2200, "13,00"]])
    found, note = col.apply_extra_number(sheet, det)
    assert note is None and found.label == "Code"
    # „Lumen“ passt zwar ins Format, hat aber viele gleiche Werte -> nicht gewählt
    assert det.mapping()["extra_number"] == 2 and det.mapping()["article_number"] == 0


def test_gleichstand_artikelnummer_und_herstellerartikelnummer_wird_aufgeloest():
    sheet, det = _detect([["Artikelnummer", "Herstellerartikelnummer", "Bezeichnung", "EK"],
                          ["LED1", "12345", "Leuchte 1", "10,00"],
                          ["LED2", "12346", "Leuchte 2", "11,00"],
                          ["LED3", "12347", "Leuchte 3", "12,00"]])
    assert "article_number" not in det.mapping()  # ohne Schalter: beide Spalten gleich gut -> nicht geraten
    col.apply_extra_number(sheet, det)
    assert det.mapping()["article_number"] == 0 and det.mapping()["extra_number"] == 1
    assert not any("Artikelnummer-Spalte nicht" in n for n in det.notes)


def test_mehrere_moegliche_spalten_werden_nicht_geraten():
    sheet, det = _detect([["Artikelnummer", "Bezeichnung", "Code A", "Code B", "EK"],
                          ["LED1", "Leuchte 1", "12345", "54321", "10,00"],
                          ["LED2", "Leuchte 2", "12346", "54322", "11,00"],
                          ["LED3", "Leuchte 3", "12347", "54323", "12,00"]])
    found, note = col.apply_extra_number(sheet, det)
    assert found is None and "mehrere Spalten" in note and "extra_number" not in det.mapping()


def test_bezeichnung_mit_nummer_davor():
    assert with_extra_number("LED Arbeitsscheinwerfer", "12345") == "12345 LED Arbeitsscheinwerfer"
    assert with_extra_number("12345 LED Arbeitsscheinwerfer", "12345") == "12345 LED Arbeitsscheinwerfer"
    assert with_extra_number(None, "A1234") == "A1234"
    assert with_extra_number("Leuchte", None) == "Leuchte"


def test_schalter_beim_hersteller(admin_client):
    c = admin_client
    mid = new_manufacturer(c, "Zusatz", "ZU", "2", has_extra_number="1")
    assert 'name="has_extra_number" value="1" checked' in c.get(f"/hersteller/{mid}").text
    with session_scope() as db:
        assert db.get(Manufacturer, mid).has_extra_number is True
    c.post("/hersteller", data={"csrf_token": c.csrf, "id": str(mid), "name": "Zusatz", "code": "ZU", "factor": "2",
                                "list_basis": "EK", "review_threshold": "10", "ignore_leading_zeros": "1"})
    with session_scope() as db:
        assert db.get(Manufacturer, mid).has_extra_number is False
    # neue Hersteller: aus
    new_manufacturer(c, "Ohne", "OH", "2")
    with session_scope() as db:
        assert db.scalar(select(Manufacturer).where(Manufacturer.name == "Ohne")).has_extra_number is False


def _smart(c, path: Path) -> str:
    r = upload(c, path)
    assert r.status_code == 303, r.text
    return c.get(r.headers["location"]).text


def test_kompletter_ablauf_bis_zur_neuen_preisliste(admin_client, tmp_path, app):
    c = admin_client
    new_manufacturer(c, "Zusatz", "ZU", "2", has_extra_number="1")
    ours = make_xlsx(tmp_path / "Zusatz_unsere_Liste_2026.xlsx", [
        ["Artikelnummer", "Bezeichnung", "EK", "VK"],
        ["LED1", "Arbeitsscheinwerfer 1", "10,00", "20,00"],
        ["LED2", "Arbeitsscheinwerfer 2", "10,00", "20,00"],
        ["LED3", "Rundumleuchte", "10,00", "20,00"]])
    start(c, app, _smart(c, ours))
    theirs = make_xlsx(tmp_path / "Zusatz_Preisliste_2027.xlsx", [
        ["Artikelnummer", "Herstellerartikelnummer", "Bezeichnung", "EK"],
        ["LED1", "12345", "Work light 1", "11,00"],
        ["LED2", "A1234", "Work light 2", "11,00"],
        ["LED3", "4711B", "Beacon", "11,00"]])
    page = _smart(c, theirs)
    # Prüfseite: erkannt, in der Beispieltabelle sichtbar, kein Hinweis „nicht gefunden“
    assert "Herstellerartikelnr." in page and "A1234" in page and "keine passende" not in page
    target = start(c, app, page)
    with session_scope() as db:
        src = db.scalars(select(PriceList).where(PriceList.kind == "HERSTELLER")).one()
        assert {a.article_number: a.extra_number for a in db.scalars(select(Article).where(
            Article.price_list_id == src.id))} == {"LED1": "12345", "LED2": "A1234", "LED3": "4711B"}
        upd_id = db.scalars(select(PriceUpdate)).one().id
    assert items_of(upd_id)["LED2"].extra_number == "A1234"

    c.post(f"{target}/alle-bestaetigen", data={"csrf_token": c.csrf, "bestaetigt": "ja"})
    r = c.post(f"{target}/abschliessen", data={"csrf_token": c.csrf}, follow_redirects=False)
    assert r.status_code == 303, r.text
    wb = openpyxl.load_workbook(io.BytesIO(c.get(f"{target}/export").content))
    rows = list(wb["Neue Preisliste"].iter_rows(values_only=True))
    head = rows[0]
    assert head[:4] == ("Artikelnummer", "Original-Nr.", "Herstellerartikelnummer", "Bezeichnung")
    by_nr = {r[0]: r for r in rows[1:]}
    assert by_nr["ZULED1"][2:4] == ("12345", "12345 Arbeitsscheinwerfer 1")
    assert by_nr["ZULED2"][2:4] == ("A1234", "A1234 Arbeitsscheinwerfer 2")
    assert by_nr["ZULED3"][2:4] == ("4711B", "4711B Rundumleuchte")
    # übernommene aktuelle Liste behält die Nummer (Grundlage für den nächsten Abgleich)
    with session_scope() as db:
        adopted = db.get(PriceUpdate, upd_id).adopted_list_id
        assert {a.article_number: a.extra_number for a in db.scalars(select(Article).where(
            Article.price_list_id == adopted))}["LED3"] == "4711B"


def test_ohne_schalter_keine_spalte_und_hinweis_wenn_nichts_gefunden(admin_client, tmp_path, app):
    c = admin_client
    mid = new_manufacturer(c, "Zusatz", "ZU", "2")
    start(c, app, _smart(c, make_xlsx(tmp_path / "Zusatz_unsere_Liste_2026.xlsx", [
        ["Artikelnummer", "Bezeichnung", "EK", "VK"], ["LED1", "Leuchte", "10,00", "20,00"]])))
    rows = [["Artikelnummer", "Bezeichnung", "Code", "EK"], ["LED1", "Light", "12345", "11,00"],
            ["LED2", "Light", "12346", "11,00"], ["LED3", "Light", "12347", "11,00"]]
    target = start(c, app, _smart(c, make_xlsx(tmp_path / "Zusatz_Preisliste_2027.xlsx", rows)))
    c.post(f"{target}/alle-bestaetigen", data={"csrf_token": c.csrf, "bestaetigt": "ja"})
    head = next(openpyxl.load_workbook(io.BytesIO(c.get(f"{target}/export?entwurf=1").content))
                ["ENTWURF Neue Preisliste"].iter_rows(values_only=True))
    assert "Herstellerartikelnummer" not in head and head[2] == "Bezeichnung"

    # Schalter an, aber die Liste hat keine passende Spalte -> sichtbarer Hinweis auf der Prüfseite
    c.post("/hersteller", data={"csrf_token": c.csrf, "id": str(mid), "name": "Zusatz", "code": "ZU", "factor": "2",
                                "list_basis": "EK", "review_threshold": "10", "ignore_leading_zeros": "1",
                                "has_extra_number": "1"})
    page = _smart(c, make_xlsx(tmp_path / "Zusatz_Preisliste_2028.xlsx", [
        ["Artikelnummer", "Bezeichnung", "EK"], ["LED1", "Light", "12,00"]]))
    assert "keine passende" in page and "Herstellerartikelnr." not in page


def test_spalten_anpassen_waehlt_herstellerartikelnummer_vor(admin_client, tmp_path):
    c = admin_client
    new_manufacturer(c, "Zusatz", "ZU", "2", has_extra_number="1")
    r = upload(c, make_xlsx(tmp_path / "Zusatz_Preisliste_2027.xlsx", [
        ["Artikelnummer", "Bezeichnung", "Code", "EK"], ["LED1", "Light", "12345", "11,00"],
        ["LED2", "Light", "12346", "11,00"], ["LED3", "Light", "12347", "11,00"]]))
    page = c.get(r.headers["location"] + "/spalten").text
    assert '<option value="extra_number" selected>Herstellerartikelnummer</option>' in page
