"""Datenblätter: festes Firmenlayout (Kopf- und Fußzeile), Inhalt aus verschiebbaren Bausteinen.

Bausteine: Einleitung (Eigenschaften + Produktbilder), Spezifikationen (+ Zulassungslogos, Maßzeichnungen),
Anwendungsbilder, Artikel (Gruppen), Zubehör. Reihenfolge, „neue Seite“ und „ausblenden“ je Baustein.
Der Editor schickt den ganzen Inhalt als JSON; sanitize() prüft und begrenzt alles, bevor es gespeichert wird.
Bilder liegen als Dateien unter uploads/datenblatt/<id>/ (damit in der Sicherung enthalten), im JSON steht nur
der Dateiname.
"""

from __future__ import annotations

import asyncio
import re
import secrets
import shutil
import time
from datetime import date
from pathlib import Path

from backend.config import Settings
from backend.services.image_cutout import NotAnImage, open_image, product_png

# Fußzeile ist fest (Design immer gleich), nur die Version kommt vom Benutzer
FOOTER = {
    "firma": "Braun & Braun GmbH",
    "web": "www.braun-braun.at",
    "mail": "office@braun-braun.at",
    "tel": "Tel. 0043 1 370 45 37",
    "hinweis": "Preise exkl. MwSt. Technische Irrtümer und Änderungen vorbehalten.",
}

# Bausteine zwischen Kopf- und Fußzeile (die beiden sind fest). Einleitung, Spezifikation und Anwendungsbilder gibt es
# genau einmal; Tabellen (Artikel, Zubehör) und freie Bilder beliebig oft, in beliebiger Reihenfolge.
BLOCKS = {"intro": "Einleitung: Text, Eigenschaften, Produktbilder", "spez": "Spezifikationen", "anwendung": "Anwendungsbilder",
          "tabelle": "Tabelle", "bild": "Bild"}
SINGLE_BLOCKS = ("intro", "spez", "anwendung")
MAX_BLOCKS = 40
IMAGE_HEIGHTS = {"S": ("klein", 25), "M": ("mittel", 45), "L": ("groß", 75)}
ROW_IMAGES = {"klein": "klein (Artikelliste)", "gross": "groß (Zubehör)"}
MIN_ROW_SCALE, MAX_ROW_SCALE = 50, 250  # Zeilenbilder: Spalte wächst mit, darum enger begrenzt als andere Bilder
GROUP_IMAGE_POS = {"links": "links neben der Tabelle", "oben": "über der Tabelle"}


def new_table(titel: str = "", zubehoer: bool = False) -> dict:
    """Leere Tabelle; Zubehör: Überschrift „Zubehör“, große Zeilenbilder, eigene Seite wie im Muster Gecko."""
    return {"typ": "tabelle", "neue_seite": False, "sichtbar": True, "titel": titel or ("Zubehör" if zubehoer else ""),
            "zusatz": "", "bild": None, "bild_pos": "links", "zeilenbilder": "gross" if zubehoer else "klein", "zeilenbild_groesse": 100,
            "spalten": [] if zubehoer else list(DEFAULT_COLUMNS), "zeilen": []}


def new_image_block() -> dict:
    return {"typ": "bild", "neue_seite": False, "sichtbar": True, "bild": None, "hoehe": "M"}


DEFAULT_BLOCKS = [{"typ": "intro", "neue_seite": False, "sichtbar": True},
                  {"typ": "spez", "neue_seite": False, "sichtbar": True},
                  {"typ": "anwendung", "neue_seite": False, "sichtbar": True}]

COLORS = {"": "keine", "gelb": "gelb", "blau": "blau", "rot": "rot", "gruen": "grün", "weiss": "weiß", "klar": "klar"}
COLOR_WORDS = {"gelb": "gelb", "amber": "gelb", "orange": "gelb", "blau": "blau", "blue": "blau", "rot": "rot",
               "red": "rot", "grün": "gruen", "gruen": "gruen", "green": "gruen", "weiß": "weiss", "weiss": "weiss",
               "white": "weiss", "klar": "klar", "clear": "klar"}
DEFAULT_COLUMNS = ["Zulassung", "Montage"]
# Mehrfarbige Leuchten (z. B. Tricolour gelb/blau/klar): Punkt als Tortendiagramm, Auswahl im Editor
COLOR_COMBOS = ["gelb/blau", "gelb/weiss", "gelb/klar", "blau/weiss", "blau/klar", "rot/blau", "rot/weiss",
                "rot/gruen", "rot/gelb", "gelb/blau/klar", "gelb/blau/weiss", "rot/blau/weiss", "rot/gelb/gruen"]
COLOR_HEX = {"gelb": "#f46e23", "blau": "#2aabe8", "rot": "#e30613", "gruen": "#2fa84f", "weiss": "#ffffff",
             "klar": "#ffffff"}


def valid_color(value) -> str:
    """Eine Farbe oder bis zu 4 Farben mit „/“ (gelb/blau/klar); sonst leer."""
    if not isinstance(value, str) or not value:
        return ""
    parts = list(dict.fromkeys(value.split("/")))
    return "/".join(parts) if 1 <= len(parts) <= 4 and all(p in COLORS and p for p in parts) else ""


def color_choices(current: str = "") -> dict[str, str]:
    """Auswahl im Editor: einzelne Farben, gängige Kombinationen, ggf. die gespeicherte."""
    out = dict(COLORS)
    for combo in COLOR_COMBOS + ([current] if current and current not in COLORS else []):
        out[combo] = "/".join(COLORS[c] for c in combo.split("/"))
    return out


