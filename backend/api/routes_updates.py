"""Jahresabgleich: unsere EK/VK-Liste (Vorjahr) mit der neuen Herstellerliste -> neue EK/VK-Liste."""

from __future__ import annotations

import re
from decimal import Decimal
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import RedirectResponse, Response
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from backend.api.deps import check_csrf, client_ip, current_user
from backend.api.render import render
from backend.api.routes_lists import page_info
from backend.comparison.update import (
    REASON_LABELS, RESOLUTION_LABELS, RESOLVABLE, SCOPES, STATUS_LABELS, STATUSES, accept, accept_selected, adopt_as_current, bulk_accept,
    choose_candidate, decide_ai_hint, manufacturer_settings, refresh_summary, remove_items, resolve, rule_for_factor, run_update,
    set_article_rule, snapshot_exceptions, undo_review,
)
from backend.config import Settings, get_settings
from backend.database.engine import get_db
from backend.excel.export import export_customer_changes, export_inquiry, export_price_update
from backend.excel.numbers import parse_amount
from backend.api.routes_compare import list_manufacturer
from backend.services.access import get_visible, visible, visible_or_none
from backend.services.updates import start_update
from backend.models.entities import Article, ArticlePrice, Manufacturer, PriceList, PriceUpdate, PriceUpdateItem, Rule, User
from backend.services.audit import audit
from backend.services.manufacturers import code_map, search_conditions
from backend.services.rules import current_version

router = APIRouter()
BASIS_TYPES = ("EK", "UVP")


def _imported(db: Session, user: User):
    return db.scalars(visible(select(PriceList).where(PriceList.status == "IMPORTIERT")
                              .order_by(PriceList.id.desc()), PriceList, user)).all()


@router.get("/aktualisierungen")
def updates(request: Request, db: Session = Depends(get_db), user: User = Depends(current_user)):
    return _list_page(request, db, user, None)


@router.post("/aktualisierungen", dependencies=[Depends(check_csrf)])
async def create_update(request: Request, db: Session = Depends(get_db), user: User = Depends(current_user)):
    form = await request.form()

    def as_int(key):
        v = str(form.get(key) or "")
        return int(v) if v.isdigit() else None

    base = visible_or_none(db, PriceList, as_int("base_id"), user)
    source = visible_or_none(db, PriceList, as_int("source_id"), user)
    rule = visible_or_none(db, Rule, as_int("rule_id"), user)
    qty = parse_amount(str(form.get("quantity") or "1"), ",")
    upd, errors = start_update(db, base, source, rule, str(form.get("scope") or "VOLL"),
                               str(form.get("price_type") or "") or None, qty.value if qty.ok else None)
    if errors:
        return _list_page(request, db, user, "; ".join(errors), 400)
    summary, price_type, scope = upd.summary, upd.price_type, upd.scope
    audit(db, user, "jahresabgleich", "price_update", upd.id,
          {"basis": base.id, "hersteller": source.id, "typ": price_type, "rabatt": str(upd.dealer_discount),
           "schwelle": str(upd.review_threshold), "umfang": scope, "waehrung": upd.list_currency,
           "kurs": str(upd.exchange_rate), "ausnahmen": upd.exceptions, "zusammenfassung": summary}, client_ip(request))
    return RedirectResponse(f"/aktualisierungen/{upd.id}", status_code=303)


