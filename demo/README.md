# Demo-Datensatz

Alles hier ist **fiktiv**: Firmen, Personen, Adressen und Mail-Domains
(ausschließlich `example.at`, `example.de`, `example.com`). Der Großhändler,
für den die Demo läuft, heißt **Alpenarmatur Handels GmbH (DEMO)**
(`alpenarmatur.example.at`, Innendienst Martina Gruber, Vertrieb Thomas
Berger). Geladen wird der Satz mit `python -m scripts.demo reset|run|tender`
(Bedienung und Drehbuch: [docs/DEMO.md](../docs/DEMO.md)).

## Die 12 Anfragen der Storyline (`inquiries/`)

Reihenfolge = Reihenfolge im Video. Vier sind unvollständig (04, 07, 11,
12); die Rückfrage-Mail wird als vorletzte Szene gezeigt (12).

| Nr | Datei | Kunde (fiktiv) | Demo-Moment | Endzustand nach `run` |
|----|-------|----------------|-------------|------------------------|
| 01 | `01_wasserverband_sonnleiten.eml` | Wasserverband Sonnleiten | Saubere E-Mail: 3 Positionen vollautomatisch zugeordnet und bepreist (10 % Stammrabatt), **Lieferadresse** erkannt und zerlegt | Zur Prüfung |
| 02 | `02_kessler_excel.eml` | Kessler Gebäudetechnik GmbH (DE) | **Feindliche Excel-Liste**: verbundene Titelzeilen, Zoll-Maße (3/4", 1 1/4"), Zwischensummen-Zeile, Werkstoff der Klappen nur in der Fußnote, Sammel-Liefertermin | Zur Prüfung, 5 Positionen automatisch |
| 03 | `03_brandl_pdf.eml` | Ingenieurbüro Brandl & Partner | **Natives PDF** (LV-Auszug) mit Betriebstemperaturen: „T-max 120 °C ≥ 90 °C ✓“ als Begründung, bei 140 °C Heißwasser wird die Klappe **ausgeschlossen** („T-max 120 °C < 140 °C ✗“) und die Position ehrlich nicht bepreist | Zur Prüfung, 1 Position offen |
| 04 | `04_moser_foto.eml` | Installationen Moser GmbH | **Foto einer handschriftlichen Liste** (OCR); bei der Absperrklappe fehlt der Werkstoff → Lücke + Rückfrage-Entwurf | Prüfung Angaben, Entwurf wartet |
| 05 | `05_brunner_rabattgruppe.eml` | Brunner Anlagenbau GmbH | **Rabattgruppe AKE 20 % ersetzt Stammrabatt 10 %**; die Edelstahl-Klappe fällt damit unter die **Mindestmarge 24 %** (Alarm, kein stilles Umpreisen) | Zur Prüfung, 1 Alarm |
| 06 | `06_steiner_nachbestellung.eml` | Haustechnik Steiner GmbH | **Rabatt-Historie**: „Kunde erhielt zuletzt 3× 8 % (dieser Artikel) — aktuell 12 %“ | Zur Prüfung, 2 Alarme |
| 07 | `07_steiner_wie_letztes_mal.eml` | Haustechnik Steiner GmbH | **„wie letztes Mal“**: Bezug auf das zuletzt gesendete Steiner-Angebot (H3) mit dessen Positionen; nichts wird geraten | Wartet (keine Positionen), Bezug verknüpft |
| 08 | `08_hofer_artikelnummern.eml` | Metallbau Hofer KG | **Artikelnummern**: `KH-25-40-14408` exakt → zugeordnet; `AK-80-16-GGG04` (Zahlendreher) → Vorschlag „Tippfehler?“, der zudem PN16 statt der genannten PN10 wäre → Auswahl bleibt beim Menschen | Zur Prüfung, 1 Auswahl offen |
| 09 | `09_gruber_weiterleitung_leitner.eml` | Leitner Heizungsbau GmbH | **Interne Weiterleitung** durch den Innendienst (Martina Gruber) → der Original-Kundin zugeordnet; `run` gibt frei und versendet, die Kundin antwortet „Anbei unsere Bestellung …“ → **Vorschlag „gewonnen“** | Versendet, Vorschlag sichtbar |
| 10 | `10_nordic_englisch.eml` | Nordic Process Solutions A/S | **Englische Anfrage** (Sprach-Hinweis „Kundenausgabe auf Englisch“: Rückfrage, Nachfassen, Angebotsmail und PDF gehen auf Englisch hinaus); `run` versendet und spult das Nachfassen 5 Tage vor: D3-Erinnerung fällig, D5-Kundenmail als Entwurf | Versendet, Nachfassen fällig |
| 11 | `11_sonnberg_plausibilitaet.eml` | Nahwärme Sonnberg GmbH | **Plausibilitätsfalle**: Kugelhahn DN150 mit Innengewinde → „Wert prüfen“, Rückfrage fragt nach statt still anzubieten | Prüfung Angaben, Entwurf wartet |
| 12 | `12_wagner_rueckfrage.eml` | Gebäudetechnik Wagner GmbH | **Die Rückfrage-Mail** (vorletzte Szene): Druckstufe und Werkstoff fehlen, Entwurf wartet auf Freigabe; danach optional die Kundenantwort (`demo reply`) | Prüfung Angaben, Entwurf wartet |