# Vorbelegte Eigenschaften (nur Wert eintragen); je Produkt ein-/ausblenden, verschieben, eigene ergänzen
# Braun-&-Braun-Standard (Reihenfolge wie in den Datenblättern); Garantie steht als Aufzählungspunkt
DEFAULT_PROPERTIES = ["Spannungsbereich", "Wasserdicht", "Montage", "Zulassungen", "Gehäuse", "Abmessungen"]
# Vorschläge beim Hinzufügen
PROPERTY_SUGGESTIONS = ["Lichtleistung", "Leuchtbild", "Garantie", "Spannung", "Schutzart", "LED-Farbe", "Anzahl LEDs",
                        "Länge", "Breite", "Höhe", "Leistung", "Lichtstrom", "Abstrahlwinkel", "Blitzfunktionen",
                        "Synchronisierbar", "Gehäuse", "Material", "Gewicht", "Kabellänge", "Betriebstemperatur",
                        "Stromaufnahme", "Linse", "Farbtemperatur"]

MAX_IMAGE_BYTES = 10 * 1024 * 1024
MAX_PROPERTIES, MAX_SPEC_ROWS, MAX_COLUMNS = 25, 20, 3
MAX_ROWS = 80
IMAGE_SLOTS = {"bilder_oben": 2, "zeichnungen": 2, "bilder_unten": 2}
# „-o“: Original eines freigestellten Produktbilds (für „Hintergrund behalten“)
IMAGE_NAME = re.compile(r"^[0-9a-f]{16}(-o)?\.(png|jpg|gif|webp)$")
MEDIA_TYPES = {"png": "image/png", "jpg": "image/jpeg", "gif": "image/gif", "webp": "image/webp"}
# Nicht mehr verwendete Bilder erst löschen, wenn sie so alt sind: ein gerade hochgeladenes Bild ist evtl. noch
# nicht im gespeicherten Inhalt (Speichern und Hochladen laufen im Editor unabhängig voneinander)
UNUSED_IMAGE_GRACE_SECONDS = 600


class ImageError(ValueError):
    pass


def empty_content() -> dict:
    return {
        "kopf": {"titel": "", "untertitel": ""},
        "einleitung": "",
        "eigenschaften": [{"name": n, "wert": "", "sichtbar": True} for n in DEFAULT_PROPERTIES],
        "bilder_oben": [],
        "bild_versatz": {},  # Produktbilder oben rechts per Maus verschoben: {Bild-Kennung: [x_mm, y_mm]}
        "bild_groesse": {},  # Bilder in der Vorschau per Ziehen an der Ecke skaliert: {Bild-Kennung: Prozent}
        "aufteilung": "normal",  # Kopfbereich: Breite Text links / Bilder rechts (LEAD_SPLITS)
        "spez": {"zeichen": [], "zeilen": [], "zusatz": "", "zusatz_farben": ""},
        "zeichnungen": [],
        "bilder_unten": [],
        "fuss": {"version": date.today().strftime("%d%m%Y")},
        "bloecke": [dict(b) for b in DEFAULT_BLOCKS],
    }


def normalized(content: dict | None) -> dict:
    """Fehlende Schlüssel mit Standardwerten auffüllen und ältere Datenblätter ins Bausteinformat übernehmen."""
    content = content or {}
    out = empty_content()
    for key, value in content.items():
        if key in out:
            out[key] = value
    # Ältere Datenblätter: Aufzählungspunkte der früheren Beschreibung als Eigenschaften ohne Namen übernehmen
    old = content.get("beschreibung")
    if "einleitung" not in content and old and old.get("text"):
        out["einleitung"] = old["text"]
    if "eigenschaften" not in content and old and old.get("punkte"):
        out["eigenschaften"] = [{"name": "", "wert": p, "sichtbar": True} for p in old["punkte"]] + out["eigenschaften"]
    blocks = content.get("bloecke") if isinstance(content.get("bloecke"), list) else []
    if "gruppen" in content or "zubehoer" in content:
        # Format vor den Bausteinen: Artikelgruppen und Zubehör als Tabellen-Bausteine (Gecko-Aufbau)
        tables = [{**new_table(), "titel": g.get("titel", ""), "bild": g.get("bild"), "spalten": g.get("spalten", []),
                   "zeilen": [{**r, "bild": None} for r in g.get("zeilen", [])]}
                  for g in content.get("gruppen") or []]
        if tables:
            tables[0]["neue_seite"] = True
        if content.get("zubehoer"):
            tables.append({**new_table(zubehoer=True), "neue_seite": True,
                           "zeilen": [{"bild": z.get("bild"), "artnr": z.get("artnr", ""), "farbe": "",
                                       "beschreibung": z.get("beschreibung", ""), "werte": []}
                                      for z in content["zubehoer"]]})
        blocks = [b for b in blocks if isinstance(b, dict) and b.get("typ") in SINGLE_BLOCKS] + tables
    out["bloecke"] = _blocks(blocks)
    return out


def _blocks(raw) -> list[dict]:
    """Einleitung, Spezifikation und Anwendungsbilder genau einmal (fehlende vorne ergänzt), Rest wie gespeichert."""
    out, seen = [], set()
    for b in raw if isinstance(raw, list) else []:
        if not isinstance(b, dict) or b.get("typ") not in BLOCKS:
            continue
        if b["typ"] in SINGLE_BLOCKS:
            if b["typ"] in seen:
                continue
            seen.add(b["typ"])
        out.append({**b, "neue_seite": b.get("neue_seite") is True, "sichtbar": b.get("sichtbar") is not False})
    missing = [dict(b) for b in DEFAULT_BLOCKS if b["typ"] not in seen]
    return (missing + out)[:MAX_BLOCKS]


