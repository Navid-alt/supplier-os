# Demo — Drehbuch und Bedienung

Acht Minuten, zwölf Anfragen, vier davon unvollständig — die
Rückfrage-Mail kommt als vorletzte Szene. Alle Daten sind fiktiv
(Datensatz und Zuordnung Datei → Moment: [demo/README.md](../demo/README.md)).
Die KI-Antworten sind aufgezeichnet: die Demo läuft ohne Live-Aufrufe,
ohne Internet für das Sprachmodell und liefert jedes Mal dasselbe
Ergebnis. **Keine Mail verlässt während der Demo das Haus** — alles
landet im Postausgang der Oberfläche.

## 1. Starten und stoppen

| Was | Wie |
|-----|-----|
| Demo starten | Doppelklick auf **`Demo starten.cmd`** im Projektordner |
| Demo-Daten frisch laden | Doppelklick auf **Demo zuruecksetzen.cmd**, Frage *„Demo-Daten zurücksetzen? (j/n)“* mit `j` beantworten |
| Demo stoppen | Doppelklick auf **`Demo stoppen.cmd`** (Daten bleiben erhalten) |
| Englische Ausgabe | Doppelklick auf **`Demo starten (EN).cmd`** bzw. **`Demo zuruecksetzen (EN).cmd`** — Abschnitt 6 |

`Demo starten.cmd` erledigt der Reihe nach:

1. prüft die `.env`: ohne `MAIL_SINK_DIR` startet nichts (bietet an, die
   Zeile einzutragen) — ist `SMTP_HOST` gesetzt, gingen sonst echte Mails
   hinaus
2. startet Docker Desktop, wenn Docker nicht läuft, und wartet
3. baut die Oberfläche, wenn sie fehlt oder veraltet ist
4. `docker compose up -d --build`, bringt die Datenbank auf den neuesten
   Stand (`alembic upgrade head`), wartet auf `/health/ready`
5. aktiviert die Zeitpläne (`scripts.start_chains`)
6. lädt die Demo-Daten, wenn noch keine da sind (Frage j/n) oder beim
   Aufruf mit `reset` — immer mit den **aufgezeichneten** KI-Antworten
7. öffnet einen Anmelde-Link im Standard-Browser (einmal verwendbar,
   15 Minuten gültig; der Link steht auch im Fenster)

### Einrichtung (einmalig, `.env`)

| Einstellung | Wert für die Demo-Box | Warum |
|-------------|-----------------------|-------|
| `MAIL_SINK_DIR` | `outbox` | Pflicht: jede Mail geht in den Postausgang statt per SMTP |
| `MAIL_SINK_FROM` | `angebote@alpenarmatur.example.at` | fiktiver Absender im Postausgang statt des echten Postfachs |
| `REVIEWER_EMAILS` | erste Adresse = Demo-Login, z. B. `vertrieb@alpenarmatur.example.at,…` | für Aufnahmen eine fiktive Adresse zuerst — sie steht oben rechts in der Oberfläche und als Empfänger der Nachfass-Erinnerung |
| `SECRET_KEY` | beliebig lang und zufällig | ohne ihn keine Anmelde-Links |
| `BASE_URL` | `http://localhost:8000` | die Demo verweigert Kundenboxen (`https://`) |
| `IMAP_HOST` | leer lassen | sonst erscheinen echte Postfach-Mails mitten in der Demo |
| `INTERNAL_DOMAINS` | nicht nötig | die Demo nutzt `alpenarmatur.example.at` für die Weiterleitung (09) nur im eigenen Lauf |
| `LLM_*` | nicht nötig | die Demo setzt `LLM_PROVIDER=recorded` selbst |

### Von Hand (dieselben Schritte wie das Skript)

