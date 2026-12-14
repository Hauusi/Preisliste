"""Jahresabgleich: mehrere Positionen auswählen und gemeinsam bearbeiten, Artikel aus unserer Liste entfernen."""

import io
from decimal import Decimal

import openpyxl
from sqlalchemy import select

from backend.database.engine import session_scope
from backend.models.entities import Article, AuditLog, PriceList, PriceUpdate
from tests.test_annual_extras import _start
from tests.test_price_update import _import, _items, _ours, _setup

D = Decimal


def _case(c, app, tmp_path):
    mid, rule_id = _setup(c, factor="2", review_threshold="5")
    ours = _ours(c, app, tmp_path, mid, [
        ["LED1", "bleibt", "10,00", "20,00"],
        ["LED2", "teurer", "10,00", "20,00"],     # +20 % -> Preisänderung
        ["ALT1", "weg 1", "5,00", "10,00"],       # fehlt beim Hersteller
        ["ALT2", "weg 2", "6,00", "12,00"],       # fehlt beim Hersteller
        ["ALT3", "weg 3", "7,00", "14,00"],       # fehlt beim Hersteller
    ])
    new = _import(c, app, tmp_path, "h", [["Artikelnummer", "Bezeichnung", "EK"], ["LED1", "bleibt", "10,00"],
                                          ["LED2", "teurer", "12,00"]], mid, "HERSTELLER")
    return _start(c, ours, new, rule_id)


def test_auswahl_entfernen_rueckgaengig_und_bestaetigen(admin_client, tmp_path, app):
    c = admin_client
    url = _case(c, app, tmp_path)
    upd, items = _items()
    assert {k: i.status for k, i in items.items()}["ALT1"] == "NICHT_IN_HERSTELLERLISTE"
    page = c.get(url).text
    assert 'id="auswahl-form"' in page and 'form="auswahl-form"' in page and "Aus unserer Liste entfernen" in page

    r = c.post(url + "/auswahl", data={"csrf_token": c.csrf, "action": "entfernen"})
    assert "Keine Artikel ausgewählt" in r.text

    # zwei fehlende Artikel gemeinsam entfernen
    ids = [str(items["ALT1"].id), str(items["ALT2"].id)]
    r = c.post(url + "/auswahl", data={"csrf_token": c.csrf, "action": "entfernen", "item": ids, "status": "offen"},
               follow_redirects=False)
    assert r.status_code == 303 and "rueck=" in r.headers["location"]
    page = c.get(r.headers["location"]).text
    assert "2 Artikel aus unserer Liste entfernt" in page and "Rückgängig" in page
    upd, items = _items()
    assert items["ALT1"].removed_at and items["ALT1"].reviewed_at and items["ALT2"].removed_at
    assert upd.summary["entfernt"] == 2 and upd.summary["offen"] == 2  # ALT3 und LED2

    page = c.get(url + "?status=entfernt").text
    assert "Entfernt <b>2</b>" in page and "ALT1" in page and "ALT3" not in page and "Entfernt: admin" in page

    # Rückgängig (aus der Meldung): ALT2 kommt zurück
    c.post(url + "/auswahl", data={"csrf_token": c.csrf, "action": "zuruecknehmen", "item": [str(items["ALT2"].id)]})
    upd, items = _items()
    assert items["ALT2"].removed_at is None and items["ALT2"].reviewed_at is None and upd.summary["entfernt"] == 1

    # einzeln entfernen (Knopf in der Zeile) und wieder zurücknehmen
    pos = f"{url}/positionen/{items['ALT3'].id}"
    c.post(pos, data={"csrf_token": c.csrf, "action": "entfernen"})
    assert _items()[1]["ALT3"].removed_at
    r = c.post(pos, data={"csrf_token": c.csrf, "action": "bestaetigen"})
    assert "erst zurücknehmen" in r.text
    c.post(pos, data={"csrf_token": c.csrf, "action": "zuruecknehmen"})
    assert _items()[1]["ALT3"].removed_at is None

    # Rest gemeinsam bestätigen: alle im Filter „noch zu prüfen“
    r = c.post(url + "/auswahl", data={"csrf_token": c.csrf, "action": "bestaetigen", "alle_im_filter": "1",
                                       "status": "offen"})
    assert "3 Positionen bestätigt" in r.text
    upd, items = _items()
    assert upd.summary["offen"] == 0 and items["LED2"].final_ek == D("12.00") and items["ALT2"].decision == "ALT"

    with session_scope() as db:
        actions = set(db.scalars(select(AuditLog.action).where(AuditLog.action.like("abgleich_%"))))
    assert {"abgleich_auswahl_entfernen", "abgleich_auswahl_zuruecknehmen", "abgleich_position_entfernen",
            "abgleich_auswahl_bestaetigen"} <= actions

    # Entwurf und endgültige Liste: entfernte Artikel nur im Blatt „Entfernt“
    r = c.post(url + "/abschliessen", data={"csrf_token": c.csrf}, follow_redirects=False)
    assert r.status_code == 303
    wb = openpyxl.load_workbook(io.BytesIO(c.get(url + "/export").content))
    numbers = [row[1] for row in wb["Neue Preisliste"].iter_rows(min_row=2, values_only=True)]
    assert numbers == ["LED1", "LED2", "ALT2", "ALT3"]
    gone = list(wb["Entfernt"].iter_rows(values_only=True))
    assert gone[0][:6] == ("Artikelnummer", "Original-Nr.", "Herstellerartikelnummer", "Bezeichnung", "EK alt",
                           "VK alt")
    assert gone[1][1] == "ALT1" and gone[1][3] == "weg 1" and gone[1][4] == 5 and gone[1][6] == "fehlt beim Hersteller"
    assert gone[1][7] == "admin" and len(gone) == 2
    info = {row[0]: row[1] for row in wb["Zusammenfassung"].iter_rows(values_only=True)}
    assert info["Aus unserer Liste entfernt (Blatt „Entfernt“)"] == 1

    # neue aktuelle Liste ohne ALT1; die Entfernung ist vermerkt
    with session_scope() as db:
        upd = db.scalars(select(PriceUpdate)).all()[-1]
        pl = db.get(PriceList, upd.adopted_list_id)
        arts = [a.article_number for a in db.scalars(select(Article).where(Article.price_list_id == pl.id))]
        assert sorted(arts) == ["ALT2", "ALT3", "LED1", "LED2"]
        assert pl.summary["articles"] == 4 and pl.summary["entfernt"] == 1
        assert pl.summary["entfernte_artikel"][0]["nr"] == "ALT1"
    page = c.get(url).text
    assert "1 Artikel wurde aus unserer Liste entfernt" in page
    page = c.get(f"/listen/{upd.adopted_list_id}").text
    assert "1 Artikel wurde beim Jahresabgleich aus der Liste entfernt" in page and "status=entfernt" in page

    # nach dem Abschluss nichts mehr entfernen oder zurücknehmen
    r = c.post(url + "/auswahl", data={"csrf_token": c.csrf, "action": "zuruecknehmen", "alle_im_filter": "1"})
    assert "Abgleich ist abgeschlossen" in r.text
    assert _items()[1]["ALT1"].removed_at


