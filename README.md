# Sales Assistant (Modul Preisliste)

Server-Anwendung zur Verarbeitung von Excel-Preislisten (.xlsx): Import, Prüfung, Kalkulation, Vorjahresvergleich, Export. Läuft auf dem eigenen Server unter `https://salesassistent.duckdns.org`, mit Anmeldung. Die KI (Ollama) ist optional und läuft auf demselben Server.

- **Handbuch (Bedienung, Betrieb, Technik): `docs/HANDBUCH.md`**
- Anforderungen: `docs/anforderungen-v2.md`
- Architektur und Plan (Phase 1, freigegeben): `docs/phase1-architektur.md`
- Betrieb, Backup, Wiederherstellung: `docs/betrieb.md`
- Lizenzen und Telemetrie der Abhängigkeiten: `docs/abhaengigkeiten.md`
- Design der Oberfläche: `docs/DESIGN.md`

## Stand

| Gruppe | Inhalt | Status |
|---|---|---|
| A | Grundprojekt, Login, Excel-Import, Spaltenerkennung | umgesetzt |
| B | Regelengine, Vergleich, Matching | umgesetzt |
| C | Ollama, Hintergrundjobs, UI | umgesetzt |
| D | Export, Deployment, Backup | umgesetzt |

## So arbeitet man damit (Sales Assistant → Preisliste)

Nach dem Login: Kachel-Startseite des **Sales Assistant**, Modul **Preisliste** öffnen.

1. **Hersteller einmal anlegen**: Name, Kürzel (z. B. RA), Faktor (VK = EK × 2,6). Die Kalkulationsregel entsteht
   automatisch. Optional: Hersteller schickt UVP (Händlerrabatt), Fremdwährung (Kurs), Prüfschwelle.
2. **Liste einspielen** (eine Datei für alles): Das Tool erkennt Hersteller, Spalten, Art der Liste (unsere
   EK/VK-Liste oder neue Herstellerliste), Währung, Kürzel in den Nummern und bei Herstellerlisten, wie viele
   unserer Artikel enthalten sind (Teilliste wird vorgeschlagen). Eine Prüfseite, ein Klick auf „Starten“.
   - Unsere Liste → wird die aktuelle EK/VK-Liste des Herstellers.
   - Herstellerliste → der Jahresabgleich startet automatisch, danach direkt das Ergebnis.
3. **Prüfen**: Es werden zuerst nur die Auffälligkeiten gezeigt (EK-Änderung ab Schwelle, VK unter EK, fehlende
   oder unklare Artikel, Fehler). Jeder VK ist unabhängig nachgerechnet. Einzelne Artikel lassen sich mit eigenem
   Faktor kalkulieren (gilt dauerhaft), geänderte Nummern per Auswahl oder KI-Vorschlag zuordnen. Mehrere Artikel
   lassen sich anhaken und gemeinsam bestätigen, anders kalkulieren oder **aus unserer Liste entfernen** (z. B. beim
   Hersteller entfallene Artikel; nachlesbar im Reiter „Entfernt“ und im Blatt „Entfernt“ der Excel-Liste).
   Bei „Zuordnung unklar“ zusätzlich wählbar: inaktiv setzen (0/1), Vorjahrespreis behalten, beim Hersteller anfragen
   (eigene Anfrageliste als Excel), richtigen Preis oder Sonderpreis eintragen.
4. **Abschließen** (optional mit „gültig ab“): ein Klick übernimmt die neuen EK/VK als aktuelle Liste und lädt die
   fertige Excel-Liste herunter. Zusätzlich: **Preisänderungsliste für Kunden** (nur geänderte VK, alt → neu, gültig ab).

Vertriebsdetails: allgemeine Rundung für alle Hersteller (EK kaufmännisch auf 2, VK aufgerundet auf 1 Nachkommastelle; wahlweise ,90),
Faktor VK/EK mit zwei Nachkommastellen,
Marge (Rohertrag in % vom VK) in Prüfung und Export, doppelte Artikelnummern (Herstellerliste oder unsere Liste) mit
gleichem Preis zählen einmal, mit unterschiedlichem Preis werden sie von Hand geprüft (Herstellerliste: Zeile wählen),
die neue Liste enthält jede Nummer nur einmal; gleiche Artikelnummer mit anderer Herstellerartikelnummer (6212 / 6212A)
ist eine eigene Version mit eigener Position, neue Versionen des Herstellers werden aufgenommen,
„entfällt“-Vermerke des Herstellers werden erkannt (alter Preis bleibt, Hinweis in der Prüfung),
Deckblätter werden übersprungen, eine allgemeine „Preis“-Spalte wird laut Hersteller-Einstellung als EK bzw. UVP gelesen,
Herstellerartikelnummer (Häkchen beim Hersteller; 4–5 Ziffern, ggf. 1–2 Buchstaben) wird als Spalte automatisch erkannt
und steht in der neuen Preisliste als eigene Spalte und vor der Bezeichnung („12345 Bezeichnung“).

