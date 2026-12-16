# Video-Plan — automatisierte Aufnahme (Playwright, installiertes Chrome)

Ziel: ~8 Minuten, 1920×1080, deutsche Einblendungen (höchstens zwei
kurze Zeilen je Szene). Drehbuch mit Sprechtext: [docs/DEMO.md](../docs/DEMO.md).
Die Rückfrage-Mail (Szene 15) ist die vorletzte Szene.

## Vorbereitung (vor jeder Aufnahme)

1. `"Demo starten.cmd" reset` → Frage mit `j` beantworten (frische
   Demo-Daten, aufgezeichnete KI-Antworten). Für die Aufnahme als ersten
   Eintrag in `REVIEWER_EMAILS` eine fiktive Adresse setzen, z. B.
   `vertrieb@alpenarmatur.example.at`, und `MAIL_SINK_FROM` setzen
   (docs/DEMO.md, Einrichtung) — sonst stehen echte Adressen im Bild.
2. IDs holen (JSON, UTF-8):
   ```
   docker compose exec -T api python -m scripts.demo status --json
   ```
   - `inquiries["01"].id` … `inquiries["12"].id` — die zwölf Vorgänge
   - `history["H2"].id` — das verlorene Steiner-Angebot
   - `tender[0].id` — enercity „Material für Rohwasserleitung“
     (Hauptbeispiel, `rolle` beginnt mit „Hauptbeispiel“)
   - `loaded` muss `true` sein, jede Zeile `status == expected`
3. Anmelde-Link (einmal verwendbar, 15 min):
   ```
   docker compose exec -T api python -m scripts.login_link <erste REVIEWER_EMAILS-Adresse>
   ```
   erste Ausgabezeile = URL; Playwright navigiert dorthin (setzt das
   Sitzungs-Cookie, leitet auf `/` weiter).
4. Browser: installiertes Chrome (`channel: "chrome"`), Viewport
   1920×1080, `deviceScaleFactor` 1, Sprache `de-AT`, Zeitzone
   `Europe/Vienna`. Nach jeder Navigation auf `networkidle` warten, dann
   die Einblendung zeigen.

Stabile Selektoren (data-testid): `nav-inbox`, `nav-tenders`,
`nav-nachweise`, `nav-kpis`, `nav-outbox`, `inbox-row` (+
`data-inquiry-id`), `worklist`, `review-subject`, `intake-panel`,
`gap-panel`, `original-inquiry`, `delivery-address`, `position-card`
(+ `data-line-no`), `candidate` (+ `data-layer`, `data-chosen`),
`price-details`, `quote-total`, `approve-quote`, `reply-proposal`
(+ `data-proposal`), `clarifications`, `clarification` (+ `data-status`),
`approve-clarification`, `followups`, `tender-row` (+ `data-procedure-id`),
`verdict`, `nachweis-check`, `nachweis-entry` (+ `data-status`),
`demo-evidence-warning`, `kpi-period`, `kpi-report-pdf`, `outbox-row`
(+ `data-kind`).

Scrollen: `locator.scrollIntoViewIfNeeded()` auf den genannten
Selektor, dann 2–4 s stehen lassen. Aufklappen der Zuordnung:
`[data-testid=position-card] details > summary` anklicken, wenn
`[data-testid=candidate]` nicht sichtbar ist.

## Szenen

