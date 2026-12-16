// Tender desk + evidence library dictionary (area "tenders") and the
// display-time phrase rules for the German texts the backend writes and
// these pages merely show: verdict reasons (app/tenders/gonogo.py),
// evidence-match reasons (evidence.py, missing.py, evidence_status.py),
// reminders (reminders.py), deadline anomalies (deadlines.py), the
// Rechtslage note (rechtslage.py), answer-draft hints (answers.py) and
// the API's error texts. The rules are deterministic substitutions of
// that finite vocabulary — criterion quotes, tender titles and evidence
// titles are data and are never rewritten.
import { registerMessages, registerPhrases } from "./index";

registerMessages("tenders", {
  // ---- shared
  loading: { de: "Lade …", en: "Loading …" },
  error: { de: "Fehler", en: "Error" },
  untitled: { de: "(ohne Titel)", en: "(untitled)" },
  demo: { de: "DEMO", en: "DEMO" },

  // ---- procedure status (procedure.P)
  "status.discovered": { de: "entdeckt", en: "discovered" },
  "status.screened": { de: "gesichtet", en: "screened" },
  "status.docs_pending": { de: "Unterlagen offen", en: "documents pending" },
  "status.assessed": { de: "bewertet", en: "assessed" },
  "status.expired": { de: "Frist verstrichen", en: "deadline passed" },
  "status.decided_bid": { de: "Bieten", en: "Bid" },
  "status.decided_pass": { de: "Verzicht", en: "Pass" },
  "status.package_draft": { de: "Paket im Bau", en: "package in progress" },
  "status.package_ready": { de: "Paket freigegeben", en: "package released" },
  "status.submitted": { de: "abgegeben", en: "submitted" },
  "status.closed": { de: "geschlossen", en: "closed" },

  // ---- verdict (gonogo.py)
  "verdict.go": { de: "Bieten empfohlen", en: "Bid recommended" },
  "verdict.conditional": { de: "Bedingt möglich", en: "Conditionally possible" },
  "verdict.unknown": { de: "Unklar — prüfen", en: "Unclear — review" },
  "verdict.no-go": { de: "Nicht bieten", en: "Do not bid" },

  // ---- criterion families (tender_criterion.family)
  "family.ausschluss": { de: "Ausschluss", en: "Exclusion" },
  "family.eignung-befugt": { de: "Eignung · Befugnis", en: "Suitability · authorisation" },
  "family.eignung-wirtschaftlich": { de: "Eignung · wirtschaftlich", en: "Suitability · economic" },
  "family.eignung-technisch": { de: "Eignung · technisch", en: "Suitability · technical" },
  "family.formal": { de: "Formal", en: "Formal" },
  "family.produkt": { de: "Produkt", en: "Product" },
  "family.sonstig": { de: "Sonstiges", en: "Other" },

  // ---- deadline badge
  "deadline.kind.angebot": { de: "Angebotsfrist", en: "Bid deadline" },
  "deadline.kind.teilnahme": { de: "Teilnahmefrist", en: "Participation deadline" },
  "deadline.kind.generic": { de: "Frist", en: "Deadline" },
  "deadline.short.angebot": { de: "Angebot", en: "Bid" },
  "deadline.short.teilnahme": { de: "Teilnahme", en: "Participation" },
  "deadline.expiredYesterday": { de: "seit gestern abgelaufen", en: "expired yesterday" },
  "deadline.expiredDays": { de: "seit {n} Tagen abgelaufen", en: "expired {n} days ago" },
  "deadline.today": { de: "heute", en: "today" },
  "deadline.tomorrow": { de: "morgen", en: "tomorrow" },
  "deadline.daysLeft": { de: "noch {n} Tage", en: "{n} days left" },
  "deadline.implausible": { de: "Frist unplausibel", en: "Implausible deadline" },
  "deadline.unknown": { de: "Frist unbekannt", en: "Deadline unknown" },
  "deadline.vienna": { de: "(Wien)", en: "(Vienna)" },
  "deadline.furtherLots": { de: "weitere Lose bis {date}", en: "further lots until {date}" },

  // ---- reminders
  "reminders.title": { de: "Erinnerungen ({n})", en: "Reminders ({n})" },
  "reminders.dueSince": { de: "fällig seit {date}", en: "due since {date}" },

  // ---- list page
  "list.title": { de: "Ausschreibungen", en: "Tenders" },
  "list.loadError": { de: "Verfahren nicht ladbar: {error}", en: "Procedures could not be loaded: {error}" },
  "list.empty": {
    de: "Keine Verfahren — der Radar meldet sich täglich.",
    en: "No procedures — the radar reports daily.",
  },
  "list.noneOpen": {
    de: "Keine offenen Verfahren — alle Fristen verstrichen oder Verfahren geschlossen.",
    en: "No open procedures — every deadline has passed or the procedures are closed.",
  },
  "list.archive": {
    de: "Archiv: Frist verstrichen / geschlossen ({n})",
    en: "Archive: deadline passed / closed ({n})",
  },
  "list.assessed": { de: "· bewertet {date}", en: "· assessed {date}" },
  "list.staleVerdict": {
    de: "Bewertung älter als der Fristablauf — veraltet",
    en: "Assessment older than the deadline — outdated",
  },

  // ---- detail page
  "detail.decisionFailed": { de: "Entscheidung fehlgeschlagen", en: "Decision failed" },
  "detail.errorPrefix": { de: "Fehler: {error}", en: "Error: {error}" },
  "detail.status": { de: "Status:", en: "Status:" },
  "detail.twoStage": {
    de: "(zweistufig — Angebotsfrist folgt mit der Aufforderung)",
    en: "(two-stage — the bid deadline follows with the invitation)",
  },
  "detail.lastLotDeadline": { de: "· letzte Losfrist {date}", en: "· last lot deadline {date}" },
  "detail.implausible": { de: "Frist unplausibel: {text}", en: "Implausible deadline: {text}" },
  "detail.expiredNote": {
    de: "Alle Fristen sind ohne Bietentscheidung verstrichen — vom System archiviert (keine Entscheidung). Eine Fristverlängerung öffnet das Verfahren automatisch wieder.",
    en: "Every deadline passed without a bid decision — archived by the system (no decision). A deadline extension reopens the procedure automatically.",
  },
  "detail.verdict": { de: "Verdikt: {verdict}", en: "Verdict: {verdict}" },
  "detail.assessedAt": { de: "zuletzt bewertet am {date}", en: "last assessed on {date}" },
  "detail.staleVerdict": {
    de: "Veraltet: die Frist ist seit dieser Bewertung abgelaufen — die tägliche Neubewertung aktualisiert das Verdikt.",
    en: "Outdated: the deadline has passed since this assessment — the daily reassessment updates the verdict.",
  },
  "detail.action.bid": { de: "Bieten", en: "Bid" },
  "detail.action.pass": { de: "Verzichten", en: "Pass" },
  "detail.action.close": { de: "Verfahren schließen", en: "Close procedure" },
  "detail.action.passAfterAll": { de: "Doch verzichten", en: "Pass after all" },
  "detail.action.bidAfterAll": { de: "Doch bieten", en: "Bid after all" },
  "detail.action.ready": { de: "Paket freigeben", en: "Release package" },
  "detail.action.submitted": { de: "Als abgegeben markieren", en: "Mark as submitted" },
  "detail.check.title": { de: "Nachweis-Check", en: "Evidence check" },
  "detail.check.matchedOn": { de: "· Abgleich vom {date}", en: "· matched on {date}" },
  "detail.check.rechtslage": { de: "Rechtslage: {text}", en: "Legal regime: {text}" },
  "detail.check.demoWarning": {
    de: "{n} Zeile(n) stützen sich auf fiktive DEMO-Nachweise — DEMO-Nachweis, nicht einreichen.",
    en: "{n} row(s) rest on fictional DEMO evidence — DEMO evidence, do not submit.",
  },
  "detail.check.none": {
    de: "Noch kein Nachweis-Abgleich — tender_assess --evidence ausführen.",
    en: "No evidence match yet — run tender_assess --evidence.",
  },
  "detail.section.fehlt": { de: "✗ Fehlt — Handlung nötig", en: "✗ Missing — action required" },
  "detail.section.unklar": { de: "? Menschliche Prüfung", en: "? Human review" },
  "detail.section.beschaffbar": { de: "⚙ Beschaffbar", en: "⚙ Obtainable" },
  "detail.section.gedeckt": { de: "✓ Vorhanden", en: "✓ On file" },
  "detail.criteria": { de: "Kriterien ({n})", en: "Criteria ({n})" },

  // ---- answer drafts
  "answers.draftFailed": { de: "Entwurf fehlgeschlagen", en: "Draft failed" },
  "answers.title": { de: "Bieterfragen — Antwort-Entwürfe", en: "Bidder questions — answer drafts" },
  "answers.subtitle": { de: "· Entwürfe, nichts wird versendet", en: "· drafts, nothing is sent" },
  "answers.question": { de: "Frage des Auftraggebers", en: "The contracting authority's question" },
  "answers.facts": {
    de: "Fakten, die die Antwort verwenden darf — einer pro Zeile (sonst behauptet sie nichts Konkretes)",
    en: "Facts the answer may use — one per line (otherwise it states nothing concrete)",
  },
  "answers.drafting": { de: "Entwurf wird erstellt …", en: "Drafting …" },
  "answers.draft": { de: "Antwort entwerfen", en: "Draft answer" },
  "answers.withdrawsRelease": {
    de: "Ein neuer Entwurf hebt die Paketfreigabe auf.",
    en: "A new draft withdraws the package release.",
  },
  "answers.badge": { de: "ENTWURF", en: "DRAFT" },
  "answers.fileMissing": { de: "(Datei fehlt)", en: "(file missing)" },

  // ---- evidence library page
  "evidence.title": { de: "Nachweise", en: "Evidence" },
  "evidence.intro": {
    de: "Stand {date} · „läuft bald ab“ = innerhalb von {n} Tagen · Pflege über",
    en: "As of {date} · “expires soon” = within {n} days · maintained via",
  },
  "evidence.loadError": { de: "Bibliothek nicht ladbar: {error}", en: "Library could not be loaded: {error}" },
  "evidence.showReplaced": { de: "ersetzte Einträge zeigen", en: "show replaced entries" },
  "evidence.emptyBefore": { de: "Bibliothek leer — Einträge mit", en: "Library empty — create entries with" },
  "evidence.emptyAfter": {
    de: "anlegen. Ohne Einträge bleiben Nachweis-Checks ehrlich „fehlt“/„unklar“.",
    en: "— without entries the evidence checks honestly stay “missing”/“unclear”.",
  },
  "evidence.col.status": { de: "Status", en: "Status" },
  "evidence.col.kind": { de: "Art", en: "Kind" },
  "evidence.col.title": { de: "Titel", en: "Title" },
  "evidence.col.validity": { de: "Gültigkeit", en: "Validity" },
  "evidence.col.file": { de: "Datei", en: "File" },
  "evidence.demoTitle": { de: "Fiktiver Demo-Eintrag, nicht einreichen", en: "Fictional demo entry, do not submit" },
  "evidence.fileMissing": { de: "Datei fehlt", en: "File missing" },
  "evidence.status.abgelaufen": { de: "abgelaufen", en: "expired" },
  "evidence.status.läuft bald ab": { de: "läuft bald ab", en: "expires soon" },
  "evidence.status.noch nicht gültig": { de: "noch nicht gültig", en: "not yet valid" },
  "evidence.status.gültig": { de: "gültig", en: "valid" },
  "evidence.status.ersetzt": { de: "ersetzt", en: "replaced" },
  "evidence.kind.zertifikat": { de: "Zertifikat", en: "Certificate" },
  "evidence.kind.registrierung": { de: "Registrierung", en: "Registration" },
  "evidence.kind.versicherung": { de: "Versicherung", en: "Insurance" },
  "evidence.kind.referenz": { de: "Referenz", en: "Reference" },
  "evidence.kind.eigenerklaerung": { de: "Eigenerklärung", en: "Self-declaration" },
  "evidence.kind.hersteller-zertifikat": { de: "Herstellerzertifikat", en: "Manufacturer certificate" },
  "evidence.kind.sonstig": { de: "Sonstiges", en: "Other" },
});