Testdaten für den kompletten Ablauf: `beispiel-daten/` (erzeugt mit `python beispiel-daten/erzeuge_testdaten.py`),
automatisch durchgespielt in `tests/test_e2e_szenarien.py`.

## Datenblatt erstellen (Sales Assistant → Datenblatt erstellen)

Übersicht mit Suche (Titel, Artikelnummer) und „Neues Datenblatt“ (aus Hersteller-PDF oder leer).
Editor mit Live-Vorschau: links Bausteine (Eigenschaften, Aufzählung & Produktbilder, Spezifikationen mit automatischen
Zulassungslogos, Anwendungsbilder, beliebig viele Artikeltabellen, Zubehör und Bilder), rechts das A4-Blatt, das sich
bei jeder Eingabe aktualisiert (Zoom, Seitenwechsel). Bausteine und Zeilen per Ziehen oder Menü (⋯) sortieren,
einfügen, duplizieren, ausblenden, auf neuer Seite beginnen; Artikeltabelle mit Spaltenköpfen und Enter/Pfeil-Navigation;
Prüfliste „was fehlt noch“; Rückgängig (auch Strg+Z). Bilder hineinziehen und tauschen, Größe in der Vorschau an der Ecke ziehen (Zeilenbilder je Tabelle gemeinsam). Kopf- und Fußzeile sind fest.
Automatisches Speichern, Druck/PDF über den Browser.
**Aus Hersteller-Datenblatt erstellen:** PDF hochladen, der Baukasten wird automatisch gefüllt (Produktart als Titel, Serie, Beschreibung,
Technische Daten, Artikelnummern, Bilder), danach nur prüfen. Optional formuliert die lokale KI den Text. Hersteller
wird gewählt oder im PDF erkannt; der Admin pflegt ein Wörterbuch (Herstellerbegriff → unser Begriff, pro Hersteller)
und Design-Vorlagen (eure fertigen PDFs; das Tool liest Bild-Platzierung und Textstil ab und baut danach).
Fertige Datenblätter gibt Marketing oder der Admin frei; sie stehen dann für alle Benutzer in einer gemeinsamen Liste (mit Suche nach
Artikelnummer). Details: `docs/HANDBUCH.md`, Abschnitt 11.

## Vertriebswissen (Sales Assistant → Vertriebswissen)

Startseite als Mindmap über die volle Breite: links Hersteller (Firmengruppen zusammen), rechts Artikelgruppen mit
Serien, Mitte Karte. Anklicken lässt die Infos als Blasen um den Punkt erscheinen: Hersteller = Standard-Infos (seine
hinterlegten Artikelgruppen leuchten auf), danach Gruppe = Pfeil und nur die Infos dieser Gruppe beim Hersteller, nur
Gruppe = alle Infos der Gruppe (alle Hersteller). Einträge hängen automatisch hinter Überschrift-Blasen (z. B. „Kalkulation“; umbenennbar,
neue Einträge gleicher Art landen darunter). Blase anklicken = lesen, bearbeiten, löschen; „+ Info“ trägt direkt
ein, auf Wunsch mit PDF oder Outlook-E-Mail (.msg; Dateiname in der Blase öffnet sie, E-Mails werden direkt in der
App angezeigt). Gemeinsames Wissen zu Herstellern und Artikelgruppen: Mindestmengen, Bezugswege, Kalkulationshinweise,
Pflicht-Zubehör, Lieferzeiten. Frei eintippen; Art, Zuordnung und einheitliche Schreibweise erkennt das Tool mit festen
Regeln (keine KI). Steckbrief je Hersteller/Gruppe mit Angaben, Einträgen nach Art, Verknüpfungsbild und Verlauf.
Gemeinsame Herstellerliste (Hersteller aus allen Preislisten automatisch), jeder folgt nur dem, was ihn interessiert.
Alle dürfen ändern, jede Änderung mit Name und Zeitpunkt; private Einträge möglich. Bezugsregel je Hersteller („ab 36 Stück
oder Lagerware hier bestellen, sonst bei …“) mit Pfeil auf der Karte und Gegenrichtung beim Händler; Firmengruppen (Mutter/Tochter, z. B. EccoESG mit LED
Autolamps) als farbige Blase auf der Karte; feste Felder
(Lieferzeit, Pflicht-Zubehör mit Menge); Hinweise
erscheinen in Preisliste und Datenblatt-Editor. Prüffristen je Art, Zuständige, „Stimmt nicht mehr“ melden. Suche mit
Strg+K nach Einzelwörtern mit Synonymen, Liste der Suchen ohne Treffer. Startseite ist eine Karte aller Hersteller und
Artikelgruppen mit Verbindungen; Artikelvergleich je Gruppe (Punkte je Kriterium, Rang, erste Wahl). Details:
`docs/HANDBUCH.md`, Abschnitt 12.