@router.post("/hersteller/{mid}/abgleich", dependencies=[Depends(check_csrf)])
async def start_for_manufacturer(mid: int, request: Request, db: Session = Depends(get_db),
                                 user: User = Depends(current_user)):
    """Abgleich mit einem Klick: unsere aktuelle Liste gegen die neueste Herstellerliste des Herstellers."""
    from backend.models.entities import Manufacturer
    from backend.services.updates import current_list, latest_manufacturer_list

    m = get_visible(db, Manufacturer, mid, user)
    form = await request.form()
    base, source = current_list(db, m), latest_manufacturer_list(db, m)
    rule = db.get(Rule, m.default_rule_id) if m.default_rule_id else None
    scope = str(form.get("scope") or "VOLL")
    upd, errors = start_update(db, base, source, rule if rule and not rule.deleted else None,
                               scope if scope in ("VOLL", "TEIL") else "VOLL")
    if errors:
        if base is None:
            errors.insert(0, f"Für {m.name} gibt es keine eigene EK/VK-Liste")
        if source is None:
            errors.insert(0, f"Für {m.name} wurde noch keine Herstellerliste eingespielt")
        return _list_page(request, db, user, "Abgleich konnte nicht starten: " + "; ".join(dict.fromkeys(errors)), 400)
    audit(db, user, "jahresabgleich", "price_update", upd.id,
          {"basis": base.id, "hersteller": source.id, "umfang": upd.scope, "zusammenfassung": upd.summary},
          client_ip(request))
    return RedirectResponse(f"/aktualisierungen/{upd.id}", status_code=303)


def _list_page(request, db, user, error, status_code=200):
    items = db.scalars(visible(select(PriceUpdate).order_by(PriceUpdate.id.desc()), PriceUpdate, user)).all()
    rules = db.scalars(visible(select(Rule).where(Rule.deleted.is_(False)).order_by(Rule.name), Rule, user)).all()
    return render(request, "updates.html", {"updates": items, "lists": _imported(db, user), "rules": rules,
                                            "labels": STATUS_LABELS, "error": error}, status_code=status_code)


def _get(db: Session, upd_id: int, user: User) -> PriceUpdate:
    return get_visible(db, PriceUpdate, upd_id, user)


FILTERS = ("offen", "alle", "entfernt", "anfrage") + STATUSES
UNDO_MAX = 500  # so viele entfernte Positionen lassen sich direkt aus der Meldung wiederherstellen


def _filtered(db: Session, upd_id: int, status: str | None, grund: str | None, q: str | None):
    """Positionen eines Abgleichs nach Reiter, Prüfgrund und Suche (Prüfseite und „alle im Filter“)."""
    stmt = select(PriceUpdateItem).where(PriceUpdateItem.update_id == upd_id)
    if status == "offen":
        stmt = stmt.where(PriceUpdateItem.needs_review.is_(True), PriceUpdateItem.reviewed_at.is_(None))
    elif status == "entfernt":
        stmt = stmt.where(PriceUpdateItem.removed_at.is_not(None))
    elif status == "anfrage":
        stmt = stmt.where(PriceUpdateItem.resolution == "ANFRAGE", PriceUpdateItem.removed_at.is_(None))
    elif status in STATUSES:
        stmt = stmt.where(PriceUpdateItem.status == status)
    if grund in REASON_LABELS:
        stmt = stmt.where(func.json_extract(PriceUpdateItem.reasons, "$").like(f'%"{grund}"%'))
    if q:
        stmt = stmt.where(or_(PriceUpdateItem.article_number.ilike(f"%{q}%"),
                              PriceUpdateItem.description.ilike(f"%{q}%"),
                              PriceUpdateItem.extra_number.ilike(f"%{q}%"),
                              *search_conditions(db, q, PriceUpdateItem.article_number,
                                                 PriceUpdateItem.manufacturer_id)))
    return stmt


