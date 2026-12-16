// KPI page dictionary (area "kpis"). Metric labels, definitions, the
// period label and the provisional note come from the backend in the
// requested language (/kpis/metrics?lang=…, app/kpi.py); this module
// holds the page's own strings plus rules for the few backend words the
// page shows verbatim (the first-touch source, the baseline API errors).
import { registerMessages, registerPhrases } from "./index";

registerMessages("kpis", {
  loading: { de: "Lade …", en: "Loading …" },
  title: { de: "Kennzahlen", en: "KPIs" },
  intro: {
    de: "Berechnet aus Ereignisprotokoll und Korrektur-Log — Stand {ts}. Jede Zahl trägt ihre Definition; eine Zahl ohne Nenner ist kein Beleg.",
    en: "Computed from the event trail and the correction log — as of {ts}. Every number carries its definition; a number without its denominator is not evidence.",
  },
  period: { de: "Zeitraum", en: "Period" },
  allTime: { de: "Gesamt", en: "All time" },
  pdfReport: { de: "PDF-Bericht {month}", en: "PDF report {month}" },
  pilot: { de: "Zielkennzahlen — {label}", en: "Core targets — {label}" },
  operations: { de: "Betrieb", en: "Operations" },
  priceProtection: { de: "Preis-Schutz", en: "Price protection" },
  provisionalNote: {
    de: "{note} — die Messung von „€ geschützt\" ist noch nicht ratifiziert.",
    en: "{note} — the measurement of “€ protected” is not ratified yet.",
  },
  archived: { de: "Archivierte Monatsberichte", en: "Archived monthly reports" },
  createdAt: { de: "erstellt {ts}", en: "created {ts}" },

  // ---- metric cards
  minutes: { de: "{n} Min.", en: "{n} min" },
  hours: { de: "{n} h", en: "{n} h" },
  target: { de: "Ziel {op} {value} %", en: "Target {op} {value} %" },
  "target.noData": { de: "· keine Daten", en: "· no data" },
  "target.met": { de: "· erreicht", en: "· met" },
  "target.missed": { de: "· verfehlt", en: "· missed" },
  provisional: { de: "vorläufig", en: "provisional" },
  definition: { de: "Definition", en: "Definition" },
  acceptance: {
    de: "{noTouch} von {cohort} Anfragen ohne Eingriff bis zum Entwurf · {touched} mit Eingriff · {notReached} ohne Entwurf (davon {inProgress} noch in Bearbeitung)",
    en: "{noTouch} of {cohort} inquiries reached the draft without intervention · {touched} with intervention · {notReached} without a draft ({inProgress} of them still in progress)",
  },
  coverage: {
    de: "{covered} von {due} fälligen Angeboten über {threshold} (erster Kundenkontakt Tag {day}{source}): {byMail} per Kunden-Mail, {byOutcome} per Ergebnis · {notYet} noch nicht fällig",
    en: "{covered} of {due} due quotes above {threshold} (first customer touch on day {day}{source}): {byMail} by customer mail, {byOutcome} by outcome · {notYet} not yet due",
  },
  "coverage.source": { de: " laut {source}", en: " per {source}" },
  open: { de: "Offen:", en: "Open:" },
  positions: { de: "{n} Positionen · {definition}", en: "{n} positions · {definition}" },
  "col.field": { de: "Feld", en: "Field" },
  "col.corrected": { de: "korrigiert", en: "corrected" },
  "col.confirmed": { de: "bestätigt", en: "confirmed" },
  "col.rate": { de: "Korrekturquote", en: "Correction rate" },
  "col.accuracy": { de: "Genauigkeit", en: "Accuracy" },
  price: { de: "(Preis)", en: "(price)" },
  textChanges: { de: "Textänderungen:", en: "Text changes:" },
  wonLost: { de: "{label}: {won} gewonnen / {lost} verloren", en: "{label}: {won} won / {lost} lost" },
  "field.dn": { de: "Nennweite (DN)", en: "Nominal size (DN)" },
  "field.pn": { de: "Druckstufe (PN)", en: "Pressure rating (PN)" },
  "field.werkstoff": { de: "Werkstoff", en: "Material" },
  "field.anschluss": { de: "Anschluss", en: "Connection" },
  "field.medium": { de: "Medium", en: "Medium" },
  "field.liefertermin": { de: "Liefertermin", en: "Delivery date" },
  "field.temperatur": { de: "Temperatur", en: "Temperature" },
  "field.article_no": { de: "Artikelzuordnung", en: "Article match" },
  "field.unit_price": { de: "Einzelpreis", en: "Unit price" },
  "field.discount_pct": { de: "Rabatt", en: "Discount" },

  // ---- baseline card
  "baseline.title": { de: "Zeit bis Angebot vs. Ausgangswert", en: "Time to quote vs. baseline" },
  "baseline.halvedUnknown": { de: "halbiert? — keine Monatsdaten", en: "halved? — no monthly data" },
  "baseline.halved": { de: "halbiert", en: "halved" },
  "baseline.notHalved": { de: "noch nicht halbiert", en: "not yet halved" },
  "baseline.current": {
    de: "Diagnose vom {date}, gesetzt von {actor}{note}. Zielwert: Median höchstens die Hälfte des Ausgangswerts.",
    en: "Diagnostic of {date}, set by {actor}{note}. Target: median at most half the baseline.",
  },
  "baseline.none": {
    de: "Kein Ausgangswert hinterlegt — „halbiert?\" ist nicht beurteilbar. Bitte den Wert aus der Diagnose eintragen.",
    en: "No baseline on record — “halved?” cannot be judged. Please enter the value from the diagnostic.",
  },
  "baseline.hours": { de: "Stunden", en: "Hours" },
  "baseline.hoursPlaceholder": { de: "z. B. 36,5", en: "e.g. 36.5" },
  "baseline.measuredOn": { de: "Messdatum", en: "Measurement date" },
  "baseline.note": { de: "Notiz", en: "Note" },
  "baseline.notePlaceholder": { de: "Quelle der Messung", en: "Source of the measurement" },
  "baseline.save": { de: "Speichern", en: "Save" },
  "baseline.cancel": { de: "Abbrechen", en: "Cancel" },
  "baseline.change": { de: "Ausgangswert ändern", en: "Change baseline" },
  "baseline.enter": { de: "Ausgangswert eintragen", en: "Enter baseline" },
  "baseline.history": { de: "Verlauf ({n} Einträge)", en: "History ({n} entries)" },
  "baseline.historyRow": {
    de: "{ts}: {hours} h (Diagnose {date}) — {actor}",
    en: "{ts}: {hours} h (diagnostic {date}) — {actor}",
  },
});

registerPhrases([
  // app/followups.first_customer_touch sources (details.followup_coverage)
  [/^Kadenz$/g, "cadence"],
  [/^Einstellung$/g, "setting"],
  [/^Standard$/g, "default"],
  [/^Aufruf$/g, "call"],
  // /kpis/baseline and /kpis/metrics error texts (app/routes/kpis.py, app/kpi.py)
  [/value_hours muss eine Zahl und measured_on ein Datum JJJJ-MM-TT sein/g,
   "value_hours must be a number and measured_on a date YYYY-MM-DD"],
  [/Ausgangswert muss größer 0 sein/g, "the baseline must be greater than 0"],
  [/Ausgangswert unplausibel groß/g, "the baseline is implausibly large"],
  [/Ausgangswert muss mindestens 0,01 Stunden sein/g, "the baseline must be at least 0.01 hours"],
  [/Zeitraum muss JJJJ-MM sein, nicht /g, "the period must be YYYY-MM, not "],
  [/Zeitraum außerhalb des gültigen Bereichs: /g, "period outside the valid range: "],
  [/Anmeldung erforderlich/g, "Login required"],
]);