def tables(content: dict) -> list[dict]:
    return [b for b in normalized(content)["bloecke"] if b["typ"] == "tabelle"]


ECE_RX = re.compile(r"\b(?:ECE|UN)?[\s-]*R\s*-?\s*(\d{1,3})\b", re.IGNORECASE)
CLASS_RX = re.compile(r"\b(?:Klasse|Kl\.?|Class)\s*(II|I|2|1)\b", re.IGNORECASE)
CISPR_RX = re.compile(r"\bCISPR\s*-?\s*(\d{1,3})\b", re.IGNORECASE)


def approval_badges(content: dict) -> list[dict]:
    """Zulassungslogos aus dem Feld „Zulassung“ (Eigenschaften und Spezifikationstabelle), z. B.
    „ECE-R65 Klasse II, ECE-R10, CISPR 25“ -> ECE-R65 Klasse 2 (blau), ECE-R10 (schwarz), CISPR 25 (gold).
    Bei ECE-R65 wird die Klasse aus dem Text bis zur nächsten Regelung gelesen."""
    c = normalized(content)
    texts = [e.get("wert", "") for e in c["eigenschaften"] if e.get("name", "").lower().startswith("zulass")]
    texts += [z.get("wert", "") for z in c["spez"]["zeilen"] if z.get("merkmal", "").lower().startswith("zulass")]
    found: dict[tuple, set] = {}
    for text in texts:
        # „CISPR 25“ nicht zusätzlich als „R 25“ lesen
        ece_text = CISPR_RX.sub(lambda m: " " * len(m.group(0)), text)
        matches = list(ECE_RX.finditer(ece_text))
        hits = [(m.start(), ("CISPR", str(int(m.group(1)))), None) for m in CISPR_RX.finditer(text)]
        for i, m in enumerate(matches):
            end = matches[i + 1].start() if i + 1 < len(matches) else len(ece_text)
            hits.append((m.start(), ("ECE", str(int(m.group(1)))), ece_text[m.end():end]))
        for _, key, rest in sorted(hits, key=lambda h: h[0]):  # Reihenfolge wie eingegeben
            classes = found.setdefault(key, set())
            if key == ("ECE", "65"):
                for k in CLASS_RX.findall(rest):
                    classes.add({"I": "1", "II": "2"}.get(k.upper(), k))
    # Mehrere Klassen (z. B. Gecko 3 Klasse I, Gecko 6 Klasse II): ein Logo mit der höchsten, wie im Muster
    return [{"art": art, "nr": nr, "klasse": max(classes) if classes else None} for (art, nr), classes in found.items()]


def shown_properties(content: dict) -> list[dict]:
    """Eigenschaften, die gedruckt werden: eingeblendet und mit Wert."""
    return [e for e in normalized(content)["eigenschaften"] if e.get("sichtbar", True) and e.get("wert")]


def title_of(content: dict) -> str:
    k = content["kopf"]
    return " – ".join(p for p in (k["titel"], k["untertitel"]) if p) or "Neues Datenblatt"


# ---------- Eingaben aus dem Editor prüfen ----------

def _s(value, limit: int) -> str:
    """Text auf Länge begrenzen; alles, was kein Text/keine Zahl ist, wird leer."""
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        return ""
    return str(value).replace("\r\n", "\n").strip()[:limit]


def _list(value, limit: int) -> list:
    return [v for v in value if isinstance(v, dict)][:limit] if isinstance(value, list) else []


def _images(value, valid: set[str], limit: int) -> list[str]:
    names = value if isinstance(value, list) else []
    return [n for n in names if isinstance(n, str) and n in valid][:limit]


def _image(value, valid: set[str]) -> str | None:
    return value if isinstance(value, str) and value in valid else None


MAX_OFFSET_MM = 150
MIN_SCALE, MAX_SCALE = 30, 300  # Bildgröße in Prozent
# Kopfbereich: Breite der Textspalte links in mm (rechts die Bilder)
LEAD_SPLITS = {"normal": ("Standard", 92), "bild": ("Größere Bilder", 78), "text": ("Mehr Text", 106)}


def image_key(name: str) -> str:
    """Kennung eines Bilds, gleich für freigestellt und Original (Versatz bleibt beim Umschalten erhalten)."""
    return _token(name)


def _offsets(value, images: list[str]) -> dict:
    """Versatz der Produktbilder in mm, nur für vorhandene Bilder, auf 0,5 mm gerundet und begrenzt."""
    value = value if isinstance(value, dict) else {}
    out = {}
    for key in {image_key(n) for n in images}:
        xy = value.get(key)
        if not (isinstance(xy, list) and len(xy) == 2):
            continue
        try:
            x, y = (max(-MAX_OFFSET_MM, min(MAX_OFFSET_MM, round(float(v) * 2) / 2)) for v in xy)
        except (TypeError, ValueError):
            continue
        if x == x and y == y and (x or y):  # NaN und 0/0 weglassen
            out[key] = [x, y]
    return out


def _sizes(value, images: list[str]) -> dict:
    """Bildgrößen in Prozent, nur für vorhandene Bilder, ganzzahlig und begrenzt; 100 % wird weggelassen."""
    value = value if isinstance(value, dict) else {}
    out = {}
    for key in {image_key(n) for n in images}:
        try:
            pct = round(float(value.get(key)))
        except (TypeError, ValueError, OverflowError):
            continue
        pct = max(MIN_SCALE, min(MAX_SCALE, pct))
        if pct != 100:
            out[key] = pct
    return out