## Benutzer und Sichtbarkeit

Ausnahmen: freigegebene Datenblätter und das Vertriebswissen sind gemeinsam (dort erscheinen die Namen der Hersteller
aller Benutzer). Sonst gilt: Fertig importierte Preislisten kann jeder Benutzer ansehen und
herunterladen, ändern und löschen nur der Besitzer. Jeder Benutzer sieht nur seine eigenen Hersteller, Regeln, Abgleiche und Vergleiche und pflegt sie
selbst. Name und Kürzel eines Herstellers sind pro Benutzer eindeutig (zwei Benutzer dürfen je einen „Strand“
haben). Administratoren sehen und bearbeiten alles, mit Benutzerspalte in den Übersichten. Fremde Inhalte
werden wie nicht vorhanden behandelt (404). Benutzer anlegen: Seite „Benutzer“ (nur Administratoren).

## Neue Artikel unterm Jahr

Menü „Neue Artikel“: Artikelnummern mit Kürzel einfügen (z. B. aus Excel: ST12345, optional Bezeichnung und EK).
Der Hersteller wird am Kürzel erkannt, der EK kommt aus der neuesten Herstellerliste (sonst aus der Zeile), der VK
aus der Standardregel bzw. der eigenen Kalkulation, mit Gegenrechnung. Alles erscheint zuerst in einer
Bestätigungsliste; erst nach Bestätigung kommen die Artikel in die aktuelle EK/VK-Liste des Herstellers.
Mehrdeutige Kürzel, doppelte oder schon vorhandene Artikel werden nicht aufgenommen.

## Entwicklung

```
python3 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/pytest                 # alle Tests ausser Belastungstest
.venv/bin/pytest -m slow -s      # Belastungstest 50.000 Zeilen
PREIS_COOKIE_SECURE=false .venv/bin/python -m backend.cli create-admin admin
PREIS_COOKIE_SECURE=false .venv/bin/uvicorn backend.main:app --port 8010
```

## Server (Testbetrieb parallel zur alten App)

Die App läuft auf `127.0.0.1:8010` und ist nur lokal auf dem Server erreichbar. nginx wird erst bei der Umstellung angepasst (Gruppe D).

```
cd ~/apps
git clone -b ccr-71bf8639-od7ces https://github.com/Hauusi/Preisliste.git preisliste
sudo bash preisliste/deploy/install.sh          # Swap, Modell, Bauen, Start, Admin anlegen
sudo bash preisliste/deploy/switch-nginx.sh     # Domain auf neue App umstellen, alte App stoppen
```

Update: `cd ~/apps/preisliste && git pull && sudo bash deploy/install.sh`

Ohne Modell oder ohne Ollama läuft die App trotzdem vollständig, die KI-Knöpfe werden dann ausgeblendet.

Zum Testen vom eigenen Rechner aus einen SSH-Tunnel öffnen und `http://localhost:8010` im Browser aufrufen (Chrome oder Firefox):

```
ssh -i ~/.ssh/id_ed25519_handy -L 8010:127.0.0.1:8010 root@62.238.39.31
```

Empfohlen vor dem Start von Ollama (der Server hat keinen Swap):

```
fallocate -l 4G /swapfile && chmod 600 /swapfile && mkswap /swapfile && swapon /swapfile
echo '/swapfile none swap sw 0 0' >> /etc/fstab
```

## Konfiguration

Umgebungsvariablen mit Präfix `PREIS_`, siehe `backend/config.py`. Wichtig: `PREIS_COOKIE_SECURE=true` im Betrieb (Standard).
Spaltenüberschriften für die Erkennung: `config/header_synonyms.yaml`.
KI: `PREIS_AI_PROVIDER` (`ollama`, `local`, `none`), `PREIS_OLLAMA_URL`, `PREIS_AI_MODEL` (Standard `llama3.2:3b`), `PREIS_AI_TIMEOUT_SECONDS`, `PREIS_AI_RETRIES`. Nur lokale Endpunkte werden akzeptiert.