```bash
docker compose exec -T -e LLM_PROVIDER=recorded -e LLM_RECORDINGS_DIR=demo/recordings \
    -e LLM_MODEL=kimi-k3 api python -m scripts.demo reset    # löschen, Stammdaten, Historie
docker compose exec -T -e LLM_PROVIDER=recorded -e LLM_RECORDINGS_DIR=demo/recordings \
    -e LLM_MODEL=kimi-k3 api python -m scripts.demo run      # 12 Anfragen + Lebenszyklus
docker compose exec -T api python -m scripts.demo tender     # Ausschreibungs-Szene
docker compose exec -T api python -m scripts.demo status     # Übersicht (--json für Werkzeuge)
docker compose exec -T api python -m scripts.demo outbox     # Postausgang
docker compose exec -T -e LLM_PROVIDER=recorded -e LLM_RECORDINGS_DIR=demo/recordings \
    -e LLM_MODEL=kimi-k3 api python -m scripts.demo reply    # Kundenantwort auf die Rückfrage (12)
docker compose exec -T api python -m scripts.login_link vertrieb@alpenarmatur.example.at
```

- `reset` löscht **nur die Vorgangsseite** (Anfragen, Angebote,
  Rückfragen, Nachfassen, Korrekturen, Kunden, Preisregeln) — wie
  `make seed`. Ausschreibungen, Katalog-Importe, die Nachweis-Bibliothek,
  Golden Cases, Eval-Läufe und Kennzahlen-Archive bleiben unberührt.
  Die Mails der gelöschten Vorgänge verschwinden aus dem Postausgang.
- `run` ist wiederholbar: was schon verarbeitet ist, bleibt, wie es ist.
- `load` legt nur die 12 Mails ab (Status „Eingegangen“), ohne sie zu
  verarbeiten.

### Schutz vor Echtdaten

`reset`, `load`, `run` und `tender` brechen ab (Exit-Code 2), wenn die
Datenbank nach Produktion aussieht:

- der Datenbankname enthält `prod`, `live`, `kunde`, `customer` oder `pilot`
- `BASE_URL` ist `https://` oder `SHADOW_MODE` ist aktiv
- (`reset`) es gibt Vorgänge mit echten Absendern — erlaubt sind nur
  `example.*`, `*.example`, `*.test`, `*.invalid`
- ein anderer aktiver Katalog ist neuer als der Demo-Katalog (die
  Zuordnung liefe gegen ihn)

`--force` übergeht diese Prüfungen — nur, wenn es wirklich die
Demo-Datenbank ist. **Ohne aktiven Mail-Sink läuft kein Demo-Befehl,
auch nicht mit `--force`.** Das Start-Skript erzwingt nie etwas.

## 2. Drehbuch (8 Minuten)

Anmelden über den Link, dann der Reihe nach. Die Nummern sind die der
Anfragen (demo/README.md); `status --json` liefert die Vorgangs-IDs.