def all_images(c: dict) -> list[str]:
    """Alle Bilder, die im Blatt groß erscheinen (ohne kleine Zeilenbilder der Tabellen)."""
    names = [*c["bilder_oben"], *c["zeichnungen"], *c["bilder_unten"]]
    names += [b["bild"] for b in c["bloecke"] if b.get("typ") in ("bild", "tabelle") and b.get("bild")]
    names += [r["gruppe"] for b in c["bloecke"] if b.get("typ") == "tabelle" for r in b.get("zeilen", []) if r.get("gruppe")]
    return names


def scale_of(c: dict, name: str | None) -> float:
    """Faktor eines Bilds (1 = Standard)."""
    return (c.get("bild_groesse") or {}).get(image_key(name), 100) / 100 if name else 1.0


def _table(b: dict, valid: set[str]) -> dict:
    spalten = [_s(x, 30) for x in (b.get("spalten") if isinstance(b.get("spalten"), list) else [])][:MAX_COLUMNS]
    while spalten and not spalten[-1]:
        spalten.pop()
    zeilen = []
    for r in _list(b.get("zeilen"), MAX_ROWS):
        werte = r.get("werte") if isinstance(r.get("werte"), list) else []
        row = {"bild": _image(r.get("bild"), valid), "artnr": _s(r.get("artnr"), 60),
               # Gruppenbild ab dieser Zeile (links neben dieser und den folgenden Zeilen bis zum nächsten)
               "gruppe": _image(r.get("gruppe"), valid),
               "farbe": valid_color(r.get("farbe")),
               "beschreibung": _s(r.get("beschreibung"), 300),
               "werte": [_s(werte[k] if k < len(werte) else "", 80) for k in range(len(spalten))]}
        if row["bild"] or row["gruppe"] or row["artnr"] or row["beschreibung"] or any(row["werte"]):
            zeilen.append(row)
    return {"titel": _s(b.get("titel"), 80), "zusatz": _s(b.get("zusatz"), 80), "bild": _image(b.get("bild"), valid),
            "bild_pos": b.get("bild_pos") if b.get("bild_pos") in GROUP_IMAGE_POS else "links",
            "zeilenbilder": b.get("zeilenbilder") if b.get("zeilenbilder") in ROW_IMAGES else "klein",
            "zeilenbild_groesse": _row_scale(b.get("zeilenbild_groesse")),
            "spalten": spalten, "zeilen": zeilen}


def _row_scale(value) -> int:
    """Größe der Zeilenbilder einer Tabelle in Prozent (alle Zeilen gleich, per Ziehen in der Vorschau)."""
    try:
        pct = round(float(value))
    except (TypeError, ValueError, OverflowError):
        return 100
    return max(MIN_ROW_SCALE, min(MAX_ROW_SCALE, pct))


def sanitize(raw, valid_images: set[str]) -> dict:
    """Inhalt aus dem Editor: nur bekannte Felder, Längen begrenzt, nur vorhandene Bilder dieses Datenblatts."""
    raw = raw if isinstance(raw, dict) else {}
    c = empty_content()
    kopf = raw.get("kopf") if isinstance(raw.get("kopf"), dict) else {}
    c["kopf"] = {"titel": _s(kopf.get("titel"), 60), "untertitel": _s(kopf.get("untertitel"), 80)}
    c["einleitung"] = _s(raw.get("einleitung"), 2000)
    c["eigenschaften"] = [
        {"name": _s(e.get("name"), 40), "wert": _s(e.get("wert"), 150), "sichtbar": e.get("sichtbar") is not False}
        for e in _list(raw.get("eigenschaften"), MAX_PROPERTIES)
        if _s(e.get("name"), 40) or _s(e.get("wert"), 150)]
    for key, n in IMAGE_SLOTS.items():
        c[key] = _images(raw.get(key), valid_images, n)
    c["bild_versatz"] = _offsets(raw.get("bild_versatz"), c["bilder_oben"])
    spez = raw.get("spez") if isinstance(raw.get("spez"), dict) else {}
    c["spez"] = {"zeichen": [], "zeilen": [
        {"merkmal": _s(z.get("merkmal"), 60), "wert": _s(z.get("wert"), 300)}
        for z in _list(spez.get("zeilen"), MAX_SPEC_ROWS) if _s(z.get("merkmal"), 60) or _s(z.get("wert"), 300)],
        "zusatz": _s(spez.get("zusatz"), 40), "zusatz_farben": valid_color(spez.get("zusatz_farben"))}
    fuss = raw.get("fuss") if isinstance(raw.get("fuss"), dict) else {}
    c["fuss"] = {"version": _s(fuss.get("version"), 30)}
    blocks = []
    for b in _list(raw.get("bloecke"), MAX_BLOCKS):
        base = {"typ": b.get("typ"), "neue_seite": b.get("neue_seite") is True, "sichtbar": b.get("sichtbar") is not False}
        if base["typ"] in SINGLE_BLOCKS:
            blocks.append(base)
        elif base["typ"] == "tabelle":
            # Leere Tabellen bleiben erhalten (gerade angelegt), gedruckt werden nur Tabellen mit Zeilen
            blocks.append({**base, **_table(b, valid_images)})
        elif base["typ"] == "bild":
            blocks.append({**base, "bild": _image(b.get("bild"), valid_images),
                           "hoehe": b.get("hoehe") if b.get("hoehe") in IMAGE_HEIGHTS else "M"})
    c["bloecke"] = _blocks(blocks)
    c["bild_groesse"] = _sizes(raw.get("bild_groesse"), all_images(c))
    c["aufteilung"] = raw.get("aufteilung") if raw.get("aufteilung") in LEAD_SPLITS else "normal"
    return c


