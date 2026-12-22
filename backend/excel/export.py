"""Excel-Export eines Vergleichs bzw. einer Kalkulation.

Schutz gegen Formel-Injektion: Jeder Text wird ausdrücklich als Text geschrieben (nie als Formel).
Texte, die mit = + - @ oder Tab/CR beginnen, werden zusätzlich markiert, damit sie auch beim
späteren Bearbeiten in Excel nicht als Formel gelten. Beträge werden als exakte Dezimalzahlen geschrieben.
"""

from __future__ import annotations

import io
from decimal import Decimal

import openpyxl
from openpyxl.cell import WriteOnlyCell
from openpyxl.cell.cell import Cell
from openpyxl.styles import Alignment, Font
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from backend.comparison.service import STATUS_LABELS, STATUSES, percent_change
from backend.services.manufacturers import code_map, with_code
from backend.models.entities import (
    CalculationResult,
    CalculationRun,
    Comparison,
    ComparisonItem,
    ImportMessage,
    Manufacturer,
    PriceList,
    Rule,
)

DANGEROUS_PREFIX = ("=", "+", "-", "@", "\t", "\r")
MONEY_FORMAT = "#,##0.00"
PERCENT_FORMAT = '0.0" %"'
BOLD = Font(bold=True)
# EK 0,01 steht bei uns als Platzhalter für „kein Preis eingespielt“: keine Marge, keine EK-Änderung in %
PLACEHOLDER_EK = Decimal("0.01")


def compact(v: Decimal | None) -> Decimal | None:
    """Ohne angehängte Nullen ins Excel (Standardformat): 2,8000 -> 2,8, 3,0000 -> 3."""
    if v is None:
        return None
    v = v.normalize()
    return v.quantize(Decimal(1)) if v == v.to_integral() else v


class _Sheet:
    def __init__(self, wb, title: str, header: list[str], widths: list[int] | None = None):
        self.ws = wb.create_sheet(title)
        for i, w in enumerate(widths or [], start=1):
            self.ws.column_dimensions[openpyxl.utils.get_column_letter(i)].width = w
        self.ws.freeze_panes = "A2"
        self.row([self._cell(h, bold=True) for h in header])

    def _cell(self, value, fmt: str | None = None, bold: bool = False):
        c = WriteOnlyCell(self.ws, value=value)
        if isinstance(value, str):
            c.data_type = "s"  # nie als Formel
            if value.startswith(DANGEROUS_PREFIX):
                c.alignment = Alignment(horizontal="left")
                c.quotePrefix = True  # Excel behandelt den Inhalt dauerhaft als Text
        if fmt:
            c.number_format = fmt
        if bold:
            c.font = BOLD
        return c

    def row(self, values: list) -> None:
        self.ws.append([v if isinstance(v, Cell) else self._cell(v) for v in values])

    def money(self, v):
        return self._cell(v, MONEY_FORMAT) if isinstance(v, Decimal) else self._cell(v)

    def percent(self, v):
        return self._cell(v, PERCENT_FORMAT) if isinstance(v, Decimal) else self._cell(v)


ITEM_HEADER = ["Artikelnummer", "Original-Nr.", "Alte Artikelnummer", "Hersteller", "Bezeichnung", "Kategorie", "Staffel ab",
               "Preis alt", "Preis neu", "Währung", "Differenz", "Differenz %", "Status", "Zuordnung", "Hinweis"]
ITEM_WIDTHS = [18, 16, 18, 18, 40, 18, 10, 12, 12, 9, 12, 12, 16, 14, 50]