| Zeit | Szene | Klicken | Sagen |
|------|-------|---------|-------|
| 0:00 | **Posteingang** | Startseite | „Ein Vormittag im Innendienst: zwölf Anfragen — Mail, Excel, PDF, ein Handyfoto. Alles an einem Ort, mit Status und Hinweisen.“ |
| 0:20 | **01 Wasserverband** — saubere Mail | Vorgang öffnen, Positionen, Zuordnung aufklappen, Preisdetails, Lieferadresse; zum Schluss **„Freigeben & senden“** | „Jede Position ist automatisch dem Katalog zugeordnet — mit Begründung: DN, PN, Werkstoff, Anschluss geprüft. Preis mit Stammrabatt, Lieferadresse erkannt. Ein Klick: Angebot als PDF versendet.“ |
| 1:00 | **02 Kessler** — feindliche Excel | Original links, Anhang zeigen; Positionen rechts | „Eine Excel-Liste, wie sie wirklich kommt: Titelzeilen, Zoll-Maße, Zwischensumme, der Werkstoff steht nur in der Fußnote. Fünf Positionen, alle richtig gelesen.“ |
| 1:25 | **03 Brandl** — PDF mit Temperaturen | Position 1 (T-max ✓), Position 2 (ausgeschlossen) | „Das Planungsbüro schreibt 140 Grad Heißwasser. Unsere Klappe hält 120 Grad — ausgeschlossen, mit Begründung. Lieber eine offene Position als ein falsches Angebot.“ |
| 2:00 | **04 Moser** — Foto vom Zettel | Original (Foto), Lückenliste | „Ein Monteur fotografiert seinen Zettel. Texterkennung liest ihn. Bei der Klappe fehlt der Werkstoff — die Rückfrage ist schon vorbereitet.“ |
| 2:25 | **05 Brunner** — Rabattgruppe + Marge | Preisdetails Position 1 | „Sonderkondition: Rabattgruppe AKE mit 20 % ersetzt den Stammrabatt — nicht zusätzlich. Und das System meldet: Marge unter 24 %. Freigeben muss ein Mensch.“ |
| 3:00 | **06 Steiner** — Rabatt-Historie | Preisdetails | „Der Kunde bekam die letzten drei Male 8 %, jetzt stehen 12 % drin. Das System merkt sich, was wirklich rausging.“ |
| 3:25 | **07 Steiner** — „wie letztes Mal“ | Eingangsbereich: Bezug | „‚Bitte dasselbe wie letztes Mal.‘ Das System findet das zuletzt gesendete Angebot und zeigt die Positionen — geraten wird nichts.“ |
| 3:45 | **08 Hofer** — Artikelnummern | Zuordnung beider Positionen | „Artikelnummer exakt: sofort zugeordnet. In der zweiten ein Zahlendreher — das System schlägt den Artikel vor, sieht aber: der wäre PN16, der Kunde schreibt PN10. Hier entscheidet der Mensch.“ |
| 4:10 | **09 Leitner** — Weiterleitung + Bestellung | Eingang: „weitergeleitet von …“; oben der Vorschlag | „Die Kollegin leitet weiter — zugeordnet wird der Originalkundin. Angebot ist raus, die Kundin bestellt: das System schlägt ‚gewonnen‘ vor, ein Klick bestätigt.“ |
| 4:40 | **10 Nordic** — Englisch + Nachfassen | Eingang (Sprache Englisch); Abschnitt Nachfassen | „Englische Anfrage — erkannt und markiert. Nach dem Versand fasst das System nach Plan nach: Erinnerung am Tag 3, Kundenmail am Tag 5 — jede erst nach Freigabe.“ |
| 5:05 | **Verloren mit Grund** | Posteingang: Steiner „Seeblick“ (H2) | „Verlorene Angebote bekommen einen Grund — hier: Preis. Daraus lernen die Kennzahlen.“ |
| 5:15 | **Ausschreibungen** | „Ausschreibungen“, Verfahren enercity öffnen | „Der Ausschreibungs-Radar findet passende öffentliche Aufträge. Der Nachweis-Check prüft jede Anforderung gegen die eigene Nachweis-Bibliothek: ISO 9001 vorhanden, die Referenz reicht nicht — DN 300 statt 500. Die Nachweise hier sind DEMO-Nachweise und klar so markiert.“ |
| 6:10 | **Kennzahlen** | „Kennzahlen“, Zeitraum = aktueller Monat, „PDF-Bericht“ | „Messbar statt gefühlt: Zeit bis zum Angebot, Automatik-Quote, Preis-Schutz. Einmal im Monat als PDF für die Geschäftsführung.“ |
| 6:40 | **11 Sonnberg** — Plausibilitätsfalle | Lückenliste „Wert prüfen“ | „Kugelhahn DN150 mit Innengewinde — gibt es so nicht. Das System fragt nach, statt still irgendetwas anzubieten.“ |
| 6:55 | **12 Wagner — die Rückfrage-Mail** *(vorletzte Szene)* | Lückenliste, Abschnitt Rückfragen: Entwurf lesen, **„Freigeben & senden“**, dann „Postausgang“ | „Druckstufe und Werkstoff fehlen. Das System hat die Frage schon formuliert — in Ihrem Ton, für beide Positionen. Ein Klick, und sie ist beim Kunden.“ |
| 7:40 | **Finale** | *(optional vorher `scripts.demo reply`)* Vorgang 12 neu laden | „Der Kunde antwortet — die Antwort landet im selben Vorgang, wird eingearbeitet, zugeordnet, bepreist. Angebot fertig zur Freigabe.“ |

Den Rückfrage-Entwurf von 12 im Video **nicht bearbeiten**: die
aufgezeichnete Kundenantwort passt nur zum unveränderten Text. Für das
Finale nach „Freigeben & senden“ warten, bis der Status „gesendet“ zeigt
(der Worker verschickt in den Postausgang), dann `reply` ausführen.

## 3. Was die Demo bewusst NICHT tut

- Keine echte Mail: alle Mails (Angebote, Rückfragen, Nachfassen,
  Erinnerungen) stehen im Postausgang.