// ---------------------------------------------------------------- phrases

// Deadline labels as gonogo.py / evidence.py / reminders.py spell them;
// long phrases capture the label and emit it capitalised at a sentence
// start and lower-case inside one.
const FRIST_EN: Record<string, string> = {
  Teilnahmeantragsfrist: "participation-request deadline",
  Angebotsfrist: "bid deadline",
  Teilnahmefrist: "participation deadline",
  Abgabefrist: "submission deadline",
  Frist: "deadline",
};
const LOT_EN: Record<string, string> = {
  " des letzten Loses": " of the last lot",
  " des frühesten Loses": " of the earliest lot",
};
const FRIST = "(Teilnahmeantragsfrist|Angebotsfrist|Teilnahmefrist|Abgabefrist|Frist)"
  + "( des letzten Loses| des frühesten Loses)?";
const DT = "(\\d{2}\\.\\d{2}\\.\\d{4} \\d{2}:\\d{2})";     // 12.10.2026 11:00
const DAY = "(\\d{4}-\\d{2}-\\d{2})";                       // 2026-10-12
const EUR = "([\\d.]+) EUR";

function frist(label: string, lot: string | undefined, cap: boolean): string {
  const text = (FRIST_EN[label] ?? label) + (lot ? LOT_EN[lot] ?? lot : "");
  return cap ? text.charAt(0).toUpperCase() + text.slice(1) : text;
}