| # | Zeit | Route | Aktionen (Selektoren) | Einblendung |
|---|------|-------|------------------------|-------------|
| 0 | 0:00–0:20 | `/` | warten auf `[data-testid=inbox-row]`; langsam bis `[data-testid=worklist]` scrollen | Ein Vormittag im Innendienst: 12 Anfragen.<br>Mail, Excel, PDF und Foto — alles an einem Ort. |
| 1 | 0:20–1:00 | `/inquiries/{01}` | `[data-testid=position-card][data-line-no="1"]` → `[data-testid=candidate][data-chosen=true]`; `[data-testid=price-details]`; `[data-testid=delivery-address]`; `[data-testid=quote-total]`; zum Schluss Klick `[data-testid=approve-quote]`, warten bis `[data-testid=review-subject]` + Status „sent“ im Kopf | Automatisch zugeordnet und bepreist.<br>Jede Position mit Begründung. |
| 1b | (0:50) | — | nach dem Klick | Ein Klick: Angebot als PDF versendet. |
| 2 | 1:00–1:25 | `/inquiries/{02}` | `[data-testid=original-inquiry]` (Anhang-Zeile), dann `[data-testid=position-card]` 1…5 | Chaotische Excel-Liste: Zoll-Maße, Fußnoten.<br>Fünf Positionen, alle richtig gelesen. |
| 3 | 1:25–2:00 | `/inquiries/{03}` | `[data-testid=position-card][data-line-no="1"] [data-testid=candidate]` (T-max ✓), dann `[data-line-no="2"] [data-testid=candidate][data-layer=ausgeschlossen]` | 140 °C Heißwasser — die Klappe hält 120 °C.<br>Ausgeschlossen statt falsch angeboten. |
| 4 | 2:00–2:25 | `/inquiries/{04}` | `[data-testid=original-inquiry]` (Foto-Anhang anklicken öffnet es in neuem Tab — nicht nötig, Liste zeigen), `[data-testid=gap-panel]` | Foto vom Zettel des Monteurs, per OCR gelesen.<br>Werkstoff fehlt — Rückfrage vorbereitet. |
| 5 | 2:25–3:00 | `/inquiries/{05}` | `[data-testid=position-card][data-line-no="1"] [data-testid=price-details]` | Rabattgruppe AKE ersetzt den Stammrabatt.<br>Marge unter 24 % — ein Mensch gibt frei. |
| 6 | 3:00–3:25 | `/inquiries/{06}` | `[data-testid=position-card][data-line-no="1"] [data-testid=price-details]` | Kunde erhielt zuletzt 3× 8 % — jetzt 12 %.<br>Das System merkt es sich. |
| 7 | 3:25–3:45 | `/inquiries/{07}` | `[data-testid=intake-panel]` (Bezug mit altem Angebot) | „Wie letztes Mal“: das letzte Angebot gefunden.<br>Positionen zum Übernehmen, nichts geraten. |
| 8 | 3:45–4:10 | `/inquiries/{08}` | Position 1 `[data-testid=candidate][data-layer=artikelnummer]`; Position 2 alle `[data-testid=candidate]` | Artikelnummer exakt: sofort zugeordnet.<br>Zahlendreher: Vorschlag — der Mensch entscheidet. |
| 9 | 4:10–4:40 | `/inquiries/{09}` | `[data-testid=intake-panel]` („weitergeleitet von …“), `[data-testid=reply-proposal][data-proposal=won]` — **nicht** bestätigen | Weitergeleitet vom Innendienst — der Kundin zugeordnet.<br>Kundin bestellt: Vorschlag „gewonnen“. |
| 10 | 4:40–5:05 | `/inquiries/{10}` | `[data-testid=intake-panel]` (Sprache Englisch), `[data-testid=followups]` | Englische Anfrage erkannt.<br>Nachfassen nach Plan — jede Kundenmail mit Freigabe. |
| 11 | 5:05–5:15 | `/inquiries/{H2}` | `[data-testid=review-subject]` (Kopfzeile mit Verlustgrund) | Verloren — mit Grund.<br>Daraus lernen die Kennzahlen. |
| 12 | 5:15–6:10 | `/tenders` → `/tenders/{tender0}` | `[data-testid=tender-row][data-procedure-id="{tender0}"]` klicken; `[data-testid=verdict]`; `[data-testid=demo-evidence-warning]`; `[data-testid=nachweis-entry][data-status=gedeckt]`, `[data-status=fehlt]`; kurz `[data-testid=nav-nachweise]` | Ausschreibungen: Nachweis-Check gegen die eigene Bibliothek.<br>DEMO-Nachweise sind klar markiert. |
| 13 | 6:10–6:40 | `/kpis` | `[data-testid=kpi-period]` auf den aktuellen Monat (`YYYY-MM`) setzen; Karten scrollen; `[data-testid=kpi-report-pdf]` klicken → neuer Tab (PDF) 5 s zeigen, schließen | Messbar statt gefühlt.<br>Monatsbericht als PDF für die Geschäftsführung. |
| 14 | 6:40–6:55 | `/inquiries/{11}` | `[data-testid=gap-panel]` („Wert prüfen“) | Kugelhahn DN150 mit Innengewinde?<br>Das System fragt nach, statt zu raten. |
| 15 | 6:55–7:40 | `/inquiries/{12}` | `[data-testid=gap-panel]`; `[data-testid=clarification][data-status=draft]` (Entwurf lesen, langsam scrollen); Klick `[data-testid=approve-clarification]`; bis zu 30 s Seite neu laden, bis `[data-testid=clarification][data-status=sent]`; dann `[data-testid=nav-outbox]` → `[data-testid=outbox-row][data-kind=clarification]` anklicken | Die Rückfrage ist fertig formuliert.<br>Ein Klick — beim Kunden. |
| 16 | 7:40–8:00 | `/inquiries/{12}` | **vorher** (Shell, ~10 s): `docker compose exec -T -e LLM_PROVIDER=recorded -e LLM_RECORDINGS_DIR=demo/recordings -e LLM_MODEL=kimi-k3 api python -m scripts.demo reply`; dann neu laden: `[data-testid=position-card]` 1–2 mit `[data-testid=candidate][data-chosen=true]`, `[data-testid=quote-total]` | Der Kunde antwortet — im selben Vorgang.<br>Eingearbeitet, bepreist, bereit zur Freigabe. |