def _item_row(sh: _Sheet, i: ComparisonItem, mfr: dict, codes: dict) -> None:
    code = codes.get(i.manufacturer_id)
    old_nr = with_code(i.old_article.article_number, codes.get(i.old_article.manufacturer_id)) if i.old_article else None
    new_nr = with_code(i.article_number, code)
    hint = " ".join(filter(None, [
        i.note,
        f"Geändert: {', '.join(i.changed_fields)}" if i.changed_fields else None,
        ("Kandidaten: " + ", ".join(f"{with_code(c['number'], code)} ({c['score']})" for c in i.candidates))
        if i.candidates else None,
    ]))
    sh.row([new_nr, i.article_number, old_nr if old_nr != new_nr else None, mfr.get(i.manufacturer_id),
            i.description, i.category, i.min_quantity, sh.money(i.old_amount), sh.money(i.new_amount), i.currency,
            sh.money(i.difference), sh.percent(i.difference_percent), STATUS_LABELS.get(i.status, i.status),
            i.match_method, hint or None])


def _calc_sheet(wb, db: Session, run: CalculationRun | None, title: str = "Kalkulation") -> None:
    sh = _Sheet(wb, title, ["Zeile", "Artikelnummer", "Original-Nr.", "Bezeichnung", "Ausgangspreis", "Ergebnis",
                            "Währung", "Status", "Fehler", "Rechenweg"], [8, 18, 16, 40, 14, 14, 9, 10, 40, 90])
    codes = code_map(db)
    if run is None:
        sh.row(["Keine Kalkulation für die neue Liste vorhanden."])
        return
    rule = db.get(Rule, run.rule_version.rule_id)
    sh.row([f"Regel {rule.name} v{run.rule_version.version}, Menge {run.quantity}, berechnet {run.created_at:%d.%m.%Y %H:%M} UTC"])
    stmt = (select(CalculationResult).where(CalculationResult.run_id == run.id)
            .options(selectinload(CalculationResult.article)).order_by(CalculationResult.id))
    for r in db.scalars(stmt):
        steps = []
        for t in r.trace:
            part = f"{t.get('nr')}. {t.get('text') or t.get('typ')}"
            if t.get("operand"):
                part += f" {t['operand']}"
            if t.get("basis_wert"):
                part += f" (Basis {t['basis_wert']})"
            if t.get("betrag"):
                part += f" Betrag {t['betrag']}"
            part += f" = {t.get('ergebnis')}"
            steps.append(part)
        sh.row([r.article.source_row, with_code(r.article.article_number, codes.get(r.article.manufacturer_id)),
                r.article.article_number, r.article.description, sh.money(r.start_amount),
                sh.money(r.result_amount), r.currency, r.status, r.error, " | ".join(steps)])