- Keine Rückdatierung: die Steiner-Historie trägt die Zeit des Resets.
- DEMO-Nachweise nie einreichen: sie sind im Nachweis-Check rot markiert,
  und ein Angebotspaket mit einem Demo-Nachweis kommt nie über die
  Freigabe (die Paketprüfung meldet eine Lücke). Dasselbe gilt für das
  Paket eines Demo-Verfahrens: es nennt die fiktive Firma
  (Bieteradresse, Erklärungen), die Paketprüfung meldet
  „DEMO-Firmenprofil — nicht einreichen“.
- Keine Demo-Fakten in echten Verfahren: das fiktive Firmenprofil und
  die DEMO-Nachweise gelten nur für die Verfahren, die `tender` als
  Demo markiert (deren Verdikt beginnt mit „DEMO —“). Das echte
  Firmenprofil (`config/company_profile.json`) schreibt die Demo nie;
  jedes andere Verfahren derselben Box sieht weder Demo-Profil noch
  DEMO-Nachweise.
- Die Ausschreibungen sind echte TED-Bekanntmachungen mit echten
  Fristen. Ihre eForms-XML liegt im Repository (`demo/tender/eforms/`);
  eine frische Demo-Box, deren Radar nie lief, legt die Bekanntmachung
  daraus an. Nach Fristablauf zeigt der Nachweis-Check den Stand zur Frist
  („abgelaufen“) — mit laufendem Radar (`TENDER_SOURCES`) kommen neue.

## 4. Neu aufzeichnen (nur wenn Demo-Mails geändert werden)

Die Aufzeichnungen sind an den exakten Text jeder Anfrage gebunden. Nach
einer Änderung an `demo/` (oder an einem Prompt-Pack) einmal live laufen
lassen, mit Moonshot-Zugang in der `.env`:

```bash
docker compose exec -T -e LLM_RECORD_TO=demo/recordings api python -m scripts.demo reset
docker compose exec -T -e LLM_RECORD_TO=demo/recordings api python -m scripts.demo run
docker compose exec -T -e LLM_RECORD_TO=demo/recordings api python -m scripts.demo reply --approve
```

Bei Rate-Limits (429) wartet der Lauf selbst mindestens zwei Minuten und
versucht es erneut. Danach mit `LLM_PROVIDER=recorded` prüfen (Abschnitt 1),
`status` muss bei allen zwölf ✓ zeigen und nur „recorded“-Aufrufe.
Das Foto (04) wird im Container per Tesseract gelesen — immer im
Container aufzeichnen, nie auf dem Windows-Host.

### Demo-Video aufnehmen

`demo/record_video.py` nimmt die Demo aus dem laufenden System auf
(installiertes Chrome, 1920×1080, Einblendungen, Zeiger). Eigene
Umgebung, nie im Produkt-Image:

```bash
py -3.11 -m venv .venv-video
.venv-video\Scripts\pip install -r demo/requirements-video.txt
.venv-video\Scripts\python -m playwright install ffmpeg
.venv-video\Scripts\python demo/record_video.py --out Supplier-OS-Demo.mp4
.venv-video\Scripts\python demo/record_video.py --lang en --out Supplier-OS-Demo-en.mp4
```

Vor jeder Aufnahme `Demo zuruecksetzen.cmd` (die Szenen 1, 15 und 16
verändern die Daten). `--lang en` übersetzt nur die Einblendungen und
die Titelkarten — die Oberfläche bleibt deutsch. `--shots ORDNER` macht
statt des Videos einen Screenshot je Szene (Probelauf). Die vollständig
englische Aufnahme (englische Oberfläche und englischer Datensatz):
Abschnitt 6.

### Saubere Screenshots (ohne Einblendungen)

`demo/screenshots.py` macht aus dem laufenden System die 15 Demo-Momente
als 1920×1080-Bilder ohne Einblendung, Zeiger und Markierung — für
Folien und Website. Die Szenen sind nur lesend (kein Freigabe-Klick),
der Datensatz bleibt danach unverändert:

```bash
.venv-video\Scripts\python demo/screenshots.py --out shots\de
.venv-video\Scripts\python demo/screenshots.py --only 3,12 --out shots\de
```

