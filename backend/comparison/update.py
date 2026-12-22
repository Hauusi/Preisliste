"""Jahresabgleich: unsere aktuelle EK/VK-Liste + neue Herstellerliste -> neue EK/VK-Liste.

Ablauf pro Artikel unserer Liste:
- Zuordnung zur Herstellerliste über die Matching-Kaskade (unsichere Treffer werden nie übernommen).
- EK neu = Preis der Herstellerliste (EK) bzw. UVP - Händlerrabatt, bei Fremdwährung × Umrechnungskurs.
- VK neu = Regel des Herstellers (oder Ausnahme-Regel der Serie), angewendet auf EK neu.
- Jeder VK wird unabhängig nachgerechnet (Gegenrechnung). Abweichung = FEHLER, alter Preis bleibt.
- Auffälligkeiten (Prüfgründe) verlangen eine Bestätigung, bevor final exportiert werden kann.
Artikel, die nur in der Herstellerliste stehen, werden ignoriert.
"""

from __future__ import annotations

from collections import defaultdict
from decimal import ROUND_HALF_UP, Decimal

from sqlalchemy import delete, insert, select
from sqlalchemy.orm import Session, selectinload

from backend.calculations.engine import PriceInput, RuleDefinition, calculate
from backend.calculations.general import round_ek, vk_rule
from backend.calculations.verify import recalc
from backend.comparison.service import match_articles, percent_change
from backend.excel.importer import normalize_article_number
from backend.matching.cascade import strip_zeros
from backend.models.entities import (
    Article,
    ArticlePrice,
    ImportMessage,
    Manufacturer,
    MatchDecision,
    PriceList,
    PriceUpdate,
    PriceUpdateItem,
    Rule,
    RuleException,
    RuleVersion,
    utcnow,
)

CENT = Decimal("0.01")
# EK 0,01 in unserer Liste: Preis vom Vorjahr fehlt (oder Abverkauf) – wird immer zur Prüfung vorgelegt
PLACEHOLDER_EK = CENT
# VK über dem 20-fachen EK ist nie gewollt (Tippfehler/Importfehler): so ein alter VK wird nie beibehalten
MAX_FACTOR = Decimal(20)
EK_JUMP = Decimal(5)  # neuer EK mehr als 5 × oder weniger als 1/5 des alten: fast immer Spalten- oder Tippfehler
MAX_EK = Decimal(1_000_000)  # EK ab 1 Mio. ohne Vorjahrespreis: EAN/Artikelnummer statt Preis?
# EK-Änderung ab 5 % (Erhöhung oder Senkung) wird von Hand geprüft
DEFAULT_THRESHOLD = Decimal(5)
STATUSES = ("OK", "PRUEFEN", "NICHT_EINDEUTIG", "NICHT_IN_HERSTELLERLISTE", "UNVERAENDERT", "FEHLER")
STATUS_LABELS = {
    "OK": "in Ordnung", "PRUEFEN": "Preisänderung", "NICHT_EINDEUTIG": "Zuordnung unklar",
    "NICHT_IN_HERSTELLERLISTE": "fehlt beim Hersteller", "UNVERAENDERT": "nicht in Teilliste (unverändert)",
    "FEHLER": "Fehler",
}
REASON_LABELS = {
    "EK_AENDERUNG": "EK-Änderung über Prüfschwelle",
    "VK_ABWEICHUNG": "VK-Änderung passt nicht zur EK-Änderung (Vorjahr anders kalkuliert?)",
    "VK_UNTER_EK": "VK neu liegt unter EK neu",
    "SONDERPREIS": "alter VK passt nicht zur Kalkulation (Abverkauf/Sonderpreis?) – alter VK vorgeschlagen",
    "PREIS_NULL": "Preis ist 0",
    "KEIN_ALTER_EK": "kein EK im Vorjahr",
    "KEIN_ALTER_VK": "kein VK im Vorjahr",
    "VORJAHR_FEHLT": "Preis vom Vorjahr fehlt (EK 0,01) – Abverkauf? alter VK vorgeschlagen, kalkulierter daneben",
    "VK_UNPLAUSIBEL": "VK unplausibel (mehr als 20 × EK)",
    "EK_UNPLAUSIBEL": "EK unplausibel (mehr als 5 × bzw. unter 1/5 des alten EK) – alter Preis bleibt",
    "NICHT_GEGENGEPRUEFT": "Kalkulation nicht automatisch nachrechenbar",
    "UNKLAR": "Zuordnung unklar",
    "DOPPELT": "Artikelnummer doppelt mit unterschiedlichem Preis",
    "NEUE_VERSION": "neue Version beim Hersteller (andere Herstellerartikelnummer)",
    "FEHLT": "fehlt in der Herstellerliste",
    "FEHLER": "Berechnung nicht möglich",
}
# Lösungen, wenn die Herstellerliste keinen eindeutigen Preis liefert
RESOLUTION_LABELS = {
    "INAKTIV": "inaktiv gesetzt, alter Preis bleibt", "VORJAHR": "Preis vom Vorjahr behalten",
    "ANFRAGE": "beim Hersteller anfragen, vorerst alter Preis", "PREIS": "Preis von Hand", "SONDERPREIS": "Sonderpreis",
}
RESOLVABLE = ("NICHT_EINDEUTIG", "NICHT_IN_HERSTELLERLISTE", "FEHLER")
SCOPES = {"VOLL": "Jahrespreisliste (vollständig)", "TEIL": "Preiserhöhung einzelner Serien (Teilliste)"}


def de(v: Decimal | None, min_places: int = 2) -> str:
    """Decimal deutsch für Rechenwege: 1234.5 -> 1.234,50, 0.095 -> 0,095."""
    if v is None:
        return ""
    places = max(min_places, -v.normalize().as_tuple().exponent)
    text = f"{abs(v):,.{places}f}".replace(",", "X").replace(".", ",").replace("X", ".")
    return ("-" if v < 0 else "") + text


def normalize_series(value: str | None) -> str:
    return " ".join((value or "").split()).casefold()


EXCEPTION_LABELS = {"ARTIKEL": "Artikel", "PREFIX": "Nummer beginnt mit", "SERIE": "Serie"}


def normalize_exception(match_type: str, value: str) -> str:
    return normalize_article_number(value) if match_type in ("PREFIX", "ARTIKEL") else normalize_series(value)


def _price(a: Article | None, price_type: str):
    """Preis des Typs: ohne Staffel bevorzugt, sonst kleinste Staffel."""
    if a is None:
        return None
    cands = [p for p in a.prices if p.price_type == price_type]
    if not cands:
        return None
    return min(cands, key=lambda p: (p.min_quantity is not None, p.min_quantity or 0))


def vk_factor(ek, vk) -> Decimal | None:
    """Faktor VK/EK der endgültigen Preise, auf zwei Nachkommastellen (119,90 / 47,20 = 2,54).
    Leer ohne echten EK (fehlt oder Platzhalter 0,01)."""
    if ek is None or vk is None or ek <= PLACEHOLDER_EK:
        return None
    return (vk / ek).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _pct(old, new):
    return percent_change(old, new) if old not in (None, Decimal(0)) and new is not None else None