def export_comparison(db: Session, cmp: Comparison) -> bytes:
    mfr = {m.id: m.name for m in db.scalars(select(Manufacturer))}
    codes = code_map(db)
    items = db.scalars(select(ComparisonItem).where(ComparisonItem.comparison_id == cmp.id)
                       .options(selectinload(ComparisonItem.old_article)).order_by(ComparisonItem.id)).all()
    wb = openpyxl.Workbook(write_only=True)

    s = cmp.summary or {}
    summary = _Sheet(wb, "Zusammenfassung", ["Angabe", "Wert"], [34, 60])
    for label, value in [
        ("Alte Liste", f"{cmp.old_list.name} ({cmp.old_list.source_file})"),
        ("Neue Liste", f"{cmp.new_list.name} ({cmp.new_list.source_file})"),
        ("Hersteller", mfr.get(cmp.manufacturer_id, "alle")),
        ("Verglichener Preis", cmp.price_type + (f" (Regel-Version v{cmp.rule_version.version})" if cmp.rule_version else "")),
        ("Menge", cmp.quantity),
        ("Berechnet (UTC)", f"{(cmp.updated_at or cmp.created_at):%d.%m.%Y %H:%M}"),
        ("Analysiert", s.get("analysiert", 0)),
    ] + [(STATUS_LABELS[st], s.get(st, 0)) for st in STATUSES]:
        summary.row([label, value])

    def items_sheet(title: str, wanted) -> None:
        sh = _Sheet(wb, title, ITEM_HEADER, ITEM_WIDTHS)
        for i in items:
            if wanted(i):
                _item_row(sh, i, mfr, codes)

    items_sheet("Alle Artikel", lambda i: True)
    items_sheet("Preisänderungen", lambda i: i.status in ("PREIS_ERHOEHT", "PREIS_GESENKT"))
    items_sheet("Neue Artikel", lambda i: i.status == "NEUER_ARTIKEL")
    items_sheet("Entfallene Artikel", lambda i: i.status == "ENTFALLENER_ARTIKEL")
    items_sheet("Unklare Zuordnungen", lambda i: i.status == "NICHT_EINDEUTIG")

    run = db.scalar(select(CalculationRun).where(CalculationRun.price_list_id == cmp.new_price_list_id)
                    .options(selectinload(CalculationRun.rule_version)).order_by(CalculationRun.id.desc()).limit(1))
    _calc_sheet(wb, db, run)

    errors = _Sheet(wb, "Fehler", ["Quelle", "Zeile", "Artikelnummer", "Spalte", "Code", "Meldung"],
                    [22, 8, 18, 18, 22, 80])
    for i in items:
        if i.status == "FEHLER":
            errors.row(["Vergleich", None, with_code(i.article_number, codes.get(i.manufacturer_id)), None,
                        "VERGLEICH", i.note])
    for label, list_id in (("Import alte Liste", cmp.old_price_list_id), ("Import neue Liste", cmp.new_price_list_id)):
        for m in db.scalars(select(ImportMessage).where(ImportMessage.price_list_id == list_id,
                                                        ImportMessage.level == "FEHLER")
                            .order_by(ImportMessage.source_row)):
            errors.row([label, m.source_row, None, m.column, m.code, m.text])

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def export_calculation(db: Session, run: CalculationRun) -> bytes:
    wb = openpyxl.Workbook(write_only=True)
    pl = db.get(PriceList, run.price_list_id)
    info = _Sheet(wb, "Zusammenfassung", ["Angabe", "Wert"], [30, 60])
    rule = db.get(Rule, run.rule_version.rule_id)
    for label, value in [("Preisliste", f"{pl.name} ({pl.source_file})"), ("Regel", f"{rule.name} v{run.rule_version.version}"),
                         ("Menge", run.quantity), ("Artikel", (run.summary or {}).get("artikel")),
                         ("Berechnet", (run.summary or {}).get("OK")), ("Fehler", (run.summary or {}).get("FEHLER"))]:
        info.row([label, value])
    _calc_sheet(wb, db, run)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def with_extra_number(description: str | None, extra: str | None) -> str | None:
    """Herstellerartikelnummer vor die Bezeichnung: „12345 Bezeichnung“ (nicht doppelt, wenn sie schon davor steht)."""
    if not extra:
        return description
    if not description:
        return extra
    if description == extra or description.startswith(f"{extra} "):
        return description
    return f"{extra} {description}"