# ---------- Bilder ----------

def image_dir(settings: Settings, sheet_id: int) -> Path:
    return settings.upload_dir / "datenblatt" / str(sheet_id)


def image_names(settings: Settings, sheet_id: int) -> set[str]:
    folder = image_dir(settings, sheet_id)
    return {p.name for p in folder.iterdir() if p.is_file() and IMAGE_NAME.match(p.name)} if folder.is_dir() else set()


def _image_type(head: bytes) -> str | None:
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if head.startswith(b"\xff\xd8\xff"):
        return "jpg"
    if head[:6] in (b"GIF87a", b"GIF89a"):
        return "gif"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "webp"
    return None


def is_upload(value) -> bool:
    return bool(getattr(value, "filename", None)) and hasattr(value, "read")


async def save_image(settings: Settings, sheet_id: int, upload, product: bool = True) -> str:
    """Bild prüfen (Inhalt, nicht Dateiendung) und speichern; liefert den neuen Dateinamen.

    product: Produktbild -> PNG, einfarbiger Hintergrund wird transparent. Anwendungsbilder bleiben wie geliefert."""
    data = await upload.read(MAX_IMAGE_BYTES + 1)
    if len(data) > MAX_IMAGE_BYTES:
        raise ImageError(f"„{upload.filename}“ ist größer als {MAX_IMAGE_BYTES // (1024 * 1024)} MB")
    kind = _image_type(data[:16])
    if kind is None:
        raise ImageError(f"„{upload.filename}“ ist kein Bild (erlaubt: JPG, PNG, GIF, WebP)")
    original = None
    try:
        if product:
            png, changed = await asyncio.to_thread(product_png, data)
            original, data, kind = (data, kind) if changed else None, png, "png"
        else:
            open_image(data)
    except NotAnImage:
        raise ImageError(f"„{upload.filename}“ ist beschädigt oder zu groß und kann nicht gelesen werden") from None
    folder = image_dir(settings, sheet_id)
    folder.mkdir(parents=True, exist_ok=True)
    token = secrets.token_hex(8)
    name = f"{token}.{kind}"
    (folder / name).write_bytes(data)
    if original:
        (folder / f"{token}-o.{original[1]}").write_bytes(original[0])
    return name


def _token(name: str) -> str:
    return name.split(".")[0].removesuffix("-o")


def twin_names(settings: Settings, sheet_id: int) -> list[str]:
    """Bilder, die es freigestellt und als Original gibt (Schalter „Hintergrund“ im Editor)."""
    names = image_names(settings, sheet_id)
    originals = {_token(n) for n in names if "-o." in n}
    return sorted(n for n in names if _token(n) in originals)


def other_version(settings: Settings, sheet_id: int, name: str) -> str | None:
    """Freigestelltes Produktbild <-> Original mit Hintergrund („Hintergrund behalten“). None, wenn es keins gibt."""
    if not IMAGE_NAME.match(name):
        return None
    token, is_original = _token(name), "-o." in name
    for other in image_names(settings, sheet_id):
        if other != name and _token(other) == token and ("-o." in other) != is_original:
            return other
    return None


def image_path(settings: Settings, sheet_id: int, name: str) -> Path | None:
    if not IMAGE_NAME.match(name):
        return None
    path = image_dir(settings, sheet_id) / name
    return path if path.is_file() else None


def referenced_images(content: dict) -> set[str]:
    c = normalized(content)
    names = [*c["bilder_oben"], *c["spez"]["zeichen"], *c["zeichnungen"], *c["bilder_unten"]]
    for b in c["bloecke"]:
        names.append(b.get("bild"))
        names += [r.get("bild") for r in b.get("zeilen", [])]
    return {n for n in names if n}


def remove_unused_images(settings: Settings, sheet_id: int, content: dict, grace: float = 0) -> None:
    """Nicht (mehr) verwendete Bilder löschen; grace: nur Dateien, die älter sind (Sekunden)."""
    folder = image_dir(settings, sheet_id)
    if not folder.is_dir():
        return
    used = referenced_images(content)
    # beide Fassungen eines Produktbilds behalten (freigestellt und Original), solange eine verwendet wird
    tokens = {_token(n) for n in used}
    keep = {p.name for p in folder.iterdir() if IMAGE_NAME.match(p.name) and _token(p.name) in tokens} | used
    limit = time.time() - grace
    for path in folder.iterdir():
        if path.is_file() and path.name not in keep and path.stat().st_mtime <= limit:
            path.unlink()


def copy_images(settings: Settings, src_id: int, dst_id: int) -> None:
    src = image_dir(settings, src_id)
    if src.is_dir():
        shutil.copytree(src, image_dir(settings, dst_id), dirs_exist_ok=True)


def delete_images(settings: Settings, sheet_id: int) -> None:
    shutil.rmtree(image_dir(settings, sheet_id), ignore_errors=True)


# ---------- Zeilen aus Excel einfügen ----------