## Historie (`history/`)

Drei frühere Anfragen von Haustechnik Steiner, beim `reset` durch die
echte Pipeline geschickt und von Thomas Berger (Vertrieb, fiktiv)
freigegeben — mit dem damaligen Stammrabatt 8 %
(`preisregeln_historie.yaml`). Danach spielt der Reset
`preisregeln.yaml` ein: der Stammrabatt wird als neue Version 12 %.

| Datei | Ergebnis |
|-------|----------|
| `H1_steiner_lindenhof.eml` | gewonnen |
| `H2_steiner_seeblick.eml` | **verloren, Grund „Preis“** (Notiz: Mitbewerber 3 % günstiger) |
| `H3_steiner_kindergarten.eml` | gewonnen — das Angebot, auf das sich 07 bezieht |

Die Zeitstempel sind die des Reset-Laufs (heute): eine zurückdatierte
Historie bräuchte handgeschriebene Ereignisse, und die Zustandsmaschine
erlaubt nur echte Übergänge.

## Antworten (`replies/`)

Kommen erst zur Laufzeit in den Vorgang, weil sie auf *unsere*
Message-ID antworten (In-Reply-To wird beim Einspielen gesetzt):

- `09_leitner_bestellung.eml` — Bestellung auf das Angebot von 09
  (mit PDF-Anhang), `run`
- `12_wagner_antwort.eml` — Antwort auf die Rückfrage von 12:
  „PN16, Edelstahl 1.4408“, `python -m scripts.demo reply`

## Stammdaten und Preisregeln

- `kunden.csv` — 11 Kunden mit Domain und Kontakt, eingespielt mit dem
  echten Kundenimport (`scripts.import_customers`)
- `preisregeln_historie.yaml`, `preisregeln.yaml` — eingespielt mit dem
  echten Regel-Loader (`scripts.import_price_rules`, INSERT-only)
- Katalog = der Seed-Katalog (44 Artikel, Einkaufspreise,
  Rabattgruppen AKE/AKG/KHE, T-max 120 °C bei den Klappen)

## Ausschreibungen (`tender/`)

- `story.json` — drei echte, auf TED veröffentlichte Bekanntmachungen
  (Wiederverwendung frei, Beschluss 2011/833/EU)
- `eforms/*.xml` — deren eForms-XML, archiviert nur, wenn die
  Bekanntmachung noch keine hat
- Firmenprofil: `config/company_profile.demo.json` (nur kopiert, wenn
  `config/company_profile.json` fehlt)
- DEMO-Nachweise: fünf fiktive Einträge (ISO 9001, Haftpflicht,
  Registerauszug, Referenz, Hersteller-DVGW) als PDF mit Stempel
  „DEMO – fiktiv“ unter `evidence/demo/`. Nachweis-Check und
  Paket-Zusammenstellung markieren sie „DEMO-Nachweis — nicht
  einreichen“; ein Paket mit Demo-Nachweis kommt nie über die Freigabe.

## Aufzeichnungen (`recordings/`)

Die KI-Antworten eines Live-Laufs (kimi-k3, Extraktion v4, Rückfrage v1,
Klassifikation v1), abgelegt nach Aufgabe, Modell, Pack-Version und
SHA-256 der exakten Anfrage. `LLM_PROVIDER=recorded` spielt sie ab —
null Live-Aufrufe; eine fehlende Aufzeichnung lässt den Aufruf scheitern,
nie still live weiterlaufen. Jede Änderung an einer Demo-Mail (oder ein
im Video bearbeiteter Rückfrage-Entwurf) braucht eine neue Aufzeichnung
(docs/DEMO.md, „Neu aufzeichnen“).

## Englische Ausgabe (`en/`)