def snapshot_exceptions(db: Session, manufacturer_id: int | None) -> list[dict]:
    """Aktuelle Serien-Ausnahmen eines Herstellers mit der jeweils aktuellen Regelversion festhalten."""
    if manufacturer_id is None:
        return []
    out = []
    for ex in db.scalars(select(RuleException).where(RuleException.manufacturer_id == manufacturer_id)
                         .order_by(RuleException.id)):
        rule = db.get(Rule, ex.rule_id)
        if rule is None or rule.deleted:
            continue
        rv = db.scalar(select(RuleVersion).where(RuleVersion.rule_id == rule.id,
                                                 RuleVersion.version == rule.current_version))
        out.append({"id": ex.id, "typ": ex.match_type, "wert": ex.value, "norm": ex.value_normalized,
                    "rule_version_id": rv.id, "regel": f"{rule.name} v{rv.version}"})
    return out


class _Ctx:
    def __init__(self, db: Session, upd: PriceUpdate):
        self.upd = upd
        rv = db.get(RuleVersion, upd.rule_version_id) if upd.rule_version_id else None
        self.rule = vk_rule(RuleDefinition.model_validate(rv.definition)) if rv else None
        self.rule_label = f"Standard: {db.get(Rule, rv.rule_id).name} v{rv.version}" if rv else None
        self.basis = upd.price_type  # EK oder UVP: was die Herstellerliste liefert
        self.discount = upd.dealer_discount
        self.threshold = upd.review_threshold if upd.review_threshold is not None else DEFAULT_THRESHOLD
        self.list_currency = upd.list_currency
        self.rate = upd.exchange_rate
        # Artikel, die der Hersteller als entfallen kennzeichnet (Importmeldung ENTFALLEN)
        rows = dict(db.execute(select(ImportMessage.source_row, ImportMessage.text).where(
            ImportMessage.price_list_id == upd.source_price_list_id, ImportMessage.code == "ENTFALLEN")).all())
        self.discontinued = {a_id: rows[r] for a_id, r in db.execute(select(Article.id, Article.source_row).where(
            Article.price_list_id == upd.source_price_list_id, Article.source_row.in_(list(rows)))).all()} if rows else {}
        # Mehrfach vorhandene Nummern in unserer Liste: erste Zeile -> alle Zeilen (nur die erste wird abgeglichen)
        self.base_dups = base_duplicates(db, upd.base_price_list_id) if upd.base_price_list_id else {}
        self._kalk_rules: dict = {}
        self.exceptions = []
        for ex in upd.exceptions or []:
            erv = db.get(RuleVersion, ex["rule_version_id"])
            typ = EXCEPTION_LABELS.get(ex["typ"], ex["typ"])
            self.exceptions.append({**ex, "rule": vk_rule(RuleDefinition.model_validate(erv.definition)),
                                    "label": f"Ausnahme {typ} „{ex['wert']}“: {ex['regel']}"})

    def pick_rule(self, base: Article, source: Article | None):
        """(Regel, Bezeichnung, Fehler). Mehrere passende Ausnahmen mit verschiedenen Regeln = Fehler."""
        series = {normalize_series(base.category), normalize_series(source.category if source else None)} - {""}
        number = base.article_number_normalized or ""
        # Einzelne Artikel (von Hand ausgewählt) gehen vor Nummernanfang/Serie
        hits = [ex for ex in self.exceptions if ex["typ"] == "ARTIKEL" and ex["norm"] == number]
        if not hits:
            hits = [ex for ex in self.exceptions
                    if (ex["typ"] == "SERIE" and ex["norm"] in series)
                    or (ex["typ"] == "PREFIX" and number.startswith(ex["norm"]))]
        if len({ex["rule_version_id"] for ex in hits}) > 1:
            return None, None, "Mehrere Ausnahmen passen: " + "; ".join(ex["label"] for ex in hits)
        if hits and hits[0]["typ"] == "ARTIKEL":
            return hits[0]["rule"], hits[0]["label"], None
        # „Kalk“ aus unserer Liste (Faktor je Artikel) geht vor Serie/Nummernanfang und Standardregel
        if base.calc_factor is not None:
            return self.kalk_rule(base.calc_factor)
        if hits:
            return hits[0]["rule"], hits[0]["label"], None
        return self.rule, self.rule_label, None

    def kalk_rule(self, factor: Decimal):
        """Standardregel mit dem Faktor aus der Spalte „Kalk“ (Rundung usw. wie Standard)."""
        if factor not in self._kalk_rules:
            label = f"Kalk aus unserer Liste: EK × {de(factor, 0)}"
            steps = self.rule.steps if self.rule else []
            if self.rule is None or self.rule.start_price != "EK" or not steps or steps[0].type != "multiply":
                self._kalk_rules[factor] = (None, label, "Kalk aus der Liste kann nicht angewendet werden: "
                                            "Standardregel ist kein „EK × Faktor“")
            else:
                data = self.rule.model_dump(mode="json")
                data["steps"][0]["factor"] = str(factor)
                self._kalk_rules[factor] = (RuleDefinition.model_validate(data), label, None)
        return self._kalk_rules[factor]


def compute_item(ctx: _Ctx, base: Article, source: Article | None, method: str | None,
                 candidates: list[dict] | None = None) -> dict:
    """Werte und Prüfgründe für einen Artikel unserer Liste berechnen."""
    ek_old_p, vk_old_p = _price(base, "EK"), _price(base, "LISTE")
    ek_old = ek_old_p.amount if ek_old_p else None
    vk_old = vk_old_p.amount if vk_old_p else None
    currency = (ek_old_p or vk_old_p).currency if (ek_old_p or vk_old_p) else "EUR"
    row = {"base_article_id": base.id, "manufacturer_id": base.manufacturer_id,
           "article_number": base.article_number, "description": base.description,
           # Herstellerartikelnummer: aus der neuen Herstellerliste, sonst wie bisher in unserer Liste
           "extra_number": (source.extra_number if source is not None else None) or base.extra_number,
           "old_amount": ek_old, "vk_old": vk_old, "currency": currency, "source_article_id": None,
           "match_method": method, "source_amount": None, "source_currency": None, "new_amount": None,
           "calculated_amount": None, "difference": None, "difference_percent": None, "vk_difference": None,
           "vk_difference_percent": None, "trace": None, "candidates": candidates or None, "note": None,
           "ek_text": None, "rule_label": None, "factor": None, "check_ok": None}
    reasons: list[str] = []
    notes: list[str] = []

    def keep_old(status: str, reason: str | None, note: str):
        if reason:
            reasons.append(reason)
        notes.append(note)
        row.update(status=status, final_ek=round_ek(ek_old), final_vk=vk_old, decision="ALT")
        # Preis bleibt: Änderung 0 % ausweisen statt leer (EK 0,01 = kein Vorjahrespreis bleibt leer)
        if ek_old is not None and ek_old > PLACEHOLDER_EK:
            row.update(difference=Decimal(0), difference_percent=Decimal(0))
        if vk_old:
            row.update(vk_difference=Decimal(0), vk_difference_percent=Decimal(0))

    if not base.article_number:
        keep_old("FEHLER", "FEHLER", f"Artikel ohne Artikelnummer (Zeile {base.source_row})")
    elif candidates and candidates[0].get("dublette"):
        rows = ", ".join(str(c["row"]) for c in candidates)
        keep_old("NICHT_EINDEUTIG", "DOPPELT", f"Steht {len(candidates)}× in der Herstellerliste mit unterschiedlichem "
                 f"Preis (Zeilen {rows}) – bitte die richtige Zeile wählen")
    elif candidates:
        keep_old("NICHT_EINDEUTIG", "UNKLAR", "Möglicher Treffer in der Herstellerliste, bitte auswählen")
    elif source is None and ctx.upd.scope == "TEIL":
        keep_old("UNVERAENDERT", None, "Nicht in der Teilliste – EK und VK bleiben unverändert")
    elif source is None:
        keep_old("NICHT_IN_HERSTELLERLISTE", "FEHLT", "Fehlt in der Herstellerliste – alter EK und VK bleiben")
    else:
        row["source_article_id"] = source.id
        _compute_prices(ctx, base, source, row, reasons, notes, keep_old, ek_old, vk_old, currency)
    group = ctx.base_dups.get(base.id) if base.id is not None else None
    if group and _base_duplicate_note(group, reasons, notes) and row["status"] == "OK":
        row["status"] = "PRUEFEN"
    if method == "NEUE_VERSION":
        # kein EK/VK im Vorjahr ist bei einer neuen Version selbstverständlich
        reasons[:] = [r for r in reasons if r not in ("KEIN_ALTER_EK", "KEIN_ALTER_VK")] + ["NEUE_VERSION"]
        notes.append(f"Neue Version beim Hersteller (Hst.-Nr. {row['extra_number']}) – kommt als eigene Position "
                     "in die neue Liste")
        if row["status"] == "OK":
            row["status"] = "PRUEFEN"
    if base.id is None:
        row.pop("base_article_id")  # neue Version: gehört zur Zeile ihres Artikels, wird vom Aufrufer gesetzt
    # Auch bei „alter Preis bleibt“ und „VK von Hand“ den tatsächlichen Faktor zeigen
    row["factor"] = vk_factor(row.get("final_ek"), row.get("final_vk"))
    row["reasons"] = sorted(set(reasons)) or None
    row["note"] = "; ".join(notes) or None
    row["needs_review"] = row["status"] not in ("OK", "UNVERAENDERT") or "DOPPELT" in reasons
    return row