@router.get("/aktualisierungen/{upd_id}")
def update_detail(request: Request, upd_id: int, status: str | None = None, grund: str | None = None,
                  fertig: int = 0,
                  q: str | None = None, page: int = 1, meldung: str | None = None, rueck: str = "",
                  db: Session = Depends(get_db), settings: Settings = Depends(get_settings),
                  user: User = Depends(current_user)):
    upd = _get(db, upd_id, user)
    if status is None and not q and not grund and (upd.summary or {}).get("offen"):
        status = "offen"  # zuerst nur das, was geprüft werden muss
    q = (q or "").strip()[:100]
    stmt = _filtered(db, upd_id, status, grund, q)
    total = db.scalar(select(func.count()).select_from(stmt.subquery()))
    info = page_info(total, page, settings.page_size)
    rows = db.scalars(stmt.order_by(PriceUpdateItem.id).offset(info["offset"]).limit(settings.page_size)).all()
    reviewers = {u.id: u.username for u in db.scalars(select(User))}
    from backend.api.routes_manufacturers import kb_context

    return render(request, "update.html", {
        **kb_context(request, db, upd.base_list.manufacturer if upd.base_list else None),
        "upd": upd, "rows": rows, "info": info, "status": status if status in FILTERS else "",
        "grund": grund if grund in REASON_LABELS else "", "q": q or "", "meldung": meldung,
        "statuses": STATUSES, "labels": STATUS_LABELS, "reasons": REASON_LABELS,
        "resolutions": RESOLUTION_LABELS, "resolvable": RESOLVABLE, "codes": code_map(db),
        "step": 4, "reviewers": reviewers, "fertig": bool(fertig and upd.adopted_list_id),
        "undo_ids": [v for v in rueck.split(",") if v.isdigit()][:UNDO_MAX],
        "bulk_open": db.scalar(select(func.count(PriceUpdateItem.id)).where(  # was „Alle bestätigen“ erfasst
            PriceUpdateItem.update_id == upd_id, PriceUpdateItem.needs_review.is_(True),
            PriceUpdateItem.reviewed_at.is_(None), PriceUpdateItem.status.not_in(("NICHT_EINDEUTIG", "FEHLER")))),
        "ai_targets": db.scalar(select(func.count(PriceUpdateItem.id)).where(
            PriceUpdateItem.update_id == upd_id, PriceUpdateItem.reviewed_at.is_(None),
            PriceUpdateItem.status.in_(("NICHT_IN_HERSTELLERLISTE", "NICHT_EINDEUTIG")))),
        "all_rules": db.scalars(select(Rule).where(Rule.deleted.is_(False), Rule.owner_id == upd.created_by)
                                .order_by(Rule.name)).all(),
        "rule": db.get(Rule, upd.rule_version.rule_id) if upd.rule_version else None,
    })


def _back(upd_id: int, form, msg: str | None = None, undo: list[int] | None = None) -> RedirectResponse:
    params = {k: str(form.get(k)) for k in ("status", "grund", "q", "page") if form.get(k)}
    if msg:
        params["meldung"] = msg
    if undo and len(undo) <= UNDO_MAX:
        params["rueck"] = ",".join(map(str, undo))
    return RedirectResponse(f"/aktualisierungen/{upd_id}?{urlencode(params)}", status_code=303)


def _amount(form, field: str, label: str) -> Decimal | None:
    raw = str(form.get(field) or "").strip()
    if not raw:
        return None
    parsed = parse_amount(raw, ",")
    if not parsed.ok:
        raise ValueError(f"{label} „{raw[:30]}“ ist keine gültige Zahl")
    return parsed.value


def _solve(db: Session, upd: PriceUpdate, item: PriceUpdateItem, form, user: User) -> str | None:
    """Ausgewählte Lösung anwenden: Treffer der Herstellerliste oder eine der fünf anderen Lösungen."""
    choice = str(form.get("loesung") or "")
    if choice == "kein" or choice.isdigit():
        choose_candidate(db, upd, item, None if choice == "kein" else int(choice), user.id)
        return None
    if choice != "aktiv":
        prices = choice in ("preis", "sonderpreis")
        resolve(db, upd, item, choice.upper(), user.id, _amount(form, "ek", "EK") if prices else None,
                _amount(form, "vk", "VK") if prices else None)
        return None
    value = str(form.get("aktiv") or "").strip()
    if value == "0":
        resolve(db, upd, item, "INAKTIV", user.id)
        return f"{item.article_number} ist inaktiv (0), der alte Preis bleibt"
    if value != "1":
        raise ValueError("Bitte 0 (inaktiv) oder 1 (aktiv) eingeben")
    item.active = True
    return f"{item.article_number} ist aktiv (1) – bitte noch eine Lösung für den Preis wählen"