## Englische Ausgabe

`record_video.py --ui en --data en` (docs/DEMO.md, Abschnitt 6):

- `--ui en`: nach der Anmeldung einmal `/?lang=en` aufrufen — die
  Oberfläche merkt sich die Wahl im Browser der Aufnahme; Browser-Locale
  `en-GB`. Alle Selektoren sind `data-testid`/`data-*`-Attribute und
  sprachunabhängig; einzige Ausnahme ist die Überschrift „Damaliges
  Angebot“ in Szene 7, die in beiden Sprachen gesucht wird.
- `--data en`: `status --json` und `reply` (Szene 16) laufen mit
  `python -m scripts.demo --lang en …`; die IDs `inquiries["01"…"12"]`,
  `history["H2"]` und `tender[]` (`rolle` „Hauptbeispiel…“, sonst der
  erste Eintrag) gelten unverändert. Szene 10 ist im englischen
  Datensatz die **deutsche** Anfrage: Einblendung „Deutsche Anfrage
  erkannt.“ / „Nachfassen in der Sprache des Kunden.“ (englisch: „German
  inquiry detected.“ / „Follow-ups go out in the customer's language.“).
- `--lang` bleibt die Sprache der Einblendungen; Vorgaben: `--ui` folgt
  `--data`, `--lang` folgt `--ui`. Die Titelkarte nennt die Sprache der
  Oberfläche je Kombination ehrlich.
- Frische Daten: `"Demo starten (EN).cmd" reset` (Frage mit `j`).

Regeln für die Aufnahme:

- Den Rückfrage-Entwurf in Szene 15 **nicht** bearbeiten (die
  aufgezeichnete Kundenantwort gehört zum unveränderten Text).
- In Szene 9 den Vorschlag nicht bestätigen (Bestätigen fragt per
  `window.confirm` und ist endgültig); Szene 1 ist der einzige
  Freigabe-Klick auf ein Angebot.
- Wenn Szene 16 ausfällt (Befehl fehlgeschlagen): Szene 15 endet auf dem
  Postausgang, Abschlussbild = Posteingang (`[data-testid=nav-inbox]`).
- Neue Aufnahme = neuer `reset` (Szene 1 und 15 verändern die Daten).