def _dup_values(a: Article) -> tuple:
    ek, vk = _price(a, "EK"), _price(a, "LISTE")
    return ((ek.amount, ek.currency) if ek else None, (vk.amount, vk.currency) if vk else None, a.calc_factor)


def _base_duplicate_note(group: list[Article], reasons: list, notes: list) -> bool:
    """Gleiche Nummer mehrfach in unserer Liste: es zählt die erste Zeile. Gleicher EK, VK und Kalk = einmal, ohne
    Prüfung; sonst Prüfung von Hand. Rückgabe: True, wenn geprüft werden muss."""
    lines = ", ".join(str(a.source_row) for a in group)
    if len({_dup_values(a) for a in group}) == 1:
        notes.append(f"Steht {len(group)}× in unserer Liste (Zeilen {lines}) mit gleichem Preis – zählt einmal")
        return False

    def describe(a: Article) -> str:
        ek, vk = _price(a, "EK"), _price(a, "LISTE")
        parts = [f"Zeile {a.source_row}: EK {de(ek.amount) if ek else '–'}", f"VK {de(vk.amount) if vk else '–'}"]
        if a.calc_factor is not None:
            parts.append(f"Kalk {de(a.calc_factor, 0)}")
        return " ".join(parts)

    what = "EK" if len({_dup_values(a)[0] for a in group}) > 1 else "VK/Kalk"
    reasons.append("DOPPELT")
    notes.append(f"Steht {len(group)}× in unserer Liste mit unterschiedlichem {what} ("
                 + "; ".join(describe(a) for a in group)
                 + f") – Zeile {group[0].source_row} gilt, die anderen entfallen")
    return True


def _compute_prices(ctx, base, source, row, reasons, notes, keep_old, ek_old, vk_old, currency):
    src = _price(source, ctx.basis)
    if src is None and source.id in ctx.discontinued:
        row["source_article_id"] = None
        return keep_old("NICHT_IN_HERSTELLERLISTE", "FEHLT", f"{ctx.discontinued[source.id]} – alter EK und VK bleiben")
    if src is None:
        return keep_old("FEHLER", "FEHLER", f"Herstellerliste enthält keinen {ctx.basis}-Preis für diesen Artikel")
    row.update(source_amount=src.amount, source_currency=src.currency)
    label = "UVP" if ctx.basis == "UVP" else "EK"
    text = f"{label} Hersteller {de(src.amount)} {src.currency}"
    value, changed = src.amount, False
    if ctx.basis == "UVP":
        if ctx.discount is None:
            return keep_old("FEHLER", "FEHLER", "Händlerrabatt beim Hersteller nicht hinterlegt")
        value = value * (Decimal(100) - ctx.discount) / Decimal(100)
        text += f" − {de(ctx.discount, 0)} % Händlerrabatt"
        changed = True
    if src.currency != currency:
        if not (ctx.rate and src.currency == ctx.list_currency and currency == "EUR"):
            return keep_old("FEHLER", "FEHLER",
                            f"Herstellerpreis in {src.currency}, unsere Liste in {currency}: "
                            f"kein Umrechnungskurs {src.currency} → {currency} beim Hersteller hinterlegt")
        value = value * ctx.rate
        text += f" × Kurs {de(ctx.rate, 0)}"
        changed = True
    ek_new = round_ek(value)  # allgemeine Regel: kaufmännisch auf 2 Nachkommastellen
    if changed or ek_new != value:
        text += f" = {de(ek_new)} {currency}"
    if source.source_row:
        text += f" (Herstellerliste Zeile {source.source_row})"  # damit jeder Preis in der Datei auffindbar ist
    row.update(new_amount=ek_new, ek_text=text)
    real_old = ek_old is not None and ek_old > PLACEHOLDER_EK
    if ((real_old and ek_new > PLACEHOLDER_EK and (ek_new >= ek_old * EK_JUMP or ek_new * EK_JUMP <= ek_old))
            or (not real_old and ek_new >= MAX_EK)):
        was = f" statt bisher {de(ek_old)} {currency}" if real_old else ""
        return keep_old("FEHLER", "EK_UNPLAUSIBEL",
                        f"EK aus der Herstellerliste {de(ek_new)} {currency}{was} (Zeile {source.source_row}, "
                        f"Wert in der Datei: {de(src.amount)} {src.currency}) ist unplausibel – falsche Spalte, "
                        f"EAN oder Tippfehler? Alter EK und VK bleiben. Bitte die Zeile in der Datei prüfen.")

    rule, rule_label, rule_error = ctx.pick_rule(base, source)
    row["rule_label"] = rule_label
    if rule_error:
        return keep_old("FEHLER", "FEHLER", rule_error)
    if rule is None:
        return keep_old("FEHLER", "FEHLER", "Keine Kalkulationsregel gewählt")
    calc = calculate(rule, [PriceInput(rule.start_price, ek_new, currency, None, src.discount_percent,
                                       src.transport_cost)], ctx.upd.quantity)
    row["trace"] = calc.trace
    if calc.status != "OK":
        return keep_old("FEHLER", "FEHLER", f"Kalkulation: {calc.error}")
    vk_new = calc.result
    check, why = recalc(rule, ek_new)
    if check is not None and check != vk_new:
        row["check_ok"] = False
        return keep_old("FEHLER", "FEHLER", f"Gegenrechnung abweichend: Regel {de(vk_new)}, "
                                            f"Gegenrechnung {de(check)} – bitte melden")
    row["check_ok"] = True if check is not None else None  # None = nicht nachrechenbar (nicht: Abweichung)
    if check is None:
        reasons.append("NICHT_GEGENGEPRUEFT")
        notes.append(why)
    row.update(calculated_amount=vk_new, final_ek=ek_new, final_vk=vk_new, decision="NEU")
    placeholder = ek_old is not None and ek_old <= PLACEHOLDER_EK
    if ek_old is not None and not placeholder:  # 0,01 -> 84,80 wäre +847.900 %: keine Änderung in % ausweisen
        row["difference"] = ek_new - ek_old
        row["difference_percent"] = _pct(ek_old, ek_new)
    if vk_old is not None:
        row["vk_difference"] = vk_new - vk_old
        row["vk_difference_percent"] = _pct(vk_old, vk_new)
    pct, vk_pct = row["difference_percent"], row["vk_difference_percent"]
    if pct is not None and abs(pct) >= ctx.threshold:
        reasons.append("EK_AENDERUNG")
        notes.append(f"EK {'+' if pct > 0 else ''}{de(pct, 1)} % (Prüfschwelle {de(ctx.threshold, 0)} %)")
    if ek_old == 0 and ek_new != 0:
        reasons.append("EK_AENDERUNG")
    if pct is not None and vk_pct is not None and abs(vk_pct - pct) >= ctx.threshold:
        reasons.append("VK_ABWEICHUNG")
        notes.append(f"EK {de(pct, 1)} %, VK {de(vk_pct, 1)} %")
    # Neuer EK selbst 0,01 (Hersteller führt Abverkauf mit 0,01): Faktor sagt nichts, alter VK bleibt möglich
    old_vk_plausible = vk_old is not None and (ek_new <= PLACEHOLDER_EK or vk_old <= ek_new * MAX_FACTOR)
    if vk_old is not None and not old_vk_plausible:
        reasons.append("VK_UNPLAUSIBEL")
        notes.append(f"Alter VK {de(vk_old)} ist mehr als 20 × EK {de(ek_new)} – nicht übernommen, "
                     f"kalkulierter VK {de(vk_new)} vorgeschlagen")
    if placeholder:
        # Preis vom Vorjahr fehlt oder Abverkaufsartikel: kann nur der Mensch unterscheiden.
        # Alter VK bleibt vorgeschlagen (wenn plausibel), „Zurücknehmen“ = kalkulierter VK.
        reasons.append("VORJAHR_FEHLT")
        if old_vk_plausible and vk_new != vk_old:
            notes.append(f"EK Vorjahr 0,01: kalkuliert wären {de(vk_new)} – alter VK {de(vk_old)} bleibt vorgeschlagen")
            row.update(final_vk=vk_old, decision="MANUELL", vk_difference=Decimal(0), vk_difference_percent=Decimal(0))
        else:
            notes.append(f"EK Vorjahr 0,01: VK neu kalkuliert ({de(vk_new)})")
    elif ("VK_ABWEICHUNG" in reasons and old_vk_plausible and vk_new < vk_old and vk_old >= ek_new
            and ek_old is not None and ek_new >= ek_old):
        # VK würde stark fallen, obwohl der EK nicht fällt: alter VK war ein Sonder-/Abverkaufspreis
        # (z. B. EK 0,01 / VK 93,00). Nie still senken – alter VK bleibt vorgeschlagen, „Zurücknehmen“ = kalkuliert.
        reasons.append("SONDERPREIS")
        notes.append(f"Kalkuliert wären {de(vk_new)} – alter VK {de(vk_old)} bleibt vorgeschlagen")
        row.update(final_vk=vk_old, decision="MANUELL", vk_difference=Decimal(0), vk_difference_percent=Decimal(0))
    if vk_new < ek_new:
        reasons.append("VK_UNTER_EK")
    if ek_new == 0 or vk_new == 0:
        reasons.append("PREIS_NULL")
    if ek_old is None:
        reasons.append("KEIN_ALTER_EK")
    if vk_old is None:
        reasons.append("KEIN_ALTER_VK")
    row["status"] = "PRUEFEN" if reasons else "OK"