@router.post("/aktualisierungen/{upd_id}/positionen/{item_id}", dependencies=[Depends(check_csrf)])
async def review_item(request: Request, upd_id: int, item_id: int, db: Session = Depends(get_db),
                      user: User = Depends(current_user)):
    upd = _get(db, upd_id, user)
    item = db.get(PriceUpdateItem, item_id)
    if item is None or item.update_id != upd.id:
        raise HTTPException(404, "Position nicht gefunden")
    form = await request.form()
    action = str(form.get("action") or "")
    before = {"status": item.status, "ek": str(item.final_ek), "vk": str(item.final_vk),
              "entscheidung": item.decision}
    msg = None
    try:
        if upd.adopted_list_id and action in ("entfernen", "zuruecknehmen", "loesung", "aktivieren"):
            raise ValueError("Abgleich ist abgeschlossen – Änderungen nur in einem neuen Abgleich")
        if item.removed_at and action != "zuruecknehmen":
            raise ValueError("Position ist entfernt – erst zurücknehmen")
        if action == "entfernen":
            remove_items([item], user.id)
        elif action == "bestaetigen":
            if item.status == "NICHT_EINDEUTIG":
                raise ValueError("Zuordnung zuerst auswählen (Kandidat oder „kein Treffer“)")
            raw = str(form.get("manual_vk") or "").strip()
            manual = None
            if raw:
                if item.status == "FEHLER":
                    raise ValueError("Bei Fehlern bleibt der alte Preis, ein VK von Hand ist hier nicht möglich")
                parsed = parse_amount(raw, ",")
                if not parsed.ok:
                    raise ValueError(f"VK „{raw[:30]}“ ist keine gültige Zahl")
                manual = parsed.value
            accept(db, item, user.id, manual)
        elif action == "zuordnen":
            raw = str(form.get("new_id") or "")
            if raw != "kein" and not raw.isdigit():
                raise ValueError("Kandidat wählen")
            choose_candidate(db, upd, item, None if raw == "kein" else int(raw), user.id)
        elif action == "loesung":
            msg = _solve(db, upd, item, form, user)
        elif action == "aktivieren":
            if item.resolution == "INAKTIV":
                raise ValueError("Bitte „zurücknehmen“ verwenden")
            item.active = True
        elif action in ("ki_uebernehmen", "ki_ablehnen"):
            decide_ai_hint(db, upd, item, action == "ki_uebernehmen", user.id)
        elif action == "zuruecknehmen":
            undo_review(item)
        else:
            raise ValueError("Unbekannte Aktion")
    except ValueError as e:
        db.rollback()
        return _back(upd_id, form, str(e))
    db.flush()
    refresh_summary(db, upd)
    audit(db, user, "abgleich_position_" + action, "price_update_item", item.id,
          {"abgleich": upd.id, "artikel": item.article_number, "vorher": before,
           "nachher": {"status": item.status, "ek": str(item.final_ek), "vk": str(item.final_vk),
                       "entscheidung": item.decision, "loesung": item.resolution, "aktiv": item.active}},
          client_ip(request))
    if action == "entfernen":
        return _back(upd_id, form, f"{item.article_number} aus unserer Liste entfernt", [item.id])
    return _back(upd_id, form, msg)