def guess_color(description: str) -> str:
    """Farbpunkt aus der Beschreibung: Farbliste mit „/“ (gelb/blau/klar, rot/grün) = mehrfarbig,
    sonst das letzte Farbwort."""
    for group in re.findall(r"[a-zäöüß]+(?:\s*/\s*[a-zäöüß]+)+", description.lower()):
        colors = [COLOR_WORDS.get(w.strip()) for w in group.split("/")]
        if all(colors) and len(colors) <= 4:
            return valid_color("/".join(colors))
    words = re.findall(r"[a-zäöüß]+", description.lower())
    for word in reversed(words):
        if word in COLOR_WORDS:
            return COLOR_WORDS[word]
    return ""


def parse_paste(text: str, n_columns: int) -> list[dict]:
    """Aus Excel kopierte Zeilen: Artikelnummer, Beschreibung, danach die Zusatzspalten (Tab oder Semikolon)."""
    rows = []
    for line in text.replace("\r\n", "\n").split("\n"):
        if not line.strip():
            continue
        cells = [c.strip() for c in (line.split("\t") if "\t" in line else line.split(";"))]
        cells += [""] * (2 + n_columns - len(cells))
        artnr, desc = cells[0][:60], cells[1][:200]
        if not artnr and not desc:
            continue
        rows.append({"bild": None, "artnr": artnr, "farbe": guess_color(desc), "beschreibung": desc,
                     "werte": [c[:80] for c in cells[2:2 + n_columns]]})
    return rows[:MAX_ROWS]


# ---------- Seitenaufteilung für Vorschau und Druck ----------
# Höhen in mm, im Browser an der Druckvorlage gemessen (Seitenkörper zwischen Kopf- und Fußzeile 226 mm).
# Schätzwerte: Was trotzdem nicht passt, markiert die Vorschau rot (Messung im Browser).
PAGE_BODY_MM = 224  # 2 mm Reserve
GAP_MM = 8  # Abstand nach jedem Baustein (entfällt nach dem letzten einer Seite)
TABLE_TITLE_MM, TABLE_HEAD_MM, TABLE_GAP_MM, BANNER_MM, TABLE_MIN_MM = 8, 6.6, 11, 30, 16
SPLIT_MIN_TABLE = 6  # Tabellen bis zu so vielen Zeilen werden nie auf zwei Seiten geteilt
ROW_MM, ROW_EXTRA_MM = {"": 7.7, "klein": 9.3, "gross": 17.2}, 3.8
ROW_IMG_MM = {"klein": 6, "gross": 14}  # Bildhöhe in der Zeile bei 100 %