def _ignore_zeros(db: Session) -> set:
    return set(db.scalars(select(Manufacturer.id).where(Manufacturer.ignore_leading_zeros.is_(True))))


def _number_key(manufacturer_id, normalized: str | None, ignore: set):
    """Gleiche Nummer wie im Abgleich: normalisiert, bei „führende Nullen ignorieren“ ohne führende Nullen."""
    if not normalized:
        return None
    return manufacturer_id, strip_zeros(normalized) if manufacturer_id in ignore else normalized


def _extra_key(extra: str | None) -> str | None:
    return normalize_article_number(extra) or None if extra else None


def _dup_key(manufacturer_id, normalized: str | None, ignore: set, extra: str | None = None):
    """Dublette = gleiche Nummer und gleiche Herstellerartikelnummer. Andere Herstellerartikelnummer (6212 / 6212A)
    = eigene Version des Artikels, keine Dublette."""
    key = _number_key(manufacturer_id, normalized, ignore)
    return None if key is None else (*key, _extra_key(extra))


def _version_base(sibling: Article, source: Article) -> Article:
    """Neue Version (andere Herstellerartikelnummer) eines Artikels unserer Liste: unsere Nummer, Bezeichnung und
    Kalk, aber ohne alte Preise. Wird nicht gespeichert."""
    return Article(article_number=sibling.article_number, article_number_normalized=sibling.article_number_normalized,
                   manufacturer_id=sibling.manufacturer_id, description=sibling.description, category=sibling.category,
                   unit=sibling.unit, calc_factor=sibling.calc_factor, extra_number=source.extra_number,
                   source_row=sibling.source_row, status="OK", prices=[])


def item_base(db: Session, item: PriceUpdateItem) -> Article:
    """Artikel unserer Liste zur Position (bei einer neuen Version: die Version ohne alte Preise)."""
    base = db.get(Article, item.base_article_id)
    if item.match_method == "NEUE_VERSION" and item.source_article_id:
        return _version_base(base, db.get(Article, item.source_article_id))
    return base


def base_duplicates(db: Session, list_id: int) -> dict[int, list[Article]]:
    """Mehrfach vorhandene Nummern in einer Liste: erste Zeile (Artikel-ID) -> alle Zeilen der Nummer, nach Zeile."""
    ignore = _ignore_zeros(db)
    groups = defaultdict(list)
    for r in db.execute(select(Article.id, Article.manufacturer_id, Article.article_number_normalized,
                               Article.source_row, Article.extra_number).where(Article.price_list_id == list_id)):
        key = _dup_key(r.manufacturer_id, r.article_number_normalized, ignore, r.extra_number)
        if key is not None:
            groups[key].append(r)
    multi = [sorted(g, key=lambda r: (r.source_row, r.id)) for g in groups.values() if len(g) > 1]
    if not multi:
        return {}
    arts = {a.id: a for a in db.scalars(select(Article).where(Article.id.in_([r.id for g in multi for r in g]))
                                        .options(selectinload(Article.prices)))}
    return {g[0].id: [arts[r.id] for r in g] for g in multi}


def _same_price(arts: list[Article], basis: str) -> bool:
    prices = [_price(a, basis) for a in arts]
    return None not in prices and len({(p.amount, p.currency) for p in prices}) == 1


def _drop_identical_duplicates(source: dict, basis: str, ignore: set = frozenset()) -> dict:
    """Doppelte Zeilen der Herstellerliste mit gleichem Preis (EK bzw. UVP) zählen einmal (kommt in echten Listen
    oft vor). Doppelte Nummern mit unterschiedlichem Preis bleiben doppelt: die Zeile wird im Abgleich von Hand
    gewählt."""
    groups = defaultdict(list)
    for a in source.values():
        key = _dup_key(a.manufacturer_id, a.article_number_normalized, ignore, a.extra_number)
        if key is not None:
            groups[key].append(a)
    drop = set()
    for arts in groups.values():
        if len(arts) > 1 and _same_price(arts, basis):
            drop |= {a.id for a in sorted(arts, key=lambda a: (a.source_row, a.id))[1:]}
    return {k: v for k, v in source.items() if k not in drop}