Dateien `01_inbox.png` … `15_quote_pdf.png` (Posteingang, saubere
Anfrage, Zuordnung mit Begründung, Temperatur-Ausschluss, Preis-Alarme,
Rabatt-Historie, Zahlendreher, Weiterleitung + Bestellvorschlag,
Rückfrage-Entwurf, Foto-OCR-Lückenliste, Ausschreibungsliste,
Nachweis-Check, Kennzahlen, Postausgang, Angebots-PDF).

## 5. Fehlerbehebung

| Problem | Lösung |
|---------|--------|
| **Docker startet nicht** | Schritt für Schritt: (1) Docker Desktop beenden (Wal-Symbol unten rechts → *Quit Docker Desktop*); (2) PowerShell: `wsl --shutdown`; (3) Docker Desktop neu starten, 1–2 Minuten warten, `Demo starten.cmd` erneut; (4) hilft das nicht: Windows neu starten. |
| „Das System meldet sich nicht bereit“ | `docker compose logs --tail 50 api worker` ansehen; oft läuft der Worker noch nicht — 30 Sekunden warten, erneut starten. |
| „Ports im Netzwerk freigegeben“ | gewollt: jeder Port muss an `127.0.0.1`/`[::1]` hängen, sonst erreicht jedes Gerät im selben WLAN Redis (Codeausführung im Worker) und die Datenbank. Lokale Änderungen an `docker-compose.override.yml` zurücknehmen (`git checkout docker-compose.override.yml`). |
| Port 8000 belegt | ein anderes Programm (alte Demo, Entwicklungsserver) beenden, dann neu starten. |
| Anmelde-Link „abgelaufen“ oder „bereits verwendet“ | Links gelten einmal und 15 Minuten: `Demo starten.cmd` erneut oder `scripts.login_link` (Abschnitt 1). |
| „Keine Aufzeichnung für task=…“ | eine Demo-Mail wurde geändert, der Rückfrage-Entwurf von 12 bearbeitet oder ein anderes Modell/Pack ist eingestellt → `reset` + `run` mit unveränderten Dateien, sonst neu aufzeichnen (Abschnitt 4). Der Rest der Demo läuft weiter; betroffene Vorgänge bleiben in ihrer Stufe. |
| Postausgang leer / „Mail-Sink ist nicht aktiv“ | `MAIL_SINK_DIR=outbox` in `.env`, dann `Demo starten.cmd` (die Container übernehmen die `.env` beim Neustart). |
| „Abbruch — diese Datenbank sieht nicht nach einer Demo-Box aus“ | gewollt (Abschnitt 1, Schutz). Auf einer echten Demo-Box die genannten Gründe beheben; `--force` nur in voller Absicht. |
| Oberfläche zeigt alten Stand | im Ordner `ui`: `npm install` und `npm run build`, dann Browser neu laden. |
| Ausschreibung fehlt | `scripts.demo tender` legt eine Bekanntmachung, die der Radar nie abgerufen hat, aus ihrer eForms-XML unter `demo/tender/eforms/` an. Fehlt auch die, meldet es „FEHLER …“ mit Exit-Code 1 (Startskript: „meldete Fehler“) — Datei aus dem Repository wiederherstellen. |
| Oberfläche bleibt deutsch trotz `(EN)` | oben rechts den Umschalter **DE · EN** anklicken (die Wahl bleibt im Browser gespeichert), oder `http://localhost:8000/?lang=en` aufrufen. Der Anmelde-Link trägt `?lang=en`; leitet der Server ihn ohne diesen Parameter weiter, greift erst der Umschalter. |
| `demo/screenshots.py --check` meldet Reste | die genannten Zeichenketten sind Oberflächen-Texte ohne englische Fassung (`ui/src/i18n/`). Kundendaten, echte Bekanntmachungen und Katalognamen zählen nicht — sie stehen getrennt in `leftovers.json`. |

## 6. Englische Ausgabe (English edition)

Deutsch ist und bleibt die Standardsprache des Produkts (DACH-Markt).
Die englische Ausgabe ist ein Schalter mit drei Ebenen — jede für sich
nutzbar:

| Ebene | Wie | Was sie tut |
|-------|-----|-------------|
| Oberfläche | `http://localhost:8000/?lang=en` einmal aufrufen oder oben rechts **DE · EN** — die Wahl bleibt im Browser (localStorage) | alle Beschriftungen, Statusnamen, Datums- und Geldformate; Begründungen und Regelnamen aus dem System werden bei der Anzeige übersetzt (feste Wortliste, keine freie Umformulierung). Zurück mit `?lang=de` oder dem Umschalter |
| Kundensprache | automatisch: `inquiry.language` (beim Eingang erkannt) | Rückfrage-Entwürfe, Nachfass-Mails, Angebots-Mail und Angebots-PDF in der Sprache des Kunden (`en` → Englisch, sonst Deutsch). Interne Mails an das eigene Team (D3-Erinnerung, D20-Eskalation) bleiben deutsch |
| Demo-Datensatz | `python -m scripts.demo --lang en reset` / `run` / `tender` (bzw. `Demo starten (EN).cmd`) | dieselbe Storyline mit zwölf englischen Anfragen; Vorgang 10 ist dort die **deutsche** Anfrage (Sprach-Hinweis, Nachfassen in der Kundensprache) |

`Demo starten (EN).cmd` ist das deutsche Startskript mit `-Lang en`:
alle Demo-Befehle laufen mit `--lang en`, der Anmelde-Link öffnet mit
`?lang=en`. `Demo zuruecksetzen (EN).cmd` lädt den englischen Datensatz
neu (Frage j/n). Die deutschen Launcher, Aufnahmen und Screenshots
bleiben unverändert.

### Video und Screenshots auf Englisch

```bash
# Video: englische Oberfläche, englischer Datensatz, englische Einblendungen
.venv-video\Scripts\python demo/record_video.py --ui en --data en --out Supplier-OS-Demo-en.mp4
# Screenshots dazu, mit Prüfung auf übrig gebliebene deutsche Oberflächen-Texte
.venv-video\Scripts\python demo/screenshots.py --ui en --data en --check --out shots\en
```

- `--ui` (Oberfläche) folgt `--data`, `--lang` (Einblendungen) folgt
  `--ui`, solange nichts anderes angegeben ist: `--data en` allein
  ergibt die vollständig englische Aufnahme, `--lang en` allein die
  bisherige (englische Einblendungen auf deutscher Oberfläche).
- Nach der Anmeldung ruft der Rekorder einmal `/?lang=en` auf; der
  Browser der Aufnahme merkt sich die Wahl. Die Titelkarte sagt für
  jede Kombination ehrlich, was zu sehen ist („German is the product's
  default language; shown here in English“).
- `--data en` gibt die Kundenantwort der Szene 16 mit `--lang en` ein
  und tauscht die Einblendung der Szene 10 („German inquiry detected.“ /
  „Follow-ups go out in the customer's language.“).
- `--check` sammelt nach jedem Screenshot den sichtbaren Text und listet,
  was auf der englischen Oberfläche noch deutsch aussieht (Umlaute, ß,
  häufige deutsche Wörter). Artikelnummern, Zahlen, Adressen und Daten
  (Kundenmails, Betreffs, echte Bekanntmachungen, Kriterien-Zitate,
  Katalognamen) werden getrennt gezählt; Exit-Code 1, wenn
  Oberflächen-Reste bleiben. Ergebnis in `shots\en\leftovers.json`.

### Was deutsch bleibt — und warum

- **Echte Ausschreibungen**: Titel, Auftraggeber und Kriterien-Zitate
  sind wörtlich aus den Bekanntmachungen (TED, DÖE, Kerndaten). Das
  System übersetzt Publikationen nie — Verdikt, Nachweis-Status und
  Begründungen erscheinen englisch, das Zitat bleibt, wie veröffentlicht.
- **Interne Mails** (D3-Erinnerung an den Innendienst, D20-Eskalation
  an den Vertriebsleiter) gehen an das eigene, deutschsprachige Team.
- **Katalognamen** kommen aus dem Katalog-Import des Kunden.
- **Aufgezeichnete KI-Antworten** sind an den exakten Text jeder Anfrage
  gebunden: der englische Datensatz hat seine eigenen Aufzeichnungen
  unter `demo/recordings/` (Abschnitt 4 gilt je Datensatz).