@router.post("/aktualisierungen/{upd_id}/alle-bestaetigen", dependencies=[Depends(check_csrf)])
async def review_bulk(request: Request, upd_id: int, db: Session = Depends(get_db),
                      user: User = Depends(current_user)):
    upd = _get(db, upd_id, user)
    form = await request.form()
    if form.get("bestaetigt") != "ja":
        return _back(upd_id, form, "Bitte das Häkchen zur Bestätigung setzen")
    status = str(form.get("status") or "")
    grund = str(form.get("grund") or "")
    n = bulk_accept(db, upd, user.id, status if status in STATUSES else None,
                    grund if grund in REASON_LABELS else None)
    db.flush()
    refresh_summary(db, upd)
    audit(db, user, "abgleich_sammelbestaetigung", "price_update", upd.id,
          {"status": status, "grund": grund, "anzahl": n}, client_ip(request))
    return _back(upd_id, form, f"{n} Positionen bestätigt")


@router.get("/aktualisierungen/{upd_id}/export")
def export(request: Request, upd_id: int, entwurf: int = 0, art: str = "", db: Session = Depends(get_db),
           user: User = Depends(current_user)):
    upd = _get(db, upd_id, user)
    refresh_summary(db, upd)
    open_ = (upd.summary or {}).get("offen", 0)
    if art == "anfrage":  # jederzeit abrufbar, auch solange noch Positionen offen sind
        if not (upd.summary or {}).get("anfrage"):
            raise HTTPException(409, "Kein Artikel ist mit „beim Hersteller anfragen“ gekennzeichnet")
        data = export_inquiry(db, upd)
        audit(db, user, "export_anfrage", "price_update", upd_id, ip=client_ip(request))
        who = upd.base_list.manufacturer.name if upd.base_list.manufacturer else upd.base_list.name
        name = re.sub(r"[^A-Za-z0-9._-]+", "_", f"Preisanfrage_{who}_{upd_id}")[:80]
        return Response(data, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                        headers={"Content-Disposition": f'attachment; filename="{name}.xlsx"'})
    if art == "kunden":
        # Preisänderungsliste für Kunden: nur geprüfte, endgültige Werte
        if open_:
            raise HTTPException(409, f"Erst alle Positionen prüfen ({open_} offen)")
        data = export_customer_changes(db, upd)
        audit(db, user, "export_kunden", "price_update", upd_id, ip=client_ip(request))
        who = upd.base_list.manufacturer.name if upd.base_list.manufacturer else upd.base_list.name
        name = re.sub(r"[^A-Za-z0-9._-]+", "_", f"Preisaenderungen_{who}_{upd.valid_from or upd_id}")[:80]
        return Response(data, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                        headers={"Content-Disposition": f'attachment; filename="{name}.xlsx"'})
    if not entwurf and open_:
        raise HTTPException(409, f"Endgültiger Export gesperrt: {open_} Positionen sind noch nicht geprüft. "
                                 "Bitte prüfen oder den Entwurf exportieren.")
    data = export_price_update(db, upd, draft=bool(entwurf))
    audit(db, user, "export_entwurf" if entwurf else "export", "price_update", upd_id,
          {"offen": open_}, client_ip(request))
    prefix = "ENTWURF_" if entwurf else ""
    name = re.sub(r"[^A-Za-z0-9._-]+", "_", f"{prefix}Neue_Preisliste_{upd.base_list.name}_{upd_id}")[:80]
    return Response(data, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": f'attachment; filename="{name}.xlsx"'})


@router.post("/aktualisierungen/{upd_id}/uebernehmen", dependencies=[Depends(check_csrf)])
async def adopt(request: Request, upd_id: int, db: Session = Depends(get_db), user: User = Depends(current_user)):
    upd = _get(db, upd_id, user)
    form = await request.form()
    if form.get("bestaetigt") != "ja":
        return _back(upd_id, form, "Bitte das Häkchen zur Bestätigung setzen")
    try:
        pl = adopt_as_current(db, upd, user.id)
    except ValueError as e:
        return _back(upd_id, form, str(e))
    audit(db, user, "abgleich_uebernommen", "price_update", upd.id, {"neue_liste": pl.id}, client_ip(request))
    return _back(upd_id, form, f"Als aktuelle Liste „{pl.name}“ gespeichert. Sie ist beim nächsten Abgleich vorausgewählt.")


@router.post("/aktualisierungen/{upd_id}/ausnahmen", dependencies=[Depends(check_csrf)])
async def article_exceptions(request: Request, upd_id: int, db: Session = Depends(get_db),
                             user: User = Depends(current_user)):
    """Ausgewählte Artikel anders kalkulieren (Faktor oder Regel) bzw. zurück auf die Standardregel."""
    upd = _get(db, upd_id, user)
    form = await request.form()
    items = _selected(db, upd, form)
    if not items:
        return _back(upd_id, form, NOTHING_SELECTED)
    return _set_rule(request, db, user, upd, items, form, str(form.get("action") or ""))


NOTHING_SELECTED = "Keine Artikel ausgewählt (Häkchen in der ersten Spalte)"


def _selected(db: Session, upd: PriceUpdate, form) -> list[PriceUpdateItem]:
    """Angehakte Positionen – oder alle im aktuellen Filter („alle … im Filter auswählen“)."""
    if form.get("alle_im_filter") == "1":
        q = str(form.get("q") or "").strip()[:100]
        stmt = _filtered(db, upd.id, str(form.get("status") or "") or None, str(form.get("grund") or ""), q)
    else:
        ids = [int(v) for v in form.getlist("item") if str(v).isdigit()]
        if not ids:
            return []
        stmt = select(PriceUpdateItem).where(PriceUpdateItem.update_id == upd.id, PriceUpdateItem.id.in_(ids))
    return list(db.scalars(stmt.order_by(PriceUpdateItem.id)))


def _set_rule(request, db, user, upd, items, form, action):
    rule = None
    try:
        if action == "setzen":
            raw_factor = str(form.get("factor") or "").strip()
            rule_raw = str(form.get("rule_id") or "")
            if raw_factor and rule_raw:
                raise ValueError("Entweder Faktor oder Regel angeben, nicht beides")
            if raw_factor:
                f = parse_amount(raw_factor, ",")
                if not f.ok or not Decimal(0) < f.value <= Decimal(100):
                    raise ValueError(f"Faktor „{raw_factor[:20]}“ ungültig")
                mids = {i.manufacturer_id for i in items}
                if len(mids) != 1 or None in mids:
                    raise ValueError("Faktor geht nur für Artikel eines Herstellers")
                rule = rule_for_factor(db, db.get(Manufacturer, mids.pop()), f.value, user)
            elif rule_raw.isdigit():
                rule = db.get(Rule, int(rule_raw))
                if rule is None or rule.deleted or rule.owner_id != upd.created_by:
                    raise ValueError("Regel nicht gefunden")
            else:
                raise ValueError("Faktor (z. B. 2,8) oder Regel angeben")
        elif action != "entfernen":
            raise ValueError("Unbekannte Aktion")
    except ValueError as e:
        db.rollback()
        return _back(upd.id, form, str(e))
    changed = set_article_rule(db, upd, items, rule)
    db.flush()
    refresh_summary(db, upd)
    audit(db, user, "artikel_ausnahme_" + action, "price_update", upd.id,
          {"artikel": changed, "regel": rule.id if rule else None}, client_ip(request))
    what = f"Regel „{rule.name}“" if rule else "Standardregel"
    return _back(upd.id, form, f"{len(changed)} Artikel: ab jetzt {what} (gilt auch in künftigen Abgleichen). "
                               "Neu berechnete Positionen bitte prüfen.")


@router.post("/aktualisierungen/{upd_id}/auswahl", dependencies=[Depends(check_csrf)])
async def selection(request: Request, upd_id: int, db: Session = Depends(get_db),
                    user: User = Depends(current_user)):
    """Ausgewählte Positionen gemeinsam bearbeiten: bestätigen, aus unserer Liste entfernen, zurücknehmen,
    anders kalkulieren."""
    upd = _get(db, upd_id, user)
    form = await request.form()
    action = str(form.get("action") or "")
    items = _selected(db, upd, form)
    if not items:
        return _back(upd_id, form, NOTHING_SELECTED)
    if action in ("setzen", "standard"):
        return _set_rule(request, db, user, upd, items, form, "entfernen" if action == "standard" else action)
    if action not in ("bestaetigen", "entfernen", "zuruecknehmen"):
        return _back(upd_id, form, "Unbekannte Aktion")
    if upd.adopted_list_id:
        return _back(upd_id, form, "Abgleich ist abgeschlossen – Änderungen nur in einem neuen Abgleich")
    undo = None
    if action == "bestaetigen":
        changed, skipped = accept_selected(db, items, user.id)
        msg = f"{len(changed)} Positionen bestätigt"
        if skipped:
            msg += f", {skipped} mit unklarer Zuordnung übersprungen (dort erst den Treffer wählen)"
    elif action == "entfernen":
        changed = remove_items(items, user.id)
        undo = [i.id for i in changed]
        msg = f"{len(changed)} Artikel aus unserer Liste entfernt – sie kommen nicht in die neue Preisliste"
    else:
        changed = [i for i in items if i.reviewed_at or i.removed_at]
        for item in changed:
            undo_review(item)
        msg = f"{len(changed)} Positionen zurückgenommen"
    db.flush()
    refresh_summary(db, upd)
    audit(db, user, "abgleich_auswahl_" + action, "price_update", upd.id,
          {"anzahl": len(changed), "artikel": [i.article_number for i in changed][:1000]}, client_ip(request))
    return _back(upd_id, form, msg, undo)


@router.post("/aktualisierungen/{upd_id}/ki", dependencies=[Depends(check_csrf)])
def ai_check(request: Request, upd_id: int, db: Session = Depends(get_db), user: User = Depends(current_user)):
    """Fehlende/unklare Artikel von der KI einschätzen lassen (Hintergrundjob, nur Vorschläge)."""
    from backend.jobs.runner import enqueue
    from backend.models.entities import Job

    upd = _get(db, upd_id, user)
    running = db.scalars(select(Job).where(Job.type == "AI_UPDATE_MATCH", Job.status.in_(("WARTEND", "LAEUFT")))).all()
    for job in running:
        if (job.params or {}).get("update_id") == upd.id:
            return RedirectResponse(f"/jobs/{job.id}", status_code=303)
    job = enqueue(db, "AI_UPDATE_MATCH", {"update_id": upd.id}, user)
    audit(db, user, "ki_pruefung_abgleich", "price_update", upd.id, {"job": job.id}, client_ip(request))
    return RedirectResponse(f"/jobs/{job.id}", status_code=303)


@router.post("/aktualisierungen/{upd_id}/abschliessen", dependencies=[Depends(check_csrf)])
async def finish(request: Request, upd_id: int, db: Session = Depends(get_db), user: User = Depends(current_user)):
    """Ein Klick: als aktuelle Liste übernehmen und die fertige Excel-Liste herunterladen."""
    upd = _get(db, upd_id, user)
    form = await request.form()
    valid_from = str(form.get("gueltig_ab") or "").strip() or None
    if valid_from and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", valid_from):
        return _back(upd_id, form, "Gültig ab: Datum im Format JJJJ-MM-TT")
    if not upd.adopted_list_id:
        upd.valid_from = valid_from
        try:
            pl = adopt_as_current(db, upd, user.id)
        except ValueError as e:
            return _back(upd_id, form, str(e))
        audit(db, user, "abgleich_uebernommen", "price_update", upd.id, {"neue_liste": pl.id}, client_ip(request))
    return RedirectResponse(f"/aktualisierungen/{upd_id}?fertig=1", status_code=303)