def _dup_candidate(a: Article, basis: str) -> dict:
    p = _price(a, basis)
    return {"new_id": a.id, "number": a.article_number, "description": a.description, "score": "100",
            "dublette": True, "row": a.source_row, "price": str(p.amount) if p else None,
            "currency": p.currency if p else None}


def run_update(db: Session, upd: PriceUpdate) -> dict:
    ctx = _Ctx(db, upd)

    def load(list_id):
        stmt = select(Article).where(Article.price_list_id == list_id).options(selectinload(Article.prices))
        return {a.id: a for a in db.scalars(stmt)}

    base, source = load(upd.base_price_list_id), load(upd.source_price_list_id)
    ignore = _ignore_zeros(db)
    source = _drop_identical_duplicates(source, ctx.basis, ignore)
    # Gleiche Nummer mehrfach in unserer Liste: nur die erste Zeile wird abgeglichen und steht in der neuen Liste
    later_rows = {a.id for group in ctx.base_dups.values() for a in group[1:]}
    base = {k: v for k, v in base.items() if k not in later_rows}
    mids = {a.manufacturer_id for a in base.values()}
    mid = upd.base_list.manufacturer_id or (mids.pop() if len(mids) == 1 else None)
    mfr = db.get(Manufacturer, mid) if mid else None
    # Versionen (gleiche Nummer, Herstellerartikelnummer 6212 / 6212A): über Nummer + Herstellerartikelnummer zuordnen
    pre_pairs, pre_cands, used = _match_versions(base, source, ignore, ctx.basis)
    result = match_articles(db, {k: v for k, v in base.items() if k not in pre_pairs and k not in pre_cands},
                            {k: v for k, v in source.items() if k not in used},
                            manufacturer_id=mid, prefix=mfr.code if mfr else None)
    pairs = {old: (new, method) for old, new, method, _ in result.pairs}
    pairs.update(pre_pairs)
    cand_for_old = defaultdict(list, pre_cands)
    for new_id, cands in result.unclear.items():
        reason = result.unclear_reason.get(new_id, "")
        if reason.startswith("Nummer mehrfach"):
            continue  # Dubletten: siehe unten
        for c in cands:
            n = source[new_id]
            cand_for_old[c.old_id].append({"new_id": n.id, "number": n.article_number,
                                           "description": n.description, "score": str(c.score)})
    # Nummer mehrfach in der Herstellerliste: gleicher Preis = erste Zeile, sonst Zeile von Hand wählen.
    # Mehrfach auch bei uns (nur über Kürzel/Nullen gleich): Fehler, bitte in der Excel-Datei bereinigen.
    dup_groups = defaultdict(list)
    for nid, cs in result.unclear.items():
        reason = result.unclear_reason.get(nid, "")
        if reason.startswith("Nummer mehrfach"):
            dup_groups[tuple(sorted(c.old_id for c in cs))].append((nid, reason.rsplit("Stufe ", 1)[-1]))
    duplicate_old = set()
    for olds, news in dup_groups.items():
        if len(olds) > 1:
            duplicate_old |= set(olds)
            continue
        arts = sorted((source[nid] for nid, _ in news), key=lambda a: (a.source_row, a.id))
        if _same_price(arts, ctx.basis):
            pairs[olds[0]] = (arts[0].id, news[0][1])
        else:
            cand_for_old[olds[0]] = [_dup_candidate(a, ctx.basis) for a in arts]

    versions = _new_versions(db, base, source, result.new_only, ignore)
    rows = []
    for a in sorted(base.values(), key=lambda a: (a.source_row, a.id)):
        new_id, method = pairs.get(a.id, (None, None))
        row = compute_item(ctx, a, source.get(new_id) if new_id else None, method, cand_for_old.get(a.id))
        if a.id in duplicate_old:
            row.update(status="FEHLER", reasons=["FEHLER"], needs_review=True, decision="ALT",
                       final_ek=round_ek(row["old_amount"]), final_vk=row["vk_old"],
                       note="Artikelnummer kommt in einer Liste mehrfach vor – bitte in der Excel-Datei bereinigen")
        rows.append({"update_id": upd.id, **row, "active": a.active})
        for s in versions.get(a.id, []):  # neue Version direkt hinter ihrem Artikel
            rows.append({"update_id": upd.id, **compute_item(ctx, _version_base(a, s), s, "NEUE_VERSION"),
                         "base_article_id": a.id, "active": True})
    db.execute(delete(PriceUpdateItem).where(PriceUpdateItem.update_id == upd.id))
    if rows:
        db.execute(insert(PriceUpdateItem), rows)
    upd.summary = summarize(rows, len(result.new_only) - sum(len(v) for v in versions.values()))
    return upd.summary


def _match_versions(base: dict, source: dict, ignore: set, basis: str):
    """Artikel mit Herstellerartikelnummer: gleiche Nummer + gleiche Herstellerartikelnummer gehören zusammen.
    Rückgabe: (Paare alt -> (neu, Methode), Zeilenauswahl bei Dubletten mit anderem Preis, benutzte Herstellerzeilen)."""
    by_key = defaultdict(list)
    for s in source.values():
        if s.extra_number:
            by_key[_dup_key(s.manufacturer_id, s.article_number_normalized, ignore, s.extra_number)].append(s)
    pairs, cands, used = {}, {}, set()
    for b in base.values():
        hits = by_key.get(_dup_key(b.manufacturer_id, b.article_number_normalized, ignore, b.extra_number)) \
            if b.extra_number else None
        if not hits:
            continue
        hits = sorted(hits, key=lambda a: (a.source_row, a.id))
        used |= {h.id for h in hits}
        if len(hits) == 1 or _same_price(hits, basis):
            pairs[b.id] = (hits[0].id, "HST_NR")
        else:
            cands[b.id] = [_dup_candidate(a, basis) for a in hits]
    return pairs, cands, used


def _new_versions(db: Session, base: dict, source: dict, new_only: list, ignore: set) -> dict[int, list[Article]]:
    """Nur beim Hersteller: gleiche Nummer wie ein Artikel unserer Liste, aber andere Herstellerartikelnummer
    (Hersteller mit Herstellerartikelnummer). Wird als eigene Position aufgenommen, hinter der letzten Zeile
    des Artikels. Gleiche Version mehrfach: erste Zeile."""
    flagged = set(db.scalars(select(Manufacturer.id).where(Manufacturer.has_extra_number.is_(True))))
    last_row = {}
    for b in sorted(base.values(), key=lambda a: (a.source_row, a.id)):
        if b.manufacturer_id in flagged:
            key = _number_key(b.manufacturer_id, b.article_number_normalized, ignore)
            if key is not None:
                last_row[key] = b
    out, seen = defaultdict(list), set()
    for s in sorted((source[i] for i in new_only), key=lambda a: (a.source_row, a.id)):
        key = _number_key(s.manufacturer_id, s.article_number_normalized, ignore)
        version = (key, _extra_key(s.extra_number))
        if s.extra_number and key in last_row and version not in seen:
            seen.add(version)
            out[last_row[key].id].append(s)
    return out