def export_price_update(db: Session, upd, draft: bool = False) -> bytes:
    """Jahresabgleich: neue EK/VK-Liste mit unseren Artikeln. Entwurf deutlich gekennzeichnet."""
    from backend.comparison.update import REASON_LABELS, RESOLUTION_LABELS, STATUS_LABELS as UL, vk_factor
    from backend.models.entities import PriceUpdateItem

    codes = code_map(db)
    items = db.scalars(select(PriceUpdateItem).where(PriceUpdateItem.update_id == upd.id)
                       .order_by(PriceUpdateItem.id)).all()
    rule_label = None
    if upd.rule_version:
        rule_label = f"{db.get(Rule, upd.rule_version.rule_id).name} v{upd.rule_version.version}"
    wb = openpyxl.Workbook(write_only=True)
    s = upd.summary or {}
    open_ = s.get("offen", 0)
    info = _Sheet(wb, "Zusammenfassung", ["Angabe", "Wert"], [36, 70])
    if draft:
        info.row([info._cell("ENTWURF", bold=True),
                  info._cell(f"ENTWURF – {open_} Positionen ungeprüft. Nicht als Preisliste verwenden.", bold=True)])
    basis = (f"UVP/RRP, EK = UVP - {upd.dealer_discount} % Händlerrabatt" if upd.price_type == "UVP"
             else "EK direkt")
    if upd.list_currency and upd.list_currency != "EUR":
        basis += f", Währung {upd.list_currency} × Kurs {upd.exchange_rate} = EUR (auf Cent gerundet)"
    from backend.comparison.update import EXCEPTION_LABELS
    exceptions = "; ".join(f"{EXCEPTION_LABELS.get(ex['typ'], ex['typ'])} {ex['wert']}: {ex['regel']}"
                           for ex in upd.exceptions or []) or "keine"
    for label, value in [
        ("Unsere Liste (EK/VK bisher)", f"{upd.base_list.name} ({upd.base_list.source_file})"),
        ("Herstellerliste (neu)", f"{upd.source_list.name} ({upd.source_list.source_file})"),
        ("Umfang", "Teilliste (nur einzelne Serien)" if upd.scope == "TEIL" else "Jahrespreisliste"),
        ("Herstellerliste liefert", basis), ("VK-Standardregel (aus neuem EK)", rule_label or "keine"),
        ("Eigene Kalkulation (Ausnahmen)", exceptions),
        ("Gegenrechnung", "jeder VK unabhängig nachgerechnet; Abweichungen sind als Fehler markiert"),
        ("Prüfschwelle EK-Änderung %", upd.review_threshold), ("Artikel", s.get("artikel", 0)),
    ] + [(UL[k], s.get(k, 0)) for k in UL] + [
        ("Noch ungeprüft", open_),
        ("Beim Hersteller angefragt (vorerst alter Preis)", s.get("anfrage", 0)),
        ("Aus unserer Liste entfernt (Blatt „Entfernt“)", s.get("entfernt", 0)),
        ("Nur beim Hersteller (ignoriert)", s.get("ignoriert_nur_beim_hersteller", 0))]:
        info.row([label, value])

    decisions = {"NEU": "neuer Preis", "ALT": "alter Preis behalten", "MANUELL": "VK von Hand"}
    # Regel, Rechenweg, Gegenrechnung und Prüfvermerk stehen in der App (Prüfseite, Protokoll), nicht in der Ausgabe.
    # „Kennzeichnung“ bleibt leer zum Ausfüllen.
    # Herstellerpreis nur, wenn er sich vom EK unterscheidet (UVP-Liste oder Fremdwährung) – sonst doppelt
    source_cols = draft or upd.price_type == "UVP" or (upd.list_currency or "EUR") != "EUR"
    # Hersteller mit Herstellerartikelnummer (Schalter beim Hersteller): eigene Spalte und vor der Bezeichnung
    extra_ids = set(db.scalars(select(Manufacturer.id).where(Manufacturer.has_extra_number.is_(True))))
    extra_col = any(i.manufacturer_id in extra_ids for i in items)
    cols = [("Artikelnummer", 18), ("Original-Nr.", 16)]
    if extra_col:
        cols += [("Herstellerartikelnummer", 16)]
    cols += [("Bezeichnung", 40)]
    if source_cols:
        cols += [("Herstellerpreis", 14), ("Währung Hersteller", 10)]
    cols += [("EK alt", 12), ("EK neu", 12), ("EK Δ%", 10), ("VK alt", 12),
             ("VK neu", 12), ("VK Δ%", 10), ("Faktor VK/EK", 11), ("Marge %", 10), ("Währung", 9)]
    if draft:  # Prüfspalten nur im Entwurf; die endgültige Preisliste enthält sie nicht
        cols += [("Status", 20), ("Prüfhinweise", 60), ("Entscheidung", 20)]
    cols += [("Aktiv", 8), ("Kennzeichnung", 20)]
    header, widths = [c[0] for c in cols], [c[1] for c in cols]
    main = _Sheet(wb, "ENTWURF Neue Preisliste" if draft else "Neue Preisliste", header, widths)
    open_items = _Sheet(wb, "Zu prüfen", header, widths)
    removed = [i for i in items if i.removed_at]
    for i in items:
        if i.removed_at:  # aus unserer Liste entfernt: steht nur im Blatt „Entfernt“
            continue
        hints = "; ".join([REASON_LABELS.get(r, r) for r in i.reasons or []] + ([i.note] if i.note else []))
        # Immer ausweisen, auch bei „alter Preis bleibt“ (dann 0 %). Leer nur ohne Vergleichswert:
        # EK 0,01 im Vorjahr = Preis fehlt (wäre z. B. +471.900 %), kein alter VK.
        ek_pct = (percent_change(i.old_amount, i.final_ek)
                  if i.old_amount and i.old_amount > PLACEHOLDER_EK and i.final_ek is not None else None)
        vk_pct = percent_change(i.vk_old, i.final_vk) if i.vk_old and i.final_vk is not None else None
        row = [with_code(i.article_number, codes.get(i.manufacturer_id)), i.article_number]
        if extra_col:
            extra = i.extra_number if i.manufacturer_id in extra_ids else None
            row += [extra, with_extra_number(i.description, extra)]
        else:
            row.append(i.description)
        if source_cols:
            row += [main.money(i.source_amount), i.source_currency]
        row += [main.money(i.old_amount), main.money(i.final_ek),
               main.percent(ek_pct), main.money(i.vk_old), main.money(i.final_vk), main.percent(vk_pct),
               main._cell(compact(vk_factor(i.final_ek, i.final_vk))),
               main.percent(margin(i.final_ek, i.final_vk)),
               i.currency]
        if draft:
            row += [UL.get(i.status, i.status), hints, RESOLUTION_LABELS.get(i.resolution)
                    or decisions.get(i.decision, i.decision)]
        row += [1 if i.active else 0, "Sonderpreis" if i.resolution == "SONDERPREIS" else None]
        main.row(row)
        if i.needs_review and not i.reviewed_at:
            open_items.row([open_items._cell(v.value, v.number_format) if isinstance(v, Cell) else v for v in row])
    if removed:
        from backend.models.entities import User

        names = {u.id: u.username for u in db.scalars(select(User))}
        gone = _Sheet(wb, "Entfernt", ["Artikelnummer", "Original-Nr.", "Herstellerartikelnummer", "Bezeichnung",
                                       "EK alt", "VK alt", "Status im Abgleich", "Entfernt von", "Entfernt am"],
                      [18, 16, 16, 40, 12, 12, 24, 16, 18])
        for i in removed:
            gone.row([with_code(i.article_number, codes.get(i.manufacturer_id)), i.article_number, i.extra_number,
                      i.description, gone.money(i.old_amount), gone.money(i.vk_old), UL.get(i.status, i.status),
                      names.get(i.removed_by, ""), f"{i.removed_at:%d.%m.%Y %H:%M}"])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def margin(ek, vk):
    """Rohertragsmarge in % vom VK: (VK − EK) / VK × 100. Leer ohne echten EK (fehlt oder Platzhalter 0,01)."""
    if ek is None or ek <= PLACEHOLDER_EK or vk in (None, Decimal(0)):
        return None
    return ((vk - ek) / vk * 100).quantize(Decimal("0.1"))