const re = (source: string) => new RegExp(source, "g");

registerPhrases([
  // ---- marks
  [/DEMO — beruht auf fiktivem Firmenprofil bzw\. DEMO-Nachweisen, kein echtes Urteil/g,
   "DEMO — based on a fictional company profile or DEMO evidence, not a real verdict"],
  [/DEMO-Nachweis — nicht einreichen/g, "DEMO evidence — do not submit"],

  // ---- gonogo.py verdict reasons
  [re(`${FRIST} für einzelne Lose abgelaufen \\(${DAY}\\) — weitere Lose offen bis ${DT} \\(Wien\\)`),
   (_m, label, lot, day, until) =>
     `${frist(label, lot, true)} passed for individual lots (${day}) — further lots open until ${until} (Vienna)`],
  [re(`${FRIST} abgelaufen \\(${DAY}\\) ✗`),
   (_m, label, lot, day) => `${frist(label, lot, true)} passed (${day}) ✗`],
  [re(`${FRIST} bis ${DT} \\(Wien\\) ✓`),
   (_m, label, lot, until) => `${frist(label, lot, true)} until ${until} (Vienna) ✓`],
  [re(`unter 7 Tage ${FRIST} und QES-Verfügbarkeit unklar — Vorlaufzeit prüfen`),
   (_m, label, lot) => `under 7 days to the ${frist(label, lot, false)} and QES availability unclear — check lead time`],
  [/zweistufiges Verfahren: zuerst Teilnahmeantrag mit Eignungsnachweisen — die Angebotsfrist folgt mit der Aufforderung zur Angebotsabgabe/g,
   "two-stage procedure: first the request to participate with suitability evidence — the bid deadline follows with the invitation to tender"],
  [/Frist unplausibel: /g, "Implausible deadline: "],
  [/keine Frist bekannt/g, "no deadline known"],
  [/Kriterien \(teilweise\) ungelesen in den Vergabeunterlagen/g,
   "criteria (partly) unread in the procurement documents"],
  [/ISO 9001 gefordert — vorhanden ✓/g, "ISO 9001 required — on file ✓"],
  [/ISO 9001 gefordert — Zertifikatslage im Profil nicht gepflegt/g,
   "ISO 9001 required — certificate status not maintained in the profile"],
  [/ISO 9001 gefordert — nicht im Profil ✗/g, "ISO 9001 required — not in the profile ✗"],
  [/Ausweg: gleichwertige QM-Nachweise sind zuzulassen \(§ 49 VgV \/ § 87 BVergG\)/g,
   "way out: equivalent QM evidence must be admitted (§ 49 VgV / § 87 BVergG)"],
  [/Referenzen gefordert — Vergleichbarkeit erst mit der Referenzbibliothek \(T5\) prüfbar; Ausweg: Eignungsleihe § 47 VgV \(Hersteller\)/g,
   "references required — comparability only checkable against the reference library (T5); way out: reliance on third-party capacity § 47 VgV (manufacturer)"],
  [/Präqualifikation angesprochen — Eintrag vorhanden \(([^)]*)\) ✓/g,
   "prequalification mentioned — entry on file ($1) ✓"],
  [/Präqualifikation angesprochen — kein PQ-Eintrag im Profil \(AVPQ\/ANKÖ nachrüstbar, Einzelnachweise bleiben zulässig\)/g,
   "prequalification mentioned — no PQ entry in the profile (AVPQ/ANKÖ can be added, individual evidence remains admissible)"],
  [/Russland-Erklärung \(Art\. 5k\) abgebbar ✓/g, "Russia declaration (Art. 5k) can be given ✓"],
  [/Russland-Bezug laut Profil — Erklärung nach Art\. 5k VO 833\/2014 nicht abgebbar ✗/g,
   "Russia link per profile — declaration under Art. 5k Reg. 833/2014 cannot be given ✗"],
  [/Russland-Erklärung gefordert — Eigentümerstruktur im Profil nicht erfasst/g,
   "Russia declaration required — ownership structure not recorded in the profile"],
  [/Nachforderung ausgeschlossen — fehlende Unterlagen wären fatal, besondere Sorgfalt/g,
   "subsequent submission excluded — missing documents would be fatal, take special care"],
  [/(\d+) Nachweis\(e\) fehlen \(u\.a\.: /g, "$1 item(s) of evidence missing (incl.: "],
  [/(\d+) Nachweis\(e\) beschaffbar \(Erklärungen\/Anforderungen\)/g,
   "$1 item(s) of evidence obtainable (declarations/requests)"],
  [/(\d+) Nachweis\(e\) nur menschlich prüfbar/g, "$1 item(s) of evidence only checkable by a human"],
  [/(\d+) Nachweis\(e\) liegen gültig vor ✓/g, "$1 item(s) of evidence validly on file ✓"],
  [/keine Kriterien erfasst/g, "no criteria recorded"],
  [/keine bewertbaren Fakten/g, "no assessable facts"],
  [/ — Auswege benannt, menschliche Entscheidung/g, " — ways out named, human decision"],

  // ---- reminders.py
  [/Keine belastbare Frist bekannt( \(.*?\))? — Frist aus den Vergabeunterlagen manuell klären/g,
   "No reliable deadline known$1 — clarify the deadline manually from the procurement documents"],
  [re(`${FRIST} am ${DT} \\(Wien\\) abgelaufen — Verfahren steht noch auf '([^']*)': Abgabe nachtragen oder Verfahren schließen`),
   (_m, label, lot, when, status) =>
     `${frist(label, lot, true)} on ${when} (Vienna) passed — procedure still at '${status}': record the submission or close the procedure`],
  [re(`${FRIST} am ${DT} \\(Wien\\) abgelaufen — weitere Lose offen bis spätestens ${DT} \\(Wien\\); Fristen einzelner Lose dazwischen in den Unterlagen prüfen`),
   (_m, label, lot, when, until) =>
     `${frist(label, lot, true)} on ${when} (Vienna) passed — further lots open until ${until} (Vienna) at the latest; check the deadlines of individual lots in between in the documents`],
  [re(`T-(\\d): ${FRIST} (heute|morgen|in (\\d+) Tagen) — ${DT} \\(Wien\\)`),
   (_m, t, label, lot, left, days, when) => {
     const rest = left === "heute" ? "today" : left === "morgen" ? "tomorrow" : `in ${days} days`;
     return `T-${t}: ${frist(label, lot, false)} ${rest} — ${when} (Vienna)`;
   }],
  [re(`Spätester Bearbeitungsstart erreicht \\(${DAY}; (.*?)\\) — ${FRIST} ${DT} \\(Wien\\)`),
   (_m, start, calc, label, lot, when) =>
     `Latest processing start reached (${start}; ${calc}) — ${frist(label, lot, false)} ${when} (Vienna)`],
  [/1 Tag Puffer/g, "1 day buffer"],
  [/3 Tage QES-Beschaffung \(Verfügbarkeit im Profil nicht bestätigt\)/g,
   "3 days QES procurement (availability not confirmed in the profile)"],
  [/2 Tage für (\d+) beschaffbare Nachweise/g, "2 days for $1 obtainable items of evidence"],
  [/Bieten entschieden/g, "bid decided"],
  [/Paket im Bau/g, "package in progress"],
  [/Paket freigegeben/g, "package released"],

  // ---- deadlines.py anomaly note
  [re(`Datum ${DAY} liegt (\\d+) (Jahre|Tage) nach der Veröffentlichung \\(${DAY}\\) — vermutlich (Laufzeitende eines Prüfsystems|Laufzeitende oder Platzhalter), NICHT als Frist gewertet`),
   (_m, day, n, unit, published, hint) =>
     `Date ${day} lies ${n} ${unit === "Jahre" ? "years" : "days"} after publication (${published}) — probably `
     + (hint === "Laufzeitende eines Prüfsystems" ? "the end of a qualification system's term" : "an end of term or a placeholder")
     + ", NOT treated as a deadline"],

  // ---- rechtslage.py
  [/Rechtslage offen — keine Bekanntmachung mit Datum erfasst \(Einleitung unbekannt\)/g,
   "Legal regime open — no dated notice recorded (initiation unknown)"],
  [re(`BVergG 2018 in der Fassung VOR dem Vergaberechtsgesetz 2026 \\(bekannt gemacht ${DAY}, eingeleitet vor 01\\.03\\.2026; (.*?) Z 5 lit\\. a\\) — Eignung vollständig zum Stichtag \\(§ 79 aF\\)`),
   "BVergG 2018 as in force BEFORE the Vergaberechtsgesetz 2026 (published $1, initiated before 01.03.2026; $2 Z 5 lit. a) — suitability in full at the cut-off date (§ 79 old version)"],
  [re(`Rechtslage unklar — bekannt gemacht ${DAY}, knapp nach dem Inkrafttreten des Vergaberechtsgesetzes 2026 \\(01\\.03\\.2026\\): Einleitungsdatum prüfen`),
   "Legal regime unclear — published $1, shortly after the Vergaberechtsgesetz 2026 entered into force (01.03.2026): check the initiation date"],
  [re(`BVergG 2018 idF Vergaberechtsgesetz 2026 \\(BGBl\\. I Nr\\. 8\\/2026; bekannt gemacht ${DAY}\\) — Befugnis zum Stichtag \\(§ 79 Abs\\. 1\\); Zuverlässigkeit und Leistungsfähigkeit spätestens bis zur Nachweis- bzw\\. Mängelbehebungsfrist \\(§ 79 Abs\\. 2\\)`),
   "BVergG 2018 as amended by the Vergaberechtsgesetz 2026 (BGBl. I Nr. 8/2026; published $1) — authorisation at the cut-off date (§ 79(1)); reliability and capacity by the evidence or rectification deadline at the latest (§ 79(2))"],

  // ---- evidence.py: fixed findings
  [/Eigenerklärung — Standardformular, kurzfristig erstellbar \(keine Vorlage hinterlegt\)/g,
   "Self-declaration — standard form, can be produced at short notice (no template on file)"],
  [/Eigenerklärung per Vorlage erstellbar \(~(\d+) Tag\(e\) Vorlauf\)/g,
   "Self-declaration can be produced from a template (~$1 day(s) lead time)"],
  [/Erklärung nicht abgebbar — Profilfakt '([^']*)' verneint/g,
   "Declaration cannot be given — profile fact '$1' negated"],
  [/Kriterium verlangt mehrere Nachweisarten \(([^)]*)\) — ein Eintrag deckt nicht alle; aufteilen \(tender_assess --llm\) oder menschlich prüfen · Teilbefund: /g,
   "Criterion demands several kinds of evidence ($1) — one entry does not cover all; split the criterion or have a person review it · partial finding: "],
  [/(several kinds of evidence \([^)]*?)\bhersteller-zertifikat\b/g, "$1manufacturer certificate"],
  [/(several kinds of evidence \([^)]*?)\beigenerklaerung\b/g, "$1self-declaration"],
  [/(several kinds of evidence \([^)]*?)\bzertifikat\b/g, "$1certificate"],
  [/(several kinds of evidence \([^)]*?)\bversicherung\b/g, "$1insurance"],
  [/(several kinds of evidence \([^)]*?)\bregistrierung\b/g, "$1registration"],
  [/(several kinds of evidence \([^)]*?)\breferenz\b/g, "$1reference"],
  // demo library titles (scripts/demo_tender.py), full-title anchored
  [/ISO 9001:2015 Qualitätsmanagementsystem — DEMO \(fiktiv\)/g, "ISO 9001:2015 quality management system — DEMO (fictional)"],
  [/Betriebshaftpflichtversicherung — DEMO \(fiktiv\)/g, "Business liability insurance — DEMO (fictional)"],
  [/Firmenbuch- und Gewerberegisterauszug — DEMO \(fiktiv\)/g, "Company and trade register extract — DEMO (fictional)"],
  [/Referenz Wasserverband Sonnleiten 2025: Absperrklappen DN100–DN300 — DEMO \(fiktiv\)/g, "Reference Wasserverband Sonnleiten 2025: butterfly valves DN100–DN300 — DEMO (fictional)"],
  [/DVGW-Zertifikat Absperrklappen \(Hersteller\) — DEMO \(fiktiv\)/g, "DVGW certificate butterfly valves (manufacturer) — DEMO (fictional)"],
  [/Ausführungsbedingung \(BT-70\) — kein Eignungsnachweis; inhaltlich zur Kenntnis nehmen/g,
   "Contract performance condition (BT-70) — not suitability evidence; take note of the content"],
  [/Rechtsform-\/ARGE-Auflage — organisatorische Entscheidung, kein Bibliotheksnachweis/g,
   "Legal-form/consortium condition — organisational decision, not a library document"],
  [/Prosa-Block ungetrennt — erst den LLM-Lauf ausführen \(tender_assess --llm\)/g,
   "Prose block not split — run the LLM pass first (tender_assess --llm)"],
  [/Umsatzanforderung — Jahresumsatz im Profil nicht erfasst/g,
   "Turnover requirement — annual turnover not recorded in the profile"],
  [re(`Mindestumsatz ${EUR} über Profilumsatz ${EUR} — Ausweg: Eignungsleihe \\(§ 47 VgV\\)`),
   "Minimum turnover $1 EUR above profile turnover $2 EUR — way out: reliance on third-party capacity (§ 47 VgV)"],
  [re(`Umsatzerklärung erstellbar — gefordert ${EUR} ≤ Profilumsatz ${EUR}`),
   "Turnover declaration can be produced — required $1 EUR ≤ profile turnover $2 EUR"],
  [re(`Umsatzerklärung erstellbar — keine Mindestsumme beziffert; Profilumsatz ${EUR}`),
   "Turnover declaration can be produced — no minimum sum stated; profile turnover $1 EUR"],
  [/Nachweisart nicht maschinell zuordenbar — menschliche Prüfung/g,
   "Kind of evidence not machine-assignable — human review"],
  [/kein Eintrag der Art '([^']*)' in der Nachweisbibliothek/g,
   "no entry of kind '$1' in the evidence library"],

  // ---- evidence.py: DGRL / PED
  [/DGRL-Nachweis gefordert — Einstufung nach Fluid, PS und DN prüfen \(Medium nicht eindeutig Wasser\); CE-Konformitätserklärung bzw\. Herstellererklärung beim Hersteller anfordern/g,
   "PED evidence required — check the classification by fluid, PS and DN (medium not clearly water); request the CE declaration of conformity or the manufacturer's declaration from the manufacturer"],
  [/DGRL-Nachweis für Wasser gefordert — DN\/PN nicht als ≤ DN 200 bzw\. ≤ PN 10 belegt: Einstufung prüfen \(Art\. 4 Abs\. 1 lit\. c ii RL 2014\/68\/EU; Wasserversorgungsnetze sind nach Art\. 1 Abs\. 2 lit\. b ohnehin ausgenommen\)/g,
   "PED evidence required for water — DN/PN not shown to be ≤ DN 200 or ≤ PN 10: check the classification (Art. 4(1)(c)(ii) Directive 2014/68/EU; water supply networks are exempt anyway under Art. 1(2)(b))"],
  [/wahrscheinliche Überforderung: CE nach DGRL gefordert, aber Wasser mit (DN|PN) ≤ (\d+) \(genannt: (DN|PN) (\d+)\) liegt unter den Grenzen von Art\. 4 Abs\. 1 lit\. c ii RL 2014\/68\/EU — solche Armaturen werden nach guter Ingenieurpraxis hergestellt und dürfen keine CE-Kennzeichnung nach DGRL tragen \(Art\. 4 Abs\. 3\)/g,
   "likely over-ask: CE under the PED required, but water with $1 ≤ $2 (stated: $3 $4) lies below the thresholds of Art. 4(1)(c)(ii) Directive 2014/68/EU — such valves are made under sound engineering practice and must not bear CE marking under the PED (Art. 4(3))"],
  [/ — Herstellererklärung liegt vor: /g, " — manufacturer's declaration on file: "],
  [/ — Herstellererklärung \(gute Ingenieurpraxis\) beim Hersteller anfordern/g,
   " — request the manufacturer's declaration (sound engineering practice) from the manufacturer"],
  [/; per Bieterfrage klären \(TS über ~110 °C oder großes Gehäusevolumen ändern die Einstufung\)/g,
   "; clarify via bidder question (TS above ~110 °C or a large body volume change the classification)"],

  // ---- evidence.py: insurance and generic rows
  [/ vorhanden, aber die Frischeanforderung ist nicht maschinell lesbar — Datum manuell prüfen/g,
   " on file, but the freshness requirement is not machine-readable — check the date manually"],
  [/ vorhanden, aber die geforderte Deckungssumme ist nicht maschinell lesbar — manuell prüfen/g,
   " on file, but the required coverage amount is not machine-readable — check manually"],
  [re(` vorhanden, Deckungssumme im Eintrag nicht \\(numerisch\\) erfasst — gefordert ${EUR}`),
   " on file, coverage amount not recorded (numerically) in the entry — required $1 EUR"],
  [re(`Deckung ${EUR} unter geforderten ${EUR} — Ausweg: Aufstockungszusage des Versicherers`),
   "Coverage $1 EUR below the required $2 EUR — way out: insurer's top-up commitment"],
  [/: Deckungssumme reicht, aber (.+?) ist im Eintrag nicht belegt — manuell prüfen/g,
   ": coverage amount sufficient, but $1 is not evidenced in the entry — check manually"],
  [re(`: Deckung ${EUR} ≥ gefordert ${EUR}`), ": coverage $1 EUR ≥ required $2 EUR"],
  [/ ist der Art nach passend, aber (.+?) ist im Eintrag nicht belegt — manuell prüfen/g,
   " matches by kind, but $1 is not evidenced in the entry — check manually"],
  [/die geforderte Versicherungsart/g, "the required type of insurance"],
  [/konkrete Anforderung/g, "the specific requirement"],

  // ---- evidence.py: manufacturer certificates (pass-through)
  [/(\S+)-Nachweis des Herstellers (.+?) liegt vor/g, "$1 evidence of manufacturer $2 on file"],
  [/(\S+)-Nachweis des Herstellers /g, "$1 evidence of manufacturer "],
  [/ — aktuelles Zertifikat beim Hersteller anfordern/g, " — request the current certificate from the manufacturer"],
  [/(\S+) laut Profil über Hersteller (.+?) durchreichbar — Zertifikat anfordern/g,
   "$1 passable through manufacturer $2 per profile — request the certificate"],
  [/(\S+)-Nachweis vorhanden, aber /g, "$1 evidence on file, but "],
  [/(\S+)-Nachweis weder hinterlegt noch im Herstellerprofil/g,
   "$1 evidence neither on file nor in the manufacturer profile"],
  [/ — erneuern/g, " — renew"],

  // ---- evidence.py: Stichtag notes and validity
  [re(` · geprüft zur ${FRIST} ${DAY}`),
   (_m, label, lot, day) => ` · checked at the ${frist(label, lot, false)} ${day}`],
  [re(`${FRIST} unbekannt — Gültigkeit nur zum Abgleich am ${DAY} geprüft`),
   (_m, label, lot, day) => `${frist(label, lot, false)} unknown — validity checked only as of the match on ${day}`],
  [re(`${FRIST} ${DAY} abgelaufen, eine weitere Frist ist nicht ausgeschlossen — Gültigkeit zum Abgleich am ${DAY} geprüft`),
   (_m, label, lot, day, matched) =>
     `${frist(label, lot, false)} ${day} passed, a further deadline is not ruled out — validity checked as of the match on ${matched}`],
  [re(`${FRIST} ${DAY} abgelaufen — Gültigkeit zu dieser Frist geprüft \\(Abgleich am ${DAY}\\)`),
   (_m, label, lot, day, matched) =>
     `${frist(label, lot, false)} ${day} passed — validity checked at that deadline (matched on ${matched})`],
  [re(`, zur ${FRIST} ${DAY}`),
   (_m, label, lot, day) => `, at the ${frist(label, lot, false)} ${day}`],
  [re(`läuft am ${DAY} ab, vor der ${FRIST} ${DAY} — Erneuerung nötig`),
   (_m, until, label, lot, day) => `expires on ${until}, before the ${frist(label, lot, false)} ${day} — renewal needed`],
  [re(`zur ${FRIST} ${DAY} älter als gefordert \\(ausgestellt ${DAY}\\) — vor Abgabe neu anfordern`),
   (_m, label, lot, day, issued) =>
     `older than required at the ${frist(label, lot, false)} ${day} (issued ${issued}) — request anew before submission`],
  [re(`noch nicht gültig \\(ab ${DAY}\\)`), "not yet valid (from $1)"],
  [re(`abgelaufen seit ${DAY}`), "expired since $1"],
  [/Frische gefordert, Ausstellungsdatum nicht erfasst/g, "freshness required, issue date not recorded"],
  [re(`zu alt \\(ausgestellt ${DAY}\\)`), "too old (issued $1)"],

  // ---- evidence_status.py (library page status detail)
  [/durch einen neueren Eintrag ersetzt/g, "replaced by a newer entry"],
  [re(`gültig ab ${DAY}`), "valid from $1"],
  [re(`läuft am ${DAY} ab \\(in (-?\\d+) Tag\\(en\\)\\) — Erneuerung anstoßen`),
   "expires on $1 (in $2 day(s)) — initiate renewal"],
  [re(`gültig bis ${DAY}`), "valid until $1"],
  [re(`ohne Ablaufdatum — ausgestellt ${DAY} \\(vor (\\d+) Tag\\(en\\)\\)`),
   "no expiry date — issued $1 ($2 day(s) ago)"],
  [/ohne Ablaufdatum/g, "no expiry date"],

  // ---- evidence.py: references
  [/Anforderungsattribute mehrdeutig \(/g, "requirement attributes ambiguous ("],
  [/Familie (\S+) ✓/g, "family $1 ✓"],
  [/Familie (\S+) nicht abgedeckt/g, "family $1 not covered"],
  [/(DN|PN) (\d+) gefordert, in der Referenz nicht erfasst/g, "$1 $2 required, not recorded in the reference"],
  [/(DN|PN)-Angabe der Referenz nicht numerisch/g, "$1 value of the reference not numeric"],
  [/(DN|PN) (\d+(?:\.\d+)?) unter gefordertem (\d+)/g, "$1 $2 below the required $3"],
  [/Werkstoff (\S+) gefordert, in der Referenz nicht erfasst/g, "material $1 required, not recorded in the reference"],
  [/Werkstoff (\S+) ✓/g, "material $1 ✓"],
  [/Werkstoff (\S+) nicht abgedeckt/g, "material $1 not covered"],
  [/keine maschinell prüfbaren Attribute in der Anforderung — Vergleichbarkeit ist eine menschliche Entscheidung/g,
   "no machine-checkable attributes in the requirement — comparability is a human decision"],
  [/Referenz „([^“]*)“: /g, "Reference “$1”: "],
  [/nur (\d+) von (\d+) geforderten Referenzen belegt \(z\. B\. „([^“]*)“: /g,
   "only $1 of $2 required references evidenced (e.g. “$3”: "],
  [/\) — weitere Referenz nachweisen/g, ") — provide a further reference"],
  [/; Stichtag des Referenzzeitraums prüfen/g, "; check the reference period's cut-off date"],
  [/ · (\d+) von (\d+) geforderten Referenzen/g, " · $1 of $2 required references"],
  [/ — nächste vorhandene Referenz, deckt die Anforderung nicht/g,
   " — closest reference on file, does not cover the requirement"],

  // ---- answers.py rubric hints
  [/nennt weder Verfahren noch Auftraggeber/g, "names neither the procedure nor the contracting authority"],
  [/Länge außerhalb 50–200 Wörter/g, "length outside 50–200 words"],
  [/greift keinen der Fakten auf/g, "uses none of the facts"],
  [/enthält eine Preisangabe — Preise gehören ins Preisblatt/g,
   "contains a price — prices belong in the price sheet"],
  [/Meta-Formulierung \(Modell spricht über sich\) — entfernen/g,
   "meta wording (the model talks about itself) — remove"],
  [/Zahl\(en\) nicht aus Frage\/Fakten belegt: (.*?) — prüfen oder streichen/g,
   "number(s) not backed by the question/facts: $1 — check or remove"],

  // ---- API error texts shown on these pages
  [/Anmeldung erforderlich/g, "Login required"],
  [/unbekanntes Verfahren/g, "unknown procedure"],
  [/kein Paket zusammengestellt — erst tender_package ausführen/g,
   "no package assembled — run tender_package first"],
  [/Paket-Manifest unlesbar — Paket neu zusammenstellen/g,
   "package manifest unreadable — reassemble the package"],
  [/Paket hat offene Lücken — Freigabe verweigert/g, "package has open gaps — release refused"],
  [/Paket veraltet — neu zusammenstellen, Freigabe verweigert/g,
   "package outdated — reassemble, release refused"],
  // the first gaps the 409 detail names (app/tenders/package.py manifest
  // gaps and staleness reasons); the criterion quote inside stays data
  [/Bieteradresse unvollständig: (\S+) fehlt — Profilfeld '([^']*)' ergänzen/g,
   "bidder address incomplete: $1 missing — fill profile field '$2'"],
  [/DEMO-Firmenprofil — nicht einreichen: Bieteradresse, X84-Bieterblock und Erklärungen nennen die fiktive Demo-Firma \(Demo-Verfahren aus scripts\.demo tender\)/g,
   "DEMO company profile — do not submit: bidder address, X84 bidder block and declarations name the fictional demo company (demo procedure from scripts.demo tender)"],
  [/kein Nachweis-Abgleich vorhanden — erst tender_assess --evidence ausführen/g,
   "no evidence match yet — run tender_assess --evidence first"],
  [/Nachweis-Abgleich älter als die aktuellen Kriterien — erst tender_assess --evidence ausführen, dann neu zusammenstellen/g,
   "evidence match older than the current criteria — run tender_assess --evidence first, then reassemble"],
  [/gedeckt ohne Datei: (.+?) — Datei in der Bibliothek nachtragen \(/g,
   "covered without a file: $1 — add the file to the library ("],
  [/Datei fehlt auf der Platte: /g, "file missing on disk: "],
  [/ — fiktiver Demo-Eintrag, vor der Abgabe durch den echten Nachweis ersetzen \(/g,
   " — fictional demo entry, replace with the real document before submission ("],
  [/Platzhalter unausgefüllt in (\S+): (\S+) \(Profil ergänzen\)/g,
   "placeholder unfilled in $1: $2 (complete the profile)"],
  [/^fehlt: /g, "missing: "],
  [/ · fehlt: /g, " · missing: "],
  [/Nachweis-Abgleich hat sich seit der Zusammenstellung geändert \(neuer Abgleichslauf\) — Paket neu zusammenstellen \(tender_package\)/g,
   "evidence match changed since assembly (new match run) — reassemble the package (tender_package)"],
  [/ seit der Zusammenstellung geändert \((.*?) → (.*?)\) — Paket neu zusammenstellen \(tender_package\)/g,
   " changed since assembly ($1 → $2) — reassemble the package (tender_package)"],
  [/neue Kriterien seit dem letzten Nachweis-Abgleich — erst tender_assess --evidence, dann Paket neu zusammenstellen/g,
   "new criteria since the last evidence match — run tender_assess --evidence first, then reassemble the package"],
  [/LLM nicht konfiguriert — Antwort-Entwurf nicht möglich/g,
   "LLM not configured — answer draft not possible"],
  [/Entwurf fehlgeschlagen — bitte erneut versuchen/g, "draft failed — please try again"],
  [/decision muss bid\|pass\|ready\|submitted\|close sein/g,
   "decision must be bid|pass|ready|submitted|close"],

  // ---- generic tokens, last
  [/ unter gefordertem /g, " below the required "],
  [/ deckt /g, " covers "],
  [/ — aber /g, " — but "],
  [/, aber /g, ", but "],
  [/\(gültig\)/g, "(valid)"],
  [/\bgültig\b/g, "valid"],
  [/\(Wien\)/g, "(Vienna)"],
  // a Vienna-time deadline in an English sentence: en-GB day/month/year
  [/(\d{2})\.(\d{2})\.(\d{4})(?=(?: \d{2}:\d{2})? \(Vienna\))/g, "$1/$2/$3"],
  [/Teilnahmeantragsfrist/g, "participation-request deadline"],
  [/Angebotsfrist/g, "bid deadline"],
  [/Teilnahmefrist/g, "participation deadline"],
  [/Abgabefrist/g, "submission deadline"],
  [/ des letzten Loses/g, " of the last lot"],
  [/ des frühesten Loses/g, " of the earliest lot"],
  [/letzte Losfrist/g, "last lot deadline"],
  [/\bFristart\b/g, "deadline kind"],
  [/\bFrist\b/g, "deadline"],
]);