def summarize(rows: list, ignored: int) -> dict:
    counts = defaultdict(int)
    open_ = removed = inquiries = 0
    for r in rows:
        status = r["status"] if isinstance(r, dict) else r.status
        counts[status] += 1
        if (r.get("removed_at") if isinstance(r, dict) else r.removed_at):
            removed += 1
        elif (r.get("resolution") if isinstance(r, dict) else r.resolution) == "ANFRAGE":
            inquiries += 1
        needs = r["needs_review"] if isinstance(r, dict) else r.needs_review
        reviewed = r.get("reviewed_at") if isinstance(r, dict) else r.reviewed_at
        if needs and not reviewed:
            open_ += 1
    return {"artikel": len(rows), **{s: counts.get(s, 0) for s in STATUSES}, "offen": open_,
            "entfernt": removed, "anfrage": inquiries, "ignoriert_nur_beim_hersteller": ignored}


def refresh_summary(db: Session, upd: PriceUpdate) -> None:
    items = db.scalars(select(PriceUpdateItem).where(PriceUpdateItem.update_id == upd.id)).all()
    upd.summary = summarize(items, (upd.summary or {}).get("ignoriert_nur_beim_hersteller", 0))


# ---------- Prüfaktionen ----------

def accept(db: Session, item: PriceUpdateItem, user_id: int, manual_vk: Decimal | None = None) -> None:
    """Position als geprüft bestätigen. Optional VK von Hand setzen."""
    if manual_vk is not None:
        if manual_vk < 0:
            raise ValueError("VK darf nicht negativ sein")
        if item.status == "FEHLER":
            raise ValueError("Bei Fehlern bleibt der alte Preis")
        ek = item.final_ek
        vk = manual_vk.quantize(CENT, rounding=ROUND_HALF_UP)
        if ek is not None and vk < ek:
            raise ValueError(f"VK {vk} liegt unter dem EK {ek}")
        item.final_vk, item.decision = vk, "MANUELL"
        item.factor = vk_factor(ek, vk)
    item.reviewed_by, item.reviewed_at = user_id, utcnow()


def undo_review(item: PriceUpdateItem) -> None:
    """Prüfung zurücknehmen; eine entfernte Position kommt wieder in die neue Preisliste."""
    if item.removed_at:
        item.removed_by = item.removed_at = None
    item.reviewed_by = item.reviewed_at = None
    if item.resolution:
        if item.resolution == "INAKTIV":
            item.active = True
        item.resolution = item.resolution_note = None
        _set_prices(item, item.old_amount, item.vk_old, "ALT")
        return
    if item.decision == "MANUELL":
        item.final_vk = item.calculated_amount if item.calculated_amount is not None else item.vk_old
        item.decision = "NEU" if item.calculated_amount is not None else "ALT"
        item.factor = vk_factor(item.final_ek, item.final_vk)


def _set_prices(item: PriceUpdateItem, ek: Decimal | None, vk: Decimal | None, decision: str) -> None:
    """Endgültige Preise samt Änderung zum Vorjahr und Faktor setzen (EK 0,01 = kein Vorjahrespreis: ohne Änderung)."""
    ek = round_ek(ek)
    item.final_ek, item.final_vk, item.decision = ek, vk, decision
    real = ek is not None and item.old_amount is not None and item.old_amount > PLACEHOLDER_EK
    item.difference = ek - round_ek(item.old_amount) if real else None
    item.difference_percent = _pct(round_ek(item.old_amount), ek) if real else None
    has_vk = vk is not None and bool(item.vk_old)
    item.vk_difference = vk - item.vk_old if has_vk else None
    item.vk_difference_percent = _pct(item.vk_old, vk) if has_vk else None
    item.factor = vk_factor(ek, vk)


def _vk_for(db: Session, upd: PriceUpdate, item: PriceUpdateItem, ek: Decimal) -> tuple[Decimal, str]:
    """VK zu einem von Hand eingetragenen EK, mit derselben Regel und Gegenrechnung wie im Abgleich."""
    hint = " – bitte auch den VK eintragen"
    ctx = _Ctx(db, upd)
    rule, label, error = ctx.pick_rule(item_base(db, item), None)
    if error or rule is None:
        raise ValueError((error or "Keine Kalkulationsregel gewählt") + hint)
    calc = calculate(rule, [PriceInput(rule.start_price, ek, item.currency or "EUR", None, None, None)], upd.quantity)
    if calc.status != "OK":
        raise ValueError(f"VK lässt sich nicht berechnen: {calc.error}{hint}")
    check, _ = recalc(rule, ek)
    if check is not None and check != calc.result:
        raise ValueError(f"Gegenrechnung abweichend ({de(calc.result)} / {de(check)}){hint}")
    return calc.result, label


def resolve(db: Session, upd: PriceUpdate, item: PriceUpdateItem, kind: str, user_id: int,
            ek: Decimal | None = None, vk: Decimal | None = None) -> None:
    """Position ohne eindeutigen Herstellerpreis lösen. Gilt nur für diesen Abgleich, es wird keine
    Zuordnungsentscheidung gespeichert. „Zurücknehmen“ stellt den Stand davor wieder her."""
    if kind not in RESOLUTION_LABELS:
        raise ValueError("Bitte eine Lösung wählen")
    if item.status not in RESOLVABLE or item.reviewed_at:
        raise ValueError("Position ist schon geklärt – erst zurücknehmen")
    note = None
    if kind in ("PREIS", "SONDERPREIS"):
        if ek is None:
            raise ValueError("Bitte den EK eintragen")
        if kind == "SONDERPREIS" and vk is None:
            raise ValueError("Beim Sonderpreis bitte EK und VK eintragen")
        ek = ek.quantize(CENT, rounding=ROUND_HALF_UP)
        if ek <= 0:
            raise ValueError("EK muss größer als 0 sein")
        if vk is None:
            vk, label = _vk_for(db, upd, item, ek)
            note = f"EK von Hand, VK gerechnet ({label})"
        else:
            vk = vk.quantize(CENT, rounding=ROUND_HALF_UP)
            note = "EK und VK von Hand"
        if vk < ek:
            raise ValueError(f"VK {de(vk)} liegt unter dem EK {de(ek)}")
        _set_prices(item, ek, vk, "MANUELL")
    elif kind == "ANFRAGE" and not item.article_number:
        raise ValueError("Artikel ohne Artikelnummer kann nicht angefragt werden")
    elif kind == "INAKTIV":
        item.active = False
    item.resolution, item.resolution_note = kind, note
    item.reviewed_by, item.reviewed_at = user_id, utcnow()


def remove_items(items: list[PriceUpdateItem], user_id: int) -> list[PriceUpdateItem]:
    """Positionen aus unserer Liste entfernen: kommen nicht in die neue Preisliste, gelten als geprüft.
    Bleiben im Abgleich gespeichert (Reiter „Entfernt“, Blatt „Entfernt“ in der Excel-Liste)."""
    done = []
    for item in items:
        if item.removed_at:
            continue
        now = utcnow()
        item.removed_by, item.removed_at = user_id, now
        item.reviewed_by, item.reviewed_at = user_id, now
        done.append(item)
    return done


def accept_selected(db: Session, items: list[PriceUpdateItem], user_id: int) -> tuple[list[PriceUpdateItem], int]:
    """Ausgewählte offene Positionen bestätigen (angezeigter Vorschlag bzw. alter Preis).
    Unklare Zuordnungen werden übersprungen: dort muss erst ein Treffer gewählt werden."""
    done, skipped = [], 0
    for item in items:
        if not item.needs_review or item.reviewed_at or item.removed_at:
            continue
        if item.status == "NICHT_EINDEUTIG":
            skipped += 1
            continue
        accept(db, item, user_id)
        done.append(item)
    return done, skipped