def export_customer_changes(db: Session, upd) -> bytes:
    """Preisänderungsliste für Kunden: nur Artikel mit geändertem VK, alt -> neu, gültig ab."""
    from backend.models.entities import PriceUpdateItem

    codes = code_map(db)
    items = db.scalars(select(PriceUpdateItem).where(PriceUpdateItem.update_id == upd.id)
                       .order_by(PriceUpdateItem.article_number)).all()
    who = upd.base_list.manufacturer.name if upd.base_list.manufacturer else upd.base_list.name
    valid = ".".join(reversed(upd.valid_from.split("-"))) if upd.valid_from else None
    wb = openpyxl.Workbook(write_only=True)
    sh = _Sheet(wb, "Preisänderungen", ["Artikelnummer", "Bezeichnung", "Preis bisher", "Preis neu", "Änderung %",
                                         "Gültig ab"], [18, 44, 14, 14, 12, 12])
    for i in items:
        if i.removed_at or not i.active or i.vk_old is None or i.final_vk is None or i.final_vk == i.vk_old:
            continue
        change = percent_change(i.vk_old, i.final_vk) if i.vk_old else None
        sh.row([with_code(i.article_number, codes.get(i.manufacturer_id)), i.description, sh.money(i.vk_old),
                sh.money(i.final_vk), sh.percent(change), valid])
    info = _Sheet(wb, "Info", ["Angabe", "Wert"], [30, 60])
    info.row(["Hersteller", who])
    info.row(["Gültig ab", valid or "nicht angegeben"])
    info.row(["Preise", "netto, in " + (upd.base_list.currency or "EUR")])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _inquiry_reason(i) -> str:
    """Warum wir anfragen – für den Hersteller formuliert, ohne unsere internen Angaben."""
    cands = i.candidates or []
    if cands and cands[0].get("dublette"):
        prices = " / ".join(f"{money_de(Decimal(c['price']))} {c.get('currency') or ''}".strip()
                            for c in cands if c.get("price"))
        return "steht mehrfach mit unterschiedlichem Preis in Ihrer Liste" + (f" ({prices})" if prices else "")
    if cands:
        return ("nicht eindeutig in Ihrer Liste gefunden, ähnliche Nummern: "
                + ", ".join(str(c.get("number") or "") for c in cands))
    if i.status == "NICHT_IN_HERSTELLERLISTE":
        return "nicht in Ihrer Liste enthalten"
    if i.source_article_id and i.source_amount is None:
        return "in Ihrer Liste ohne Preis"
    if i.source_amount is not None:
        return f"Preis bitte bestätigen (Ihre Liste: {money_de(i.source_amount)} {i.source_currency or ''})".strip()
    return "bitte Preis nennen"


