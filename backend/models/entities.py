"""Datenbankmodell Gruppe A. Regeln, Vergleiche und Jobs folgen in Gruppe B/C per Migration."""

from datetime import datetime, timezone
from decimal import Decimal

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

from backend.database.types import DecimalText


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


class Base(DeclarativeBase):
    pass


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True)
    username: Mapped[str] = mapped_column(String(64), unique=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    role: Mapped[str] = mapped_column(String(16))  # admin | benutzer | marketing
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    failed_logins: Mapped[int] = mapped_column(Integer, default=0)
    locked_until: Mapped[datetime | None] = mapped_column(DateTime)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    last_login: Mapped[datetime | None] = mapped_column(DateTime)


class UserSession(Base):
    __tablename__ = "sessions"

    # SHA-256 des Cookie-Werts; der Klartext liegt nur im Browser.
    id_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    csrf_token: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    last_seen: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    ip: Mapped[str | None] = mapped_column(String(64))

    user: Mapped[User] = relationship()


class Manufacturer(Base):
    __tablename__ = "manufacturers"
    # Jeder Benutzer hat eigene Hersteller: Name und Kürzel sind pro Besitzer eindeutig
    __table_args__ = (UniqueConstraint("owner_id", "code", name="uq_manufacturers_owner_code"),
                      UniqueConstraint("owner_id", "name", name="uq_manufacturers_owner_name"))

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", name="fk_manufacturers_owner"), index=True)
    name: Mapped[str] = mapped_column(String(200))
    aliases: Mapped[list] = mapped_column(JSON, default=list)
    # F2: führende Nullen bei rein numerischen Nummern ignorieren ("00123" == "123")
    ignore_leading_zeros: Mapped[bool] = mapped_column(Boolean, default=True, server_default="1")
    # Festes Kürzel (z. B. RT), wird in Anzeige und Export vor die Artikelnummer gesetzt
    code: Mapped[str | None] = mapped_column(String(10))
    # Herstellerliste hat zusätzlich eine Herstellerartikelnummer (4–5 Ziffern, ggf. 1–2 Buchstaben):
    # Spalte wird beim Import automatisch gesucht, steht in der neuen Preisliste als Spalte und vor der Bezeichnung
    has_extra_number: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    # Was liefert die Herstellerliste: EK direkt oder UVP (dann EK = UVP - Händlerrabatt)
    list_basis: Mapped[str] = mapped_column(String(5), default="EK", server_default="EK")
    dealer_discount: Mapped[object | None] = mapped_column(DecimalText)
    # Ab dieser EK-Änderung (in %, Betrag) muss ein Artikel geprüft werden
    review_threshold: Mapped[object] = mapped_column(DecimalText, default=Decimal(5), server_default="5")
    # Währung der Herstellerliste und Umrechnung: 1 Einheit list_currency = exchange_rate EUR (z. B. SEK 0,095)
    list_currency: Mapped[str] = mapped_column(String(3), default="EUR", server_default="EUR")
    exchange_rate: Mapped[object | None] = mapped_column(DecimalText)
    # Voreingestellte Kalkulationsregel (nur Vorauswahl)
    default_rule_id: Mapped[int | None] = mapped_column(ForeignKey("rules.id", use_alter=True,
                                                                   name="fk_manufacturers_default_rule"))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    def display_number(self, number: str | None) -> str | None:
        return f"{self.code}{number}" if number and self.code else number


class RuleException(Base):
    """Abweichende Kalkulationsregel für eine Serie (Kategorie) oder einen Nummernanfang eines Herstellers."""

    __tablename__ = "rule_exceptions"
    __table_args__ = (UniqueConstraint("manufacturer_id", "match_type", "value_normalized",
                                       name="uq_rule_exceptions_match"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    manufacturer_id: Mapped[int] = mapped_column(ForeignKey("manufacturers.id", ondelete="CASCADE"), index=True)
    match_type: Mapped[str] = mapped_column(String(10))  # SERIE | PREFIX
    value: Mapped[str] = mapped_column(String(200))
    value_normalized: Mapped[str] = mapped_column(String(200))
    rule_id: Mapped[int] = mapped_column(ForeignKey("rules.id"))
    note: Mapped[str | None] = mapped_column(String(200))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    rule: Mapped["Rule"] = relationship()


class PriceList(Base):
    """Ein Import (Importhistorie). Status: ENTWURF -> IMPORTIERT | FEHLGESCHLAGEN."""

    __tablename__ = "price_lists"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(255))
    source_file: Mapped[str] = mapped_column(String(255))
    stored_file: Mapped[str] = mapped_column(String(255))
    file_sha256: Mapped[str] = mapped_column(String(64), index=True)
    sheet: Mapped[str | None] = mapped_column(String(255))
    header_row: Mapped[int | None] = mapped_column(Integer)
    column_mapping: Mapped[dict | None] = mapped_column(JSON)
    manufacturer_id: Mapped[int | None] = mapped_column(ForeignKey("manufacturers.id"))
    currency: Mapped[str | None] = mapped_column(String(3))
    decimal_separator: Mapped[str | None] = mapped_column(String(1))
    valid_from: Mapped[str | None] = mapped_column(String(10))
    status: Mapped[str] = mapped_column(String(20), default="ENTWURF")
    # UNSERE = unsere EK/VK-Liste, HERSTELLER = neue Liste des Herstellers (None bei Altbestand)
    kind: Mapped[str | None] = mapped_column(String(12))
    summary: Mapped[dict | None] = mapped_column(JSON)
    uploaded_by: Mapped[int] = mapped_column(ForeignKey("users.id"))
    uploaded_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    imported_at: Mapped[datetime | None] = mapped_column(DateTime)

    manufacturer: Mapped[Manufacturer | None] = relationship()


class Article(Base):
    __tablename__ = "articles"
    __table_args__ = (
        Index("ix_articles_lookup", "price_list_id", "manufacturer_id", "article_number_normalized"),
        Index("ix_articles_status", "price_list_id", "status"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    price_list_id: Mapped[int] = mapped_column(ForeignKey("price_lists.id", ondelete="CASCADE"))
    source_row: Mapped[int] = mapped_column(Integer)
    article_number: Mapped[str | None] = mapped_column(String(100))
    article_number_normalized: Mapped[str | None] = mapped_column(String(100))
    manufacturer_id: Mapped[int | None] = mapped_column(ForeignKey("manufacturers.id"))
    manufacturer_raw: Mapped[str | None] = mapped_column(String(200))
    description: Mapped[str | None] = mapped_column(Text)
    category: Mapped[str | None] = mapped_column(String(200))
    unit: Mapped[str | None] = mapped_column(String(50))
    status: Mapped[str] = mapped_column(String(10))  # OK | WARNUNG | UNKLAR | FEHLER
    calc_factor: Mapped[object | None] = mapped_column(DecimalText)  # „Kalk“ aus unserer Liste: VK = EK × Faktor
    extra_number: Mapped[str | None] = mapped_column(String(50))  # Herstellerartikelnummer (Zusatz zur Artikelnummer)
    active: Mapped[bool] = mapped_column(Boolean, default=True, server_default="1")  # im Abgleich gesetzt (0/1)

    prices: Mapped[list["ArticlePrice"]] = relationship(back_populates="article")


class ArticlePrice(Base):
    __tablename__ = "article_prices"

    id: Mapped[int] = mapped_column(primary_key=True)
    article_id: Mapped[int] = mapped_column(ForeignKey("articles.id", ondelete="CASCADE"), index=True)
    price_type: Mapped[str] = mapped_column(String(10))  # EK | LISTE | UVP
    amount: Mapped[object] = mapped_column(DecimalText)
    currency: Mapped[str] = mapped_column(String(3))
    min_quantity: Mapped[object | None] = mapped_column(DecimalText)
    discount_percent: Mapped[object | None] = mapped_column(DecimalText)
    transport_cost: Mapped[object | None] = mapped_column(DecimalText)
    valid_from: Mapped[str | None] = mapped_column(String(10))

    article: Mapped[Article] = relationship(back_populates="prices")


class ImportMessage(Base):
    __tablename__ = "import_messages"
    __table_args__ = (Index("ix_import_messages_list", "price_list_id", "level"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    price_list_id: Mapped[int] = mapped_column(ForeignKey("price_lists.id", ondelete="CASCADE"))
    source_row: Mapped[int | None] = mapped_column(Integer)
    column: Mapped[str | None] = mapped_column(String(100))
    level: Mapped[str] = mapped_column(String(10))  # FEHLER | WARNUNG | UNKLAR
    code: Mapped[str] = mapped_column(String(50))
    text: Mapped[str] = mapped_column(Text)


class Setting(Base):
    __tablename__ = "settings"

    key: Mapped[str] = mapped_column(String(100), primary_key=True)
    value: Mapped[dict] = mapped_column(JSON)


class AuditLog(Base):
    __tablename__ = "audit_log"

    id: Mapped[int] = mapped_column(primary_key=True)
    timestamp: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    username: Mapped[str | None] = mapped_column(String(64))
    action: Mapped[str] = mapped_column(String(50))
    entity: Mapped[str | None] = mapped_column(String(50))
    entity_id: Mapped[str | None] = mapped_column(String(50))
    details: Mapped[dict | None] = mapped_column(JSON)
    ip: Mapped[str | None] = mapped_column(String(64))


class Rule(Base):
    __tablename__ = "rules"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    owner_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", name="fk_rules_owner"), index=True)
    manufacturer_id: Mapped[int | None] = mapped_column(ForeignKey("manufacturers.id"))
    current_version: Mapped[int] = mapped_column(Integer, default=1)
    deleted: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    manufacturer: Mapped[Manufacturer | None] = relationship(foreign_keys=[manufacturer_id])
    versions: Mapped[list["RuleVersion"]] = relationship(order_by="RuleVersion.version")


class RuleVersion(Base):
    """Unveränderlich: UPDATE und DELETE werden per DB-Trigger verhindert."""

    __tablename__ = "rule_versions"
    __table_args__ = (UniqueConstraint("rule_id", "version"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    rule_id: Mapped[int] = mapped_column(ForeignKey("rules.id"))
    version: Mapped[int] = mapped_column(Integer)
    definition: Mapped[dict] = mapped_column(JSON)
    comment: Mapped[str | None] = mapped_column(String(500))
    created_by: Mapped[int] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class CalculationRun(Base):
    __tablename__ = "calculation_runs"

    id: Mapped[int] = mapped_column(primary_key=True)
    price_list_id: Mapped[int] = mapped_column(ForeignKey("price_lists.id", ondelete="CASCADE"))
    rule_version_id: Mapped[int] = mapped_column(ForeignKey("rule_versions.id"))
    quantity: Mapped[object] = mapped_column(DecimalText)
    summary: Mapped[dict | None] = mapped_column(JSON)
    created_by: Mapped[int] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    rule_version: Mapped[RuleVersion] = relationship()


class CalculationResult(Base):
    __tablename__ = "calculation_results"
    __table_args__ = (Index("ix_calc_results_run", "run_id", "status"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    run_id: Mapped[int] = mapped_column(ForeignKey("calculation_runs.id", ondelete="CASCADE"))
    article_id: Mapped[int] = mapped_column(ForeignKey("articles.id", ondelete="CASCADE"))
    status: Mapped[str] = mapped_column(String(10))
    start_amount: Mapped[object | None] = mapped_column(DecimalText)
    result_amount: Mapped[object | None] = mapped_column(DecimalText)
    currency: Mapped[str | None] = mapped_column(String(3))
    trace: Mapped[list] = mapped_column(JSON)
    error: Mapped[str | None] = mapped_column(Text)

    article: Mapped[Article] = relationship()


class Comparison(Base):
    __tablename__ = "comparisons"

    id: Mapped[int] = mapped_column(primary_key=True)
    old_price_list_id: Mapped[int] = mapped_column(ForeignKey("price_lists.id", ondelete="CASCADE"))
    new_price_list_id: Mapped[int] = mapped_column(ForeignKey("price_lists.id", ondelete="CASCADE"))
    manufacturer_id: Mapped[int | None] = mapped_column(ForeignKey("manufacturers.id"))
    price_type: Mapped[str] = mapped_column(String(10))  # LISTE | EK | UVP | KALKULIERT
    rule_version_id: Mapped[int | None] = mapped_column(ForeignKey("rule_versions.id"))
    quantity: Mapped[object] = mapped_column(DecimalText)
    summary: Mapped[dict | None] = mapped_column(JSON)
    created_by: Mapped[int] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime | None] = mapped_column(DateTime)

    old_list: Mapped[PriceList] = relationship(foreign_keys=[old_price_list_id])
    new_list: Mapped[PriceList] = relationship(foreign_keys=[new_price_list_id])
    manufacturer: Mapped[Manufacturer | None] = relationship()
    rule_version: Mapped[RuleVersion | None] = relationship()


class ComparisonItem(Base):
    __tablename__ = "comparison_items"
    __table_args__ = (
        Index("ix_comparison_items_status", "comparison_id", "status"),
        Index("ix_comparison_items_new", "comparison_id", "new_article_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    comparison_id: Mapped[int] = mapped_column(ForeignKey("comparisons.id", ondelete="CASCADE"))
    old_article_id: Mapped[int | None] = mapped_column(ForeignKey("articles.id", ondelete="CASCADE"))
    new_article_id: Mapped[int | None] = mapped_column(ForeignKey("articles.id", ondelete="CASCADE"))
    manufacturer_id: Mapped[int | None] = mapped_column(ForeignKey("manufacturers.id"))
    article_number: Mapped[str | None] = mapped_column(String(100))
    description: Mapped[str | None] = mapped_column(Text)
    category: Mapped[str | None] = mapped_column(String(200))
    min_quantity: Mapped[object | None] = mapped_column(DecimalText)
    status: Mapped[str] = mapped_column(String(25))
    old_amount: Mapped[object | None] = mapped_column(DecimalText)
    new_amount: Mapped[object | None] = mapped_column(DecimalText)
    currency: Mapped[str | None] = mapped_column(String(3))
    difference: Mapped[object | None] = mapped_column(DecimalText)
    difference_percent: Mapped[object | None] = mapped_column(DecimalText)
    match_method: Mapped[str | None] = mapped_column(String(20))
    confidence: Mapped[object | None] = mapped_column(DecimalText)
    changed_fields: Mapped[list | None] = mapped_column(JSON)
    candidates: Mapped[list | None] = mapped_column(JSON)
    note: Mapped[str | None] = mapped_column(Text)

    old_article: Mapped[Article | None] = relationship(foreign_keys=[old_article_id])
    new_article: Mapped[Article | None] = relationship(foreign_keys=[new_article_id])


class MatchDecision(Base):
    """Bestätigte oder abgelehnte Zuordnungen, werden bei späteren Vergleichen wiederverwendet."""

    __tablename__ = "match_decisions"
    __table_args__ = (UniqueConstraint("manufacturer_id", "old_number_normalized", "new_number_normalized"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    manufacturer_id: Mapped[int | None] = mapped_column(ForeignKey("manufacturers.id"))
    old_number_normalized: Mapped[str] = mapped_column(String(100))
    new_number_normalized: Mapped[str] = mapped_column(String(100))
    decision: Mapped[str] = mapped_column(String(10))  # MATCH | NO_MATCH
    decided_by: Mapped[int] = mapped_column(ForeignKey("users.id"))
    decided_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class Job(Base):
    """Hintergrundjob. Status: WARTEND -> LAEUFT -> FERTIG | FEHLER | ABGEBROCHEN."""

    __tablename__ = "jobs"
    __table_args__ = (Index("ix_jobs_status", "status", "id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    type: Mapped[str] = mapped_column(String(30))
    status: Mapped[str] = mapped_column(String(15), default="WARTEND")
    params: Mapped[dict] = mapped_column(JSON, default=dict)
    result: Mapped[dict | None] = mapped_column(JSON)
    progress: Mapped[int] = mapped_column(Integer, default=0)
    total: Mapped[int] = mapped_column(Integer, default=0)
    message: Mapped[str | None] = mapped_column(Text)
    cancel_requested: Mapped[bool] = mapped_column(Boolean, default=False)
    created_by: Mapped[int] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    started_at: Mapped[datetime | None] = mapped_column(DateTime)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime)


class AiMatchSuggestion(Base):
    """KI-Vorschlag zu einer Zuordnung. Wird nie automatisch übernommen (F3)."""

    __tablename__ = "ai_match_suggestions"
    __table_args__ = (UniqueConstraint("comparison_id", "new_article_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    comparison_id: Mapped[int] = mapped_column(ForeignKey("comparisons.id", ondelete="CASCADE"))
    new_article_id: Mapped[int] = mapped_column(ForeignKey("articles.id", ondelete="CASCADE"))
    old_article_id: Mapped[int | None] = mapped_column(ForeignKey("articles.id", ondelete="CASCADE"))
    match: Mapped[bool] = mapped_column(Boolean)
    confidence: Mapped[object | None] = mapped_column(DecimalText)
    reason: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(10))  # OK | UNKLAR
    model: Mapped[str | None] = mapped_column(String(100))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class PriceUpdate(Base):
    """Neue Preisliste aus Herstellerliste, nur mit den Artikeln unserer Basisliste."""

    __tablename__ = "price_updates"

    id: Mapped[int] = mapped_column(primary_key=True)
    base_price_list_id: Mapped[int] = mapped_column(ForeignKey("price_lists.id", ondelete="CASCADE"))
    source_price_list_id: Mapped[int] = mapped_column(ForeignKey("price_lists.id", ondelete="CASCADE"))
    price_type: Mapped[str] = mapped_column(String(10))
    rule_version_id: Mapped[int | None] = mapped_column(ForeignKey("rule_versions.id"))
    quantity: Mapped[object] = mapped_column(DecimalText)
    # Einstellungen zum Zeitpunkt der Berechnung (Nachvollziehbarkeit)
    dealer_discount: Mapped[object | None] = mapped_column(DecimalText)
    review_threshold: Mapped[object | None] = mapped_column(DecimalText)
    # VOLL = Jahrespreisliste (fehlende Artikel prüfen), TEIL = Preiserhöhung einzelner Serien
    scope: Mapped[str] = mapped_column(String(5), default="VOLL", server_default="VOLL")
    list_currency: Mapped[str | None] = mapped_column(String(3))
    exchange_rate: Mapped[object | None] = mapped_column(DecimalText)
    # Ausnahmen zum Zeitpunkt der Berechnung: [{id, typ, wert, rule_version_id, regel}]
    exceptions: Mapped[list | None] = mapped_column(JSON)
    valid_from: Mapped[str | None] = mapped_column(String(10))  # neue Preise gültig ab (JJJJ-MM-TT)
    adopted_list_id: Mapped[int | None] = mapped_column(ForeignKey("price_lists.id", ondelete="SET NULL",
                                                                   name="fk_price_updates_adopted_list"))
    summary: Mapped[dict | None] = mapped_column(JSON)
    created_by: Mapped[int] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    base_list: Mapped[PriceList] = relationship(foreign_keys=[base_price_list_id])
    source_list: Mapped[PriceList] = relationship(foreign_keys=[source_price_list_id])
    rule_version: Mapped[RuleVersion | None] = relationship()


class PriceUpdateItem(Base):
    __tablename__ = "price_update_items"
    __table_args__ = (Index("ix_price_update_items_status", "update_id", "status"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    update_id: Mapped[int] = mapped_column(ForeignKey("price_updates.id", ondelete="CASCADE"))
    base_article_id: Mapped[int] = mapped_column(ForeignKey("articles.id", ondelete="CASCADE"))
    source_article_id: Mapped[int | None] = mapped_column(ForeignKey("articles.id", ondelete="CASCADE"))
    manufacturer_id: Mapped[int | None] = mapped_column(ForeignKey("manufacturers.id"))
    article_number: Mapped[str | None] = mapped_column(String(100))
    extra_number: Mapped[str | None] = mapped_column(String(50))  # Herstellerartikelnummer laut Herstellerliste
    description: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(30))
    old_amount: Mapped[object | None] = mapped_column(DecimalText)
    new_amount: Mapped[object | None] = mapped_column(DecimalText)
    calculated_amount: Mapped[object | None] = mapped_column(DecimalText)
    currency: Mapped[str | None] = mapped_column(String(3))
    difference: Mapped[object | None] = mapped_column(DecimalText)
    difference_percent: Mapped[object | None] = mapped_column(DecimalText)
    match_method: Mapped[str | None] = mapped_column(String(20))
    note: Mapped[str | None] = mapped_column(Text)
    trace: Mapped[list | None] = mapped_column(JSON)
    # Jahresabgleich: old_amount = EK alt, new_amount = EK neu, calculated_amount = VK neu
    source_amount: Mapped[object | None] = mapped_column(DecimalText)  # Preis laut Herstellerliste (EK oder UVP)
    vk_old: Mapped[object | None] = mapped_column(DecimalText)
    vk_difference: Mapped[object | None] = mapped_column(DecimalText)
    vk_difference_percent: Mapped[object | None] = mapped_column(DecimalText)
    final_ek: Mapped[object | None] = mapped_column(DecimalText)
    final_vk: Mapped[object | None] = mapped_column(DecimalText)
    decision: Mapped[str | None] = mapped_column(String(10))  # NEU | ALT | MANUELL
    reasons: Mapped[list | None] = mapped_column(JSON)
    candidates: Mapped[list | None] = mapped_column(JSON)
    needs_review: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    reviewed_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime)
    # Aus unserer Liste entfernt (kommt nicht in die neue Preisliste); bleibt hier zum Nachlesen gespeichert
    removed_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", name="fk_price_update_items_removed_by"))
    removed_at: Mapped[datetime | None] = mapped_column(DateTime)
    source_currency: Mapped[str | None] = mapped_column(String(3))
    ek_text: Mapped[str | None] = mapped_column(Text)  # Rechenweg EK (Rabatt, Umrechnung)
    rule_label: Mapped[str | None] = mapped_column(String(250))
    factor: Mapped[object | None] = mapped_column(DecimalText)  # VK neu / EK neu
    check_ok: Mapped[bool | None] = mapped_column(Boolean)  # unabhängige Gegenrechnung
    # KI-Einschätzung bei fehlenden/unklaren Artikeln, nur Vorschlag:
    # {status: TREFFER|KEIN_TREFFER|UNKLAR|ABGELEHNT, new_id, number, description, confidence, reason, model}
    ai_hint: Mapped[dict | None] = mapped_column(JSON)
    active: Mapped[bool] = mapped_column(Boolean, default=True, server_default="1")
    # Gewählte Lösung, wenn die Herstellerliste nicht weiterhilft: INAKTIV | VORJAHR | ANFRAGE | PREIS | SONDERPREIS
    resolution: Mapped[str | None] = mapped_column(String(12))
    resolution_note: Mapped[str | None] = mapped_column(Text)


class Datasheet(Base):
    """Produktdatenblatt: festes Layout, Inhalte (Texte, Tabellen, Bildnamen) als JSON.

    Bilder liegen als Dateien unter uploads/datenblatt/<id>/, im JSON steht nur der Dateiname.
    """

    __tablename__ = "datasheets"

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", name="fk_datasheets_owner"), index=True)
    title: Mapped[str] = mapped_column(String(200))
    content: Mapped[dict] = mapped_column(JSON, default=dict)
    # Design-Vorlage (setzt der Admin): Beispiel für „aus Herstellerblatt erstellen“ bei gleicher Produktart (Einzahl)
    is_template: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    # Freigabe: erst dann in der gemeinsamen Liste für alle Benutzer (ansehen, drucken, kopieren; bearbeiten nur Besitzer)
    released_at: Mapped[datetime | None] = mapped_column(DateTime)
    released_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", name="fk_datasheets_released_by"))
    template_kind: Mapped[str | None] = mapped_column(String(60))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class DatasheetTerm(Base):
    """Wörterbuch für den Datenblatt-Import (pflegt der Admin): Herstellerbegriff -> Braun-&-Braun-Begriff.

    Art: MERKMAL (Zeilenname, z. B. „Actual lumen“ -> „Lichtleistung“), WERT (Text im Wert, z. B. „Mag 70“ ->
    „Magnetmontage“), PRODUKTART (z. B. „work light“ -> „Arbeitsscheinwerfer“). Hersteller leer = gilt für alle;
    sonst Herstellername (Benutzer haben eigene Hersteller, verglichen wird der Name ohne Groß-/Kleinschreibung).
    """

    __tablename__ = "datasheet_terms"
    __table_args__ = (UniqueConstraint("kind", "source", "manufacturer", name="uq_datasheet_terms"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(12))
    source: Mapped[str] = mapped_column(String(120))  # klein geschrieben, Leerzeichen vereinheitlicht
    target: Mapped[str] = mapped_column(String(200))
    manufacturer: Mapped[str] = mapped_column(String(200), default="", server_default="")
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", name="fk_datasheet_terms_user"))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class DatasheetExample(Base):
    """Design-Vorlage: eines unserer fertigen Datenblätter als Original-PDF (uploads/vorlagen/<id>.pdf).

    Es wird nichts daraus nachgebaut; profile enthält nur, was beim Einlesen abgelesen wurde (Bildpositionen und
    -größen, Text, Zeilennamen, Artikelbeschreibungen). Daraus leitet der Import Regeln je Produktart ab.
    """

    __tablename__ = "datasheet_examples"

    id: Mapped[int] = mapped_column(primary_key=True)
    filename: Mapped[str] = mapped_column(String(200))
    title: Mapped[str] = mapped_column(String(200), default="", server_default="")
    kind: Mapped[str | None] = mapped_column(String(60))  # Produktart (Einzahl), mehrere mit Komma
    profile: Mapped[dict] = mapped_column(JSON, default=dict)
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", name="fk_datasheet_examples_user"))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


# ---------- Vertriebswissen: gemeinsames Wissen zu Herstellern und Artikelgruppen ----------

class KbTopic(Base):
    """Hersteller oder Artikelgruppe im Vertriebswissen. Gemeinsam für alle Benutzer (anders als die Hersteller der
    Preisliste, die jeder selbst pflegt; diese werden über Name/Alias zugeordnet)."""

    __tablename__ = "kb_topics"
    __table_args__ = (UniqueConstraint("kind", "key", name="uq_kb_topics_kind_key"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(16))  # hersteller | gruppe
    name: Mapped[str] = mapped_column(String(120))
    key: Mapped[str] = mapped_column(String(120))  # Name normalisiert (Kleinbuchstaben, ohne Sonderzeichen)
    aliases: Mapped[list] = mapped_column(JSON, default=list)
    # Zuständig: bekommt Meldungen „stimmt nicht mehr“ und überfällige Prüfungen dieses Themas
    owner_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", name="fk_kb_topics_owner"))
    # Artikelgruppe: Kriterien für den Artikelvergleich (leer = Standard aus knowledge.DEFAULT_CRITERIA)
    criteria: Mapped[list | None] = mapped_column(JSON)
    # Firmengruppe: Muttergesellschaft (z. B. LED Autolamps gehört zu EccoESG)
    parent_id: Mapped[int | None] = mapped_column(ForeignKey("kb_topics.id", ondelete="SET NULL", name="fk_kb_topics_parent"))
    # Serie (kind „serie“): parent_id = Artikelgruppe, maker_id = Hersteller (z. B. Spartan = Leuchtbalken von X)
    maker_id: Mapped[int | None] = mapped_column(ForeignKey("kb_topics.id", ondelete="SET NULL", name="fk_kb_topics_maker"))
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", name="fk_kb_topics_created_by"))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", name="fk_kb_topics_updated_by"))
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class KbFact(Base):
    """Feste Angabe im Steckbrief (z. B. Mindestbestellmenge: 36 Stück)."""

    __tablename__ = "kb_facts"

    id: Mapped[int] = mapped_column(primary_key=True)
    topic_id: Mapped[int] = mapped_column(ForeignKey("kb_topics.id", ondelete="CASCADE", name="fk_kb_facts_topic"), index=True)
    label: Mapped[str] = mapped_column(String(60))
    value: Mapped[str] = mapped_column(String(200))
    position: Mapped[int] = mapped_column(Integer, default=0)
    # Feste Felder (knowledge.FIELDS): Mindestbestellmenge, Bezug darunter, Lagerartikel, Lieferzeit, Pflicht-Zubehör …
    field: Mapped[str | None] = mapped_column(String(20))
    number: Mapped[int | None] = mapped_column(Integer)  # Menge (Mindestbestellmenge, Stück Pflicht-Zubehör)
    ref_topic_id: Mapped[int | None] = mapped_column(Integer)  # verweist auf ein anderes Thema (Bezug über, Zubehör)
    updated_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", name="fk_kb_facts_updated_by"))
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class KbEntry(Base):
    """Eintrag: Hinweis, Kalkulation, Pflicht-Zubehör, Bezugsweg, Lieferzeit. Gehört zu einem oder mehreren Themen."""

    __tablename__ = "kb_entries"

    id: Mapped[int] = mapped_column(primary_key=True)
    type: Mapped[str] = mapped_column(String(16))
    text: Mapped[str] = mapped_column(Text)
    original: Mapped[str | None] = mapped_column(Text)  # so eingetippt
    private: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    author_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", name="fk_kb_entries_author"), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", name="fk_kb_entries_updated_by"))
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    checked_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", name="fk_kb_entries_checked_by"))
    checked_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    topic_ids: Mapped[list] = mapped_column(JSON, default=list)  # zugehörige Themen (kb_topics.id)
    # „stimmt nicht mehr“: von wem, wann, mit welcher Bemerkung (wird beim Bearbeiten oder Bestätigen gelöscht)
    flagged_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", name="fk_kb_entries_flagged_by"))
    flagged_at: Mapped[datetime | None] = mapped_column(DateTime)
    flag_note: Mapped[str | None] = mapped_column(String(300))
    # Anhang (PDF): Originalname zum Anzeigen, Speichername im Ordner data/wissen
    file_name: Mapped[str | None] = mapped_column(String(200))
    file_key: Mapped[str | None] = mapped_column(String(64))
    # Überschrift in der Mindmap (z. B. „Kalkulation“); leer = Art des Eintrags
    heading: Mapped[str | None] = mapped_column(String(80))


class KbUnfollow(Base):
    """Thema, dem ein Benutzer nicht folgt (Standard: allen folgen)."""

    __tablename__ = "kb_unfollow"

    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE", name="fk_kb_unfollow_user"), primary_key=True)
    topic_id: Mapped[int] = mapped_column(ForeignKey("kb_topics.id", ondelete="CASCADE", name="fk_kb_unfollow_topic"), primary_key=True)


class KbChange(Base):
    """Verlauf: wer hat wann was geändert (Einträge, Angaben, Themen)."""

    __tablename__ = "kb_changes"

    id: Mapped[int] = mapped_column(primary_key=True)
    object: Mapped[str] = mapped_column(String(16))  # eintrag | angabe | thema
    object_id: Mapped[int] = mapped_column(Integer, index=True)
    topic_id: Mapped[int | None] = mapped_column(Integer, index=True)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", name="fk_kb_changes_user"))
    at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    action: Mapped[str] = mapped_column(String(16))  # angelegt | geändert | geprüft | gelöscht
    before: Mapped[str | None] = mapped_column(Text)
    after: Mapped[str | None] = mapped_column(Text)


class KbSynonym(Base):
    """Gleichbedeutende Suchwörter, z. B. MOQ = Mindestbestellmenge = Mindestmenge. Für alle, pflegbar."""

    __tablename__ = "kb_synonyms"

    id: Mapped[int] = mapped_column(primary_key=True)
    words: Mapped[list] = mapped_column(JSON, default=list)
    updated_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", name="fk_kb_synonyms_updated_by"))
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class KbSearchMiss(Base):
    """Suche ohne Treffer (ausführliche Suche): zeigt, welche Wörter fehlen."""

    __tablename__ = "kb_search_misses"

    id: Mapped[int] = mapped_column(primary_key=True)
    key: Mapped[str] = mapped_column(String(80), unique=True)
    query: Mapped[str] = mapped_column(String(80))
    count: Mapped[int] = mapped_column(Integer, default=1)
    last_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    last_user: Mapped[int | None] = mapped_column(ForeignKey("users.id", name="fk_kb_search_misses_user"))


class KbAssortment(Base):
    """Welche Artikelgruppen ein Hersteller führt (z. B. Redtronic → Leuchtbalken); von Hand zugeordnet."""

    __tablename__ = "kb_assortment"
    __table_args__ = (UniqueConstraint("maker_id", "group_id", name="uq_kb_assortment"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    maker_id: Mapped[int] = mapped_column(ForeignKey("kb_topics.id", ondelete="CASCADE", name="fk_kb_assortment_maker"), index=True)
    group_id: Mapped[int] = mapped_column(ForeignKey("kb_topics.id", ondelete="CASCADE", name="fk_kb_assortment_group"), index=True)
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", name="fk_kb_assortment_created_by"))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class KbProduct(Base):
    """Artikel im Vergleich einer Artikelgruppe: Hersteller, Artikel, Punkte je Kriterium (1–5), Begründung."""

    __tablename__ = "kb_products"

    id: Mapped[int] = mapped_column(primary_key=True)
    group_id: Mapped[int] = mapped_column(ForeignKey("kb_topics.id", ondelete="CASCADE", name="fk_kb_products_group"), index=True)
    maker_id: Mapped[int | None] = mapped_column(ForeignKey("kb_topics.id", ondelete="SET NULL", name="fk_kb_products_maker"), index=True)
    artnr: Mapped[str] = mapped_column(String(60), default="")
    name: Mapped[str] = mapped_column(String(160), default="")
    scores: Mapped[dict] = mapped_column(JSON, default=dict)  # {Kriterium: 1..5}
    note: Mapped[str | None] = mapped_column(String(500))
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", name="fk_kb_products_created_by"))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", name="fk_kb_products_updated_by"))
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