def _lines(text: str, chars: int) -> int:
    return sum(max(1, -(-len(part) // chars)) for part in (text or "").split("\n"))


def _row_height(table: dict):
    with_images = any(r.get("bild") for r in table["zeilen"])
    kind, scale = table["zeilenbilder"], table.get("zeilenbild_groesse", 100) / 100
    base = max(ROW_MM[""], ROW_MM[kind] + ROW_IMG_MM[kind] * (scale - 1)) if with_images else ROW_MM[""]

    def height(row: dict) -> float:
        extra = max(_lines(row.get("beschreibung", ""), 70), *[_lines(v, 18) for v in row.get("werte", [])] or [1]) - 1
        return max(base, ROW_MM[""] + ROW_EXTRA_MM * extra)
    return height


def _lead_mm(text: str, props: list[dict], spez: dict | None, images: list[str], drawings: list[str],
             c: dict | None = None) -> float:
    """Kopfbereich wie im Standard: links Text, Aufzählung, Spezifikation; rechts die Bilder untereinander."""
    c = c or {}
    k = LEAD_SPLITS[c.get("aufteilung") if c.get("aufteilung") in LEAD_SPLITS else "normal"][1] / 92  # Textbreite
    # Absatzabstand 4 mm (nicht nach dem letzten Absatz), vor der Aufzählung 6 mm (Abstände fallen zusammen)
    paragraphs = [par for par in text.split("\n\n") if par.strip()]
    left = sum(4.67 * _lines(par, round(47 * k)) for par in paragraphs) + 4 * max(0, len(paragraphs) - 1)
    left += sum(0.6 + 4.7 * _lines(f"{e['name']}: {e['wert']}", round(45 * k)) for e in props) + (6 if props and paragraphs else 0)
    if spez is not None:
        left += (9 if left else 0) + 11.7 + (13 if spez["logos"] else 0)
        left += sum(6.6 + 4.2 * (_lines(r["wert"], round(40 * k)) - 1) for r in spez["zeilen"])
    right = sum(56 * scale_of(c, n) for n in images) + sum(40 * scale_of(c, n) for n in drawings)
    right += 5 * max(0, len(images) + len(drawings) - 1)
    return max(left, right)


def _with_groups(part: dict, rows: list[dict]) -> list[dict]:
    """Zeilen mit Gruppe: Gruppenbild (gbild) und Gruppen-Nummer (gid). Bis zur ersten Zeile mit eigenem Gruppenbild
    gilt das Gruppenbild der Tabelle."""
    image = part["bild"] if part.get("bild_links") else None
    gid, out = 0, []
    for i, row in enumerate(rows):
        if row.get("gruppe"):
            image, gid = row["gruppe"], (gid + 1 if i else gid)
        out.append({**row, "gbild": image, "gid": gid})
    return out


def _spans(rows: list[dict]) -> list[dict]:
    """Je Teilstück: erste Zeile einer Gruppe bekommt die Zahl ihrer Zeilen (rowspan), die übrigen 0. Wird eine
    Gruppe auf zwei Seiten geteilt, steht ihr Bild auf beiden."""
    out = [dict(r) for r in rows]
    i = 0
    while i < len(out):
        j = i
        while j + 1 < len(out) and out[j + 1]["gid"] == out[i]["gid"]:
            j += 1
        out[i]["gspan"] = j - i + 1
        for k in range(i + 1, j + 1):
            out[k]["gspan"] = 0
        i = j + 1
    return out


def _groups_mm(part: dict, rows: list[dict], row_mm) -> float:
    """Höhe der Zeilen; eine Gruppe mit Bild ist mindestens so hoch wie das Bild."""
    if not part.get("bild_links"):
        return sum(row_mm(r) for r in rows)
    total = 0.0
    for gid in dict.fromkeys(r["gid"] for r in rows):
        group = [r for r in rows if r["gid"] == gid]
        body = sum(row_mm(r) for r in group)
        total += max(body, TABLE_MIN_MM) if group[0]["gbild"] else body
    return total


def paginate(content: dict, editor: bool = False) -> list[dict]:
    """Bausteine in ihrer Reihenfolge auf A4-Seiten verteilen.

    Einleitung, Spezifikation, Anwendungsbilder und Bilder sind ganze Teile; passen sie nicht mehr, beginnen sie auf
    der nächsten Seite. Tabellen werden bei Bedarf zeilenweise geteilt („Fortsetzung“).
    Ergebnis: [{"teile": [{"typ": ..., "index": Baustein-Nr., ...}, ...]}, ...]
    editor: Live-Vorschau – die Einleitung erscheint auch leer (Platzhalter zeigt, wo der Text hinkommt).
    """
    c = normalized(content)
    pages: list[list[dict]] = [[]]
    used = 0.0

    def new_page():
        nonlocal used
        if pages[-1]:
            pages.append([])
        used = 0.0

    def place(part: dict, height: float):
        nonlocal used
        if used + height > PAGE_BODY_MM and pages[-1]:
            new_page()
        pages[-1].append(part)
        used += height + GAP_MM

    def place_table(part: dict, rows: list, row_mm):
        """Zeilen so weit wie möglich auf die aktuelle Seite, Rest mit „Fortsetzung“ auf die nächsten."""
        nonlocal used
        rows, piece = _with_groups(part, rows), 0
        while True:
            # Bild über der Tabelle nur beim ersten Teil
            head = ((TABLE_TITLE_MM if part["titel"] or part["zusatz"] else 0) + TABLE_HEAD_MM
                    + (BANNER_MM * scale_of(c, part["bild"]) if part["bild_oben"] and piece == 0 else 0))
            need = head + _groups_mm(part, rows, row_mm)
            if need <= PAGE_BODY_MM - used:
                pages[-1].append({**part, "zeilen": _spans(rows), "fortsetzung": piece > 0})
                used += need + TABLE_GAP_MM
                return
            fit, height = 0, head
            while fit < len(rows) and height + row_mm(rows[fit]) <= PAGE_BODY_MM - used:
                height += row_mm(rows[fit])
                fit += 1
            # Nicht zerreißen: kleine Tabellen (bis 6 Zeilen) ganz auf die nächste Seite, sonst mindestens
            # 3 Zeilen auf jeder Seite – außer die Tabelle passt nicht einmal auf eine leere Seite
            if pages[-1] and (len(rows) <= SPLIT_MIN_TABLE or fit < 3):
                fit = 0
            elif pages[-1] and len(rows) - fit < 3:
                fit = len(rows) - 3 if len(rows) - 3 >= 3 else 0
            if fit >= 3 or (not pages[-1] and fit >= 1):
                pages[-1].append({**part, "zeilen": _spans(rows[:fit]), "fortsetzung": piece > 0})
                rows, piece = rows[fit:], piece + 1
            elif not pages[-1]:  # nicht einmal eine Zeile passt auf eine leere Seite (sehr lange Texte)
                pages[-1].append({**part, "zeilen": _spans(rows[:1]), "fortsetzung": piece > 0})
                rows, piece = rows[1:], piece + 1
            new_page()
            if not rows:
                return

    props, badges = shown_properties(c), approval_badges(c)
    blocks = c["bloecke"]
    # Wie im Standard: Eigenschaften mit Namen („Spannung: 12-24V“) stehen in der Spezifikationstabelle,
    # Punkte ohne Namen („5 Jahre Garantie“) als Aufzählung unter dem Text. Ohne sichtbare Spezifikation alle oben.
    if any(b["typ"] == "spez" and b["sichtbar"] for b in blocks):
        given = {z.get("merkmal", "").strip().rstrip(":").casefold() for z in c["spez"]["zeilen"]}
        spec_rows = [{"merkmal": e["name"], "wert": e["wert"]} for e in props
                     if e.get("name") and e["name"].strip().rstrip(":").casefold() not in given] + c["spez"]["zeilen"]
        props = [e for e in props if not e.get("name")]
    else:
        spec_rows = c["spez"]["zeilen"]
    has_intro = editor or bool(c["einleitung"] or props or c["bilder_oben"])
    # Überschrift „Produkttyp - Serie / Spezifikationen“ steht, sobald Produkttyp oder Serie eingetragen sind
    has_spez = bool(spec_rows or badges or c["zeichnungen"] or c["kopf"]["titel"] or c["kopf"]["untertitel"]
                    or editor)
    joined = set()  # Spezifikation, die schon im Kopfbereich mit der Einleitung steht
    for index, block in enumerate(blocks):
        typ = block["typ"]
        if not block["sichtbar"] or index in joined:
            continue
        part, height = None, 0.0
        if (typ == "intro" and has_intro) or (typ == "spez" and has_spez):
            # Kopfbereich wie im Standard-Datenblatt: folgt die Spezifikation direkt auf die Einleitung (ohne neue
            # Seite), stehen beide links untereinander und die Bilder rechts über die ganze Höhe
            nxt = index + 1
            with_spez = typ == "spez" or (nxt < len(blocks) and blocks[nxt]["typ"] == "spez" and blocks[nxt]["sichtbar"]
                                          and not blocks[nxt]["neue_seite"] and has_spez)
            if typ == "intro" and with_spez:
                joined.add(nxt)
            spez = ({"zeilen": spec_rows, "logos": badges, "index": index if typ == "spez" else nxt}
                    if with_spez else None)
            intro = typ == "intro"
            part = {"typ": "kopfbereich", "intro_index": index if intro else None,
                    "einleitung": c["einleitung"] if intro else "", "eigenschaften": props if intro else [],
                    "bilder": c["bilder_oben"] if intro else [], "spez": spez,
                    "zeichnungen": c["zeichnungen"] if with_spez else []}
            height = _lead_mm(part["einleitung"], part["eigenschaften"], spez, part["bilder"], part["zeichnungen"], c)
        elif typ == "anwendung" and c["bilder_unten"]:
            part = {"typ": "anwendung", "bilder": c["bilder_unten"]}
            height = 62 * max(scale_of(c, n) for n in c["bilder_unten"])
        elif typ == "bild" and block.get("bild"):
            part = {"typ": "bild", "bild": block["bild"], "hoehe": block.get("hoehe", "M")}
            height = IMAGE_HEIGHTS[part["hoehe"]][1] * scale_of(c, block["bild"]) + 1.2
        elif typ == "tabelle" and (block.get("zeilen") or (editor and (block["titel"] or block["zusatz"] or block["bild"]))):
            # Live-Vorschau: Tabelle ohne Artikelzeilen schon mit Überschrift und Bild zeigen (Platzhalter-Zeile);
            # im Druck erscheint sie erst mit Zeilen
            part = {k: block[k] for k in ("titel", "zusatz", "bild", "spalten", "zeilenbilder", "zeilenbild_groesse")}
            groups = any(r.get("gruppe") for r in block["zeilen"])  # Gruppenbilder ab einzelnen Zeilen: immer links
            part.update(typ="tabelle", bild_links=(bool(block["bild"]) and block["bild_pos"] == "links") or groups,
                        bild_oben=bool(block["bild"]) and block["bild_pos"] == "oben" and not groups,
                        zeilen_bilder=any(r.get("bild") for r in block["zeilen"]),
                        farben=any(r.get("farbe") for r in block["zeilen"]))
        if part is None:
            continue
        part["index"] = index
        if block["neue_seite"]:
            new_page()
        if typ == "tabelle":
            place_table(part, block["zeilen"], _row_height(block))
        else:
            place(part, height)
    return [{"teile": p} for p in pages if p] or [{"teile": []}]


# ---------- Darstellung: Farbpunkte und farbiger Zusatz ----------

def color_dot(farbe: str):
    """Farbpunkt als kleines SVG (keine Inline-Styles wegen CSP): eine Farbe = Kreis, mehrere = Tortenstücke."""
    import math

    from markupsafe import Markup

    parts = [p for p in (valid_color(farbe) or "").split("/") if p]
    if not parts:
        return Markup("")
    edge = '<circle cx="10" cy="10" r="9.2" fill="none" stroke="#888" stroke-width="1"/>' \
        if any(p in ("weiss", "klar") for p in parts) else ""
    if len(parts) == 1:
        body = f'<circle cx="10" cy="10" r="9.5" fill="{COLOR_HEX[parts[0]]}"/>'
    else:
        body, step = "", 2 * math.pi / len(parts)
        for i, part in enumerate(parts):  # im Uhrzeigersinn ab 12 Uhr
            a0, a1 = -math.pi / 2 + i * step, -math.pi / 2 + (i + 1) * step
            x0, y0 = 10 + 9.5 * math.cos(a0), 10 + 9.5 * math.sin(a0)
            x1, y1 = 10 + 9.5 * math.cos(a1), 10 + 9.5 * math.sin(a1)
            body += (f'<path d="M10 10 L{x0:.2f} {y0:.2f} A9.5 9.5 0 {1 if step > math.pi else 0} 1 {x1:.2f} {y1:.2f} Z" '
                     f'fill="{COLOR_HEX[part]}"/>')
    title = "/".join(COLORS[p] for p in parts)
    return Markup(f'<svg class="color-dot" viewBox="0 0 20 20" width="12" height="12" role="img" aria-label="{title}">'
                  f'<title>{title}</title>{body}{edge}</svg>')


def color_word(text: str, farben: str):
    """Wort in mehreren Farben, wie „TRICOLOUR“ beim Spartan: gleich lange Abschnitte je Farbe."""
    from markupsafe import Markup, escape

    parts = [p for p in (valid_color(farben) or "").split("/") if p]
    text = (text or "").strip()
    if not text:
        return Markup("")
    if not parts:
        return Markup(f'<b class="tc">{escape(text)}</b>')
    n = len(parts)
    cuts = [round(len(text) * i / n) for i in range(n + 1)]
    spans = "".join(f'<span class="tc-{p}">{escape(text[cuts[i]:cuts[i + 1]])}</span>' for i, p in enumerate(parts))
    return Markup(f'<b class="tc">{spans}</b>')