def money_de(v: Decimal) -> str:
    return f"{v:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


def export_inquiry(db: Session, upd) -> bytes:
    """Preisanfrage an den Hersteller: alle Artikel mit „beim Hersteller anfragen“, Preisspalte leer zum Ausfüllen.
    Geht nach außen: Original-Nummern ohne unser Kürzel, keine EK/VK von uns."""
    from backend.models.entities import PriceUpdateItem

    items = db.scalars(select(PriceUpdateItem).where(
        PriceUpdateItem.update_id == upd.id, PriceUpdateItem.resolution == "ANFRAGE",
        PriceUpdateItem.removed_at.is_(None)).order_by(PriceUpdateItem.id)).all()
    extra = any(i.extra_number for i in items)
    label = "UVP" if upd.price_type == "UVP" else "EK"
    cols = [("Artikelnummer", 20)] + ([("Herstellerartikelnummer", 22)] if extra else []) + [
        ("Bezeichnung", 44), (f"Preis ({label})", 14), ("Währung", 10), ("Grund der Anfrage", 60)]
    wb = openpyxl.Workbook(write_only=True)
    sh = _Sheet(wb, "Preisanfrage", [c[0] for c in cols], [c[1] for c in cols])
    for i in items:
        sh.row([i.article_number] + ([i.extra_number] if extra else [])
               + [i.description, sh.money(None), upd.list_currency or "EUR", _inquiry_reason(i)])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def list_status(status: str, ek, vk) -> str:
    """Status für den Listen-Export: Platzhalter-EK und unplausible VK deutlich benennen."""
    if ek is not None and ek <= PLACEHOLDER_EK:
        return "Preis fehlt (EK 0,01)"
    if ek is not None and vk is not None and ek > 0 and vk > ek * 20:
        return "VK unplausibel (über 20 × EK)"
    return status