Dieselben zwölf Geschichten auf Englisch (seit 2026-09-27) — für ein
komplett englisches Demo-Video und englische Screenshots. Gleiche
Absender, Kunden, Daten, Artikelnummern, Stückzahlen, DN/PN/Werkstoffe
und Preise; Mail-Texte, Betreffs und Anhänge (Kessler-Excel, Brandl-LV-
PDF, Leitner-Bestell-PDF, Moser-Foto) in natürlichem Geschäftsenglisch.
Message-IDs sind eigene (`demo-en-…`), die deutschen Dateien bleiben
unverändert.

| Was | Deutsch (`demo/`) | Englisch (`demo/en/`) |
|-----|-------------------|------------------------|
| Anfragen | `inquiries/` | `en/inquiries/` (`04_moser_photo.eml`, `05_brunner_discount_group.eml`, … — Zuordnung Nr → Datei in `scripts/demo.py`, `STORY`) |
| Historie | `history/` | `en/history/` (gleiche Dateinamen) |
| Antworten | `replies/` | `en/replies/` (`09_leitner_order.eml`, `12_wagner_reply.eml`) |
| Preisregeln | `preisregeln*.yaml` | `en/price_rules.yaml`, `en/price_rules_history.yaml` — gleiche Kunden, Werte und Daten, englische Regelnamen („Standard discount Steiner“, „Discount group AKE Brunner“, „Margin floor stainless steel butterfly valves“) |
| Katalognamen | Seed-Katalog deutsch | `reset --lang en` benennt die 44 Seed-Artikel **an Ort und Stelle** um („Butterfly valve DN150 PN16 ductile iron“, „Ball valve DN25 PN40 stainless steel“); Artikelnummern, Attribute, Preise, IDs unverändert (`scripts/seed.py`, `CATALOG_TEXTS`) |
| Kunden, Ausschreibungen | `kunden.csv`, `tender/` | gemeinsam — Firmennamen, Bekanntmachungen und Kriterien sind Daten, keine Sprache |

**Spiegelung von Nr. 10:** im deutschen Satz ist 10 die englische
Anfrage; im englischen Satz ist `10_nordic_german.eml` eine **deutsche**
Anfrage desselben Kunden (gleiche Zahlen) — die Sprach-Erkennung zeigt so
auch im englischen Video einen Kontrast, und das Nachfassen ginge auf
Deutsch hinaus. Alle anderen englischen Mails erkennt der Eingang als
`en`, die Weiterleitung 09 („Forwarded message“ / „From:“) wird wie die
deutsche der Original-Kundin zugeordnet.

**Bedienung:** jeder Demo-Befehl nimmt `--lang de|en` (vor oder nach dem
Befehl; ersatzweise `DEMO_LANG` in der Umgebung, Standard `de`):

```bash
python -m scripts.demo reset --lang en      # englischer Katalog + Regeln + Historie
python -m scripts.demo run --lang en
python -m scripts.demo status               # meldet Sprache und geladene Ausgabe
python -m scripts.demo reply --lang en
```

Der Reset schreibt die geladene Ausgabe in die Daten selbst (die
Katalognamen); `run`, `load` und `reply` lehnen ab, wenn die gewählte
Sprache nicht die geladene ist (deutsche Mails gegen englische
Katalognamen ergäben gemischtsprachige Angebote) — erst `reset --lang …`.
`status` ohne `--lang` folgt der geladenen Ausgabe.

**Aufzeichnungen:** `recordings/` ist gemeinsam (Schlüssel = Hash des
exakten Anfragetexts) und enthält die aufgezeichneten Modellantworten
für beide Ausgaben (deutsch und englisch) — `scripts.demo --lang en`
läuft daher ohne API-Schlüssel durch. Ein Live-Lauf mit `LLM_RECORD_TO`
(docs/DEMO.md, „Neu aufzeichnen“, mit `--lang en`) ist erst nötig, wenn
Prompts, Modell oder englische Beispieltexte geändert werden.
`Demo starten.cmd` lädt weiterhin die deutsche Ausgabe.

## Erzeugen

`python -m scripts.author_demo_dataset` erzeugt beide Ausgaben
(`--lang de|en` für eine) — `inquiries/`, `history/` und `replies/`
byte-stabil neu (Excel, PDF und das Foto werden im Code gebaut; das Foto
nutzt die Windows-Schrift Segoe Print Bold). Ein Test vergleicht die
erzeugten Bytes mit den eingecheckten Dateien beider Ausgaben.