def choose_candidate(db: Session, upd: PriceUpdate, item: PriceUpdateItem, new_id: int | None, user_id: int) -> None:
    """Unklare Zuordnung auflösen: Kandidat übernehmen oder 'kein Treffer'. Entscheidung wird gespeichert."""
    if item.status != "NICHT_EINDEUTIG" or not item.candidates:
        raise ValueError("Für diese Position gibt es nichts zuzuordnen")
    ids = [c["new_id"] for c in item.candidates]
    if new_id is not None and new_id not in ids:
        raise ValueError("Kandidat gehört nicht zu dieser Position")
    if new_id is not None and db.scalar(select(PriceUpdateItem.id).where(
            PriceUpdateItem.update_id == upd.id, PriceUpdateItem.source_article_id == new_id,
            PriceUpdateItem.id != item.id)):
        raise ValueError("Dieser Herstellerartikel ist bereits einem anderen Artikel zugeordnet")
    base = db.get(Article, item.base_article_id)
    dup = any(c.get("dublette") for c in item.candidates)
    if not dup:  # Dubletten haben dieselbe Nummer: keine Zuordnungsentscheidung für künftige Abgleiche speichern
        for cid in ids:
            _decide(db, base, db.get(Article, cid), "MATCH" if cid == new_id else "NO_MATCH", user_id)
    ctx = _Ctx(db, upd)
    source = db.get(Article, new_id) if new_id else None
    row = compute_item(ctx, base, source, ("ZEILE_GEWAEHLT" if dup else "BESTAETIGT") if source else None)
    for k, v in row.items():
        setattr(item, k, v)
    item.reviewed_by = item.reviewed_at = item.resolution = item.resolution_note = None
    if item.needs_review and source is None:
        # 'kein Treffer' ist selbst die Prüfentscheidung: alter EK/VK bleibt
        item.reviewed_by, item.reviewed_at = user_id, utcnow()


def _decide(db: Session, base: Article, cand: Article, decision: str, user_id: int) -> None:
    """Zuordnungsentscheidung speichern; gilt auch in künftigen Abgleichen und Vergleichen."""
    key = dict(manufacturer_id=base.manufacturer_id, old_number_normalized=base.article_number_normalized,
               new_number_normalized=cand.article_number_normalized)
    existing = db.scalar(select(MatchDecision).filter_by(**key))
    if existing:
        existing.decision, existing.decided_by, existing.decided_at = decision, user_id, utcnow()
    else:
        db.add(MatchDecision(**key, decision=decision, decided_by=user_id))


def decide_ai_hint(db: Session, upd: PriceUpdate, item: PriceUpdateItem, accept_it: bool, user_id: int) -> None:
    """KI-Einschätzung übernehmen (Artikel neu berechnen) oder ablehnen. Nie automatisch."""
    hint = item.ai_hint or {}
    if item.reviewed_at or item.status not in ("NICHT_IN_HERSTELLERLISTE", "NICHT_EINDEUTIG"):
        raise ValueError("Für diese Position gibt es keine offene KI-Einschätzung")
    if hint.get("status") != "TREFFER" or not hint.get("new_id"):
        raise ValueError("Die KI hat hier keinen Treffer vorgeschlagen")
    base = db.get(Article, item.base_article_id)
    cand = db.get(Article, hint["new_id"])
    if cand is None or cand.price_list_id != upd.source_price_list_id:
        raise ValueError("Vorgeschlagener Artikel gehört nicht zur Herstellerliste")
    if not accept_it:
        _decide(db, base, cand, "NO_MATCH", user_id)
        item.ai_hint = {**hint, "status": "ABGELEHNT"}
        return
    if db.scalar(select(PriceUpdateItem.id).where(PriceUpdateItem.update_id == upd.id,
                                                  PriceUpdateItem.source_article_id == cand.id,
                                                  PriceUpdateItem.id != item.id)):
        raise ValueError("Dieser Herstellerartikel ist bereits einem anderen Artikel zugeordnet")
    _decide(db, base, cand, "MATCH", user_id)
    row = compute_item(_Ctx(db, upd), base, cand, "BESTAETIGT")
    for k, v in row.items():
        setattr(item, k, v)
    item.ai_hint = {**hint, "status": "UEBERNOMMEN"}
    item.reviewed_by = item.reviewed_at = None


def bulk_accept(db: Session, upd: PriceUpdate, user_id: int, status: str | None, reason: str | None) -> int:
    """Alle offenen Positionen eines Filters bestätigen (ohne manuelle Änderungen).
    Unklare Zuordnungen und Fehler nie: die müssen einzeln entschieden werden."""
    stmt = select(PriceUpdateItem).where(PriceUpdateItem.update_id == upd.id,
                                         PriceUpdateItem.needs_review.is_(True),
                                         PriceUpdateItem.reviewed_at.is_(None),
                                         PriceUpdateItem.status.not_in(("NICHT_EINDEUTIG", "FEHLER")))
    if status:
        stmt = stmt.where(PriceUpdateItem.status == status)
    n = 0
    for item in db.scalars(stmt):
        if reason and reason not in (item.reasons or []):
            continue
        accept(db, item, user_id)
        n += 1
    return n


def manufacturer_settings(m: Manufacturer | None) -> dict:
    return {"basis": (m.list_basis if m else "EK") or "EK", "discount": m.dealer_discount if m else None,
            "threshold": m.review_threshold if m and m.review_threshold is not None else DEFAULT_THRESHOLD,
            "currency": (m.list_currency if m else "EUR") or "EUR", "rate": m.exchange_rate if m else None}