def export_price_list(db: Session, pl: PriceList) -> bytes:
    """Gespeicherte Liste als Excel (z. B. unsere aktuelle EK/VK-Liste, inkl. später aufgenommener neuer Artikel).

    Eine Zeile je Artikel und Staffel; Preisspalten nur für Preisarten, die in der Liste vorkommen."""
    from backend.models.entities import Article, ArticlePrice

    codes = code_map(db)
    mfr = {m.id: m.name for m in db.scalars(select(Manufacturer))}
    articles = db.scalars(select(Article).where(Article.price_list_id == pl.id)
                          .options(selectinload(Article.prices)).order_by(Article.source_row, Article.id)).all()
    present = {p.price_type for a in articles for p in a.prices}
    ours = pl.kind == "UNSERE"
    labels = {"EK": "EK", "LISTE": "VK" if ours else "Listenpreis", "UVP": "UVP"}
    types = [t for t in ("EK", "LISTE", "UVP") if t in present]
    with_margin = "EK" in present and "LISTE" in present
    has_scale = any(p.min_quantity is not None for a in articles for p in a.prices)
    has_kalk = any(a.calc_factor is not None for a in articles)
    has_inactive = any(not a.active for a in articles)

    header = ["Artikelnummer", "Original-Nr.", "Hersteller", "Bezeichnung", "Kategorie", "Einheit"]
    widths = [18, 16, 18, 44, 18, 9]
    if has_scale:
        header, widths = header + ["Staffel ab"], widths + [10]
    header += [labels[t] for t in types]
    widths += [12] * len(types)
    if with_margin:
        header, widths = header + ["Marge %"], widths + [10]
    if has_kalk:
        header, widths = header + ["Kalk"], widths + [8]
    header, widths = header + ["Währung", "Status"], widths + [9, 11]
    if has_inactive:
        header, widths = header + ["Aktiv"], widths + [8]

    wb = openpyxl.Workbook(write_only=True)
    sh = _Sheet(wb, "Preisliste", header, widths)
    for a in articles:
        by_qty: dict = {}
        for p in a.prices:
            by_qty.setdefault(p.min_quantity, {})[p.price_type] = p
        for qty, prices in sorted(by_qty.items(), key=lambda kv: (kv[0] is not None, kv[0] or 0)) or [(None, {})]:
            amounts = {t: prices[t].amount if t in prices else None for t in types}
            row = [with_code(a.article_number, codes.get(a.manufacturer_id)), a.article_number,
                   mfr.get(a.manufacturer_id, a.manufacturer_raw), a.description, a.category, a.unit]
            if has_scale:
                row.append(sh._cell(qty, "0") if qty is not None else None)
            row += [sh.money(amounts[t]) for t in types]
            if with_margin:
                row.append(sh.percent(margin(amounts.get("EK"), amounts.get("LISTE"))))
            if has_kalk:
                row.append(sh._cell(compact(a.calc_factor)))  # 2,8 statt 2,80, 3 statt 3,0
            currency = next((p.currency for p in prices.values()), pl.currency)
            row += [currency, list_status(a.status, amounts.get("EK"), amounts.get("LISTE"))]
            if has_inactive:
                row.append(1 if a.active else 0)
            sh.row(row)
    info = _Sheet(wb, "Info", ["Angabe", "Wert"], [24, 70])
    for label, value in [("Liste", pl.name), ("Art", {"UNSERE": "Unsere EK/VK-Liste", "HERSTELLER": "Herstellerliste"}
                                                      .get(pl.kind or "", "Liste")),
                         ("Hersteller", pl.manufacturer.name if pl.manufacturer else "mehrere/unbekannt"),
                         ("Quelle", pl.source_file), ("Stand", pl.imported_at.strftime("%d.%m.%Y %H:%M") if pl.imported_at else ""),
                         ("Gültig ab", ".".join(reversed(pl.valid_from.split("-"))) if pl.valid_from else "nicht angegeben"),
                         ("Artikel", len(articles))]:
        info.row([label, value])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