def test_auswahl_kalkulation_und_unklare_werden_uebersprungen(admin_client, tmp_path, app):
    c = admin_client
    url = _case(c, app, tmp_path)
    _, items = _items()
    # „anders kalkulieren“ über die Auswahlleiste
    r = c.post(url + "/auswahl", data={"csrf_token": c.csrf, "action": "setzen", "factor": "3",
                                       "item": [str(items["LED2"].id)]})
    assert "1 Artikel: ab jetzt Regel" in r.text
    assert _items()[1]["LED2"].final_vk == D("36.00")
    c.post(url + "/auswahl", data={"csrf_token": c.csrf, "action": "standard", "item": [str(items["LED2"].id)]})
    assert _items()[1]["LED2"].final_vk == D("24.00")

    # entfernte Positionen werden beim Neuberechnen nicht wieder geöffnet
    c.post(url + "/auswahl", data={"csrf_token": c.csrf, "action": "entfernen", "item": [str(items["LED2"].id)]})
    c.post(url + "/auswahl", data={"csrf_token": c.csrf, "action": "setzen", "factor": "3",
                                   "item": [str(items["LED2"].id)]})
    led2 = _items()[1]["LED2"]
    assert led2.removed_at and led2.reviewed_at

    # unklare Zuordnung lässt sich nicht pauschal bestätigen
    with session_scope() as db:
        from backend.models.entities import PriceUpdateItem
        db.get(PriceUpdateItem, items["ALT1"].id).status = "NICHT_EINDEUTIG"
    r = c.post(url + "/auswahl", data={"csrf_token": c.csrf, "action": "bestaetigen",
                                       "item": [str(items["ALT1"].id), str(items["ALT2"].id)]})
    assert "1 Positionen bestätigt, 1 mit unklarer Zuordnung übersprungen" in r.text
    assert _items()[1]["ALT1"].reviewed_at is None