def adopt_as_current(db: Session, upd: PriceUpdate, user_id: int) -> PriceList:
    """Geprüftes Ergebnis als neue aktuelle Liste (unsere EK/VK-Liste) speichern."""
    if upd.adopted_list_id:
        raise ValueError("Dieser Abgleich wurde bereits als aktuelle Liste übernommen")
    refresh_summary(db, upd)
    if upd.summary.get("offen"):
        raise ValueError(f"Noch {upd.summary['offen']} Positionen ungeprüft")
    base = upd.base_list
    stem = base.name.split(" – Stand ")[0]
    # Die neue Liste gehört dem Besitzer des Abgleichs, auch wenn ein Administrator übernimmt –
    # sonst findet der Benutzer seine aktuelle Liste nicht und gleicht künftig gegen die alte ab.
    pl = PriceList(name=f"{stem} – Stand {utcnow():%d.%m.%Y}"[:255], source_file=f"Jahresabgleich #{upd.id}",
                   stored_file=base.stored_file, file_sha256=base.file_sha256, manufacturer_id=base.manufacturer_id,
                   currency=base.currency, status="IMPORTIERT", kind="UNSERE", uploaded_by=upd.created_by,
                   valid_from=upd.valid_from,
                   imported_at=utcnow(),
                   summary={"aus_abgleich": upd.id, "basis_liste": base.id, "herstellerliste": upd.source_price_list_id,
                            "articles": 0, "messages": {}})
    db.add(pl)
    db.flush()
    items = db.scalars(select(PriceUpdateItem).where(PriceUpdateItem.update_id == upd.id)
                       .order_by(PriceUpdateItem.id)).all()
    removed = []
    for item in items:
        if item.removed_at:  # aus unserer Liste entfernt: nicht übernehmen, nur vermerken
            removed.append({"nr": item.article_number, "hst_nr": item.extra_number, "bezeichnung": item.description,
                            "ek": str(item.old_amount) if item.old_amount is not None else None,
                            "vk": str(item.vk_old) if item.vk_old is not None else None})
            continue
        old = db.get(Article, item.base_article_id)
        art = Article(price_list_id=pl.id, source_row=old.source_row, article_number=old.article_number,
                      article_number_normalized=old.article_number_normalized, manufacturer_id=old.manufacturer_id,
                      manufacturer_raw=old.manufacturer_raw, description=old.description, category=old.category,
                      unit=old.unit, status=old.status, calc_factor=old.calc_factor,
                      extra_number=item.extra_number, active=item.active)
        db.add(art)
        db.flush()
        cur = item.currency or "EUR"
        for ptype, amount in (("EK", item.final_ek), ("LISTE", item.final_vk)):
            if amount is not None:
                db.add(ArticlePrice(article_id=art.id, price_type=ptype, amount=amount, currency=cur))
    # Artikel, die nach dem Start des Abgleichs über „Neue Artikel“ in unsere Liste kamen, gehen nicht verloren:
    # sie werden mit ihren Preisen unverändert übernommen.
    covered = {item.base_article_id for item in items}
    covered |= {a.id for group in base_duplicates(db, base.id).values() for a in group[1:]}  # doppelte Zeilen
    later = db.scalars(select(Article).where(Article.price_list_id == base.id, Article.id.not_in(covered))
                       .options(selectinload(Article.prices)).order_by(Article.source_row, Article.id)).all()
    for old in later:
        art = Article(price_list_id=pl.id, source_row=old.source_row, article_number=old.article_number,
                      article_number_normalized=old.article_number_normalized, manufacturer_id=old.manufacturer_id,
                      manufacturer_raw=old.manufacturer_raw, description=old.description, category=old.category,
                      unit=old.unit, status=old.status, calc_factor=old.calc_factor,
                      extra_number=old.extra_number, active=old.active)
        db.add(art)
        db.flush()
        for p in old.prices:
            db.add(ArticlePrice(article_id=art.id, price_type=p.price_type, amount=p.amount, currency=p.currency,
                                min_quantity=p.min_quantity, discount_percent=p.discount_percent,
                                transport_cost=p.transport_cost, valid_from=p.valid_from))
    pl.summary = {**pl.summary, "articles": len(items) - len(removed) + len(later),
                  "nachtraeglich_aufgenommen": len(later), "entfernt": len(removed), "entfernte_artikel": removed}
    upd.adopted_list_id = pl.id
    db.flush()
    return pl



# ---------- Ausnahmen für einzelne Artikel ----------

def rule_for_factor(db: Session, m: Manufacturer, factor: Decimal, user) -> Rule:
    """Regel 'EK × Faktor' für den Hersteller (gleiche Rundung wie die Standardregel), vorhandene wiederverwenden."""
    from backend.services.rules import create_rule

    rounding = {"mode": "HALF_UP", "places": 2, "timing": "STEP"}
    vk_rounding = []  # VK-Rundung der Standardregel (z. B. 10 Cent aufrunden) gilt auch für die Ausnahme
    std = db.get(Rule, m.default_rule_id) if m.default_rule_id else None
    if std and not std.deleted:
        rv = db.scalar(select(RuleVersion).where(RuleVersion.rule_id == std.id,
                                                 RuleVersion.version == std.current_version))
        rounding = rv.definition.get("rounding", rounding)
        std_steps = rv.definition.get("steps", [])
        if std_steps and std_steps[0].get("type") == "multiply":
            vk_rounding = [s for s in std_steps[1:] if s.get("type") in ("round", "round_ending")]
    steps = [{"type": "multiply", "factor": str(factor)}] + vk_rounding
    name = f"{m.name} × {de(factor, 0)}"
    existing = db.scalar(select(Rule).where(Rule.name == name, Rule.manufacturer_id == m.id,
                                            Rule.deleted.is_(False)))
    if existing:
        rv = db.scalar(select(RuleVersion).where(RuleVersion.rule_id == existing.id,
                                                 RuleVersion.version == existing.current_version))
        old = rv.definition.get("steps", [])
        if old and old[0].get("type") == "multiply" and Decimal(str(old[0]["factor"])) == factor:
            norm = lambda d: RuleDefinition.model_validate(d).model_dump(mode="json")["steps"][1:]  # noqa: E731
            if norm(rv.definition) == norm({**rv.definition, "steps": steps}):
                return existing
            # Rundung des Standards hat sich geändert: neue Version mit gleicher Rundung
            from backend.services.rules import new_version
            defn = RuleDefinition.model_validate({**rv.definition, "steps": steps})
            new_version(db, existing, existing.name, m.id, defn, user, "VK-Rundung wie Standardregel")
            return existing
        raise ValueError(f"Regel „{name}“ existiert, rechnet aber nicht nur EK × {de(factor, 0)} – bitte Regel wählen")
    defn = RuleDefinition.model_validate({"start_price": "EK", "rounding": rounding, "steps": steps})
    return create_rule(db, name, m.id, defn, user, "automatisch für Artikel-Ausnahmen angelegt", owner_id=m.owner_id)


def set_article_rule(db: Session, upd: PriceUpdate, items: list[PriceUpdateItem], rule: Rule | None) -> list[str]:
    """Artikel-Ausnahme setzen (rule) bzw. entfernen (None), dauerhaft beim Hersteller, und Positionen neu rechnen."""
    changed = []
    for item in items:
        if not item.article_number or item.manufacturer_id is None:
            continue
        norm = normalize_article_number(item.article_number)
        ex = db.scalar(select(RuleException).where(RuleException.manufacturer_id == item.manufacturer_id,
                                                   RuleException.match_type == "ARTIKEL",
                                                   RuleException.value_normalized == norm))
        if rule is None:
            if ex:
                db.delete(ex)
                changed.append(item.article_number)
        elif ex:
            ex.rule_id = rule.id
            changed.append(item.article_number)
        else:
            db.add(RuleException(manufacturer_id=item.manufacturer_id, match_type="ARTIKEL",
                                 value=item.article_number, value_normalized=norm, rule_id=rule.id,
                                 note="im Jahresabgleich ausgewählt"))
            changed.append(item.article_number)
    db.flush()
    # Momentaufnahme im Abgleich erneuern: Artikel-Ausnahmen aller Hersteller dieses Abgleichs neu einlesen
    mids = set(db.scalars(select(PriceUpdateItem.manufacturer_id).distinct()
                          .where(PriceUpdateItem.update_id == upd.id, PriceUpdateItem.manufacturer_id.is_not(None))))
    upd.exceptions = [ex for ex in upd.exceptions or [] if ex["typ"] != "ARTIKEL"] + [
        ex for mid in sorted(mids) for ex in snapshot_exceptions(db, mid) if ex["typ"] == "ARTIKEL"]
    ctx = _Ctx(db, upd)
    for item in items:
        if item.source_article_id is None or item.status == "NICHT_EINDEUTIG" or item.removed_at:
            continue  # ohne Herstellerpreis nichts neu zu rechnen; Ausnahme gilt ab dem nächsten Abgleich
        base = item_base(db, item)
        source = db.get(Article, item.source_article_id)
        row = compute_item(ctx, base, source, item.match_method)
        for k, v in row.items():
            setattr(item, k, v)
        item.reviewed_by = item.reviewed_at = item.resolution = item.resolution_note = None
    return changed
