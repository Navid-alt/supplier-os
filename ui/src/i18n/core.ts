// Core dictionary: the app shell (header, navigation), login, the inbox
// with its worklist, the capture page, the outbox page and the intake
// panel/badges. German is the product's wording and stays byte-identical;
// English is the switch. Backend phrases these pages display (worklist
// notes from app/followups.py, intake flags and reasons from
// app/intake.py, app/language.py, app/references.py, app/capture.py) are
// translated by the anchored phrase rules at the end — the finite German
// vocabulary of those modules, never a free rewrite.
import { fmt, getLang, registerMessages, registerPhrases, t } from "./index";

registerMessages("app", {
  loading: { de: "Lade …", en: "Loading …" },
  shadowBanner: {
    de: "Schattenbetrieb — es werden keine Mails versendet",
    en: "Shadow mode — no mails are sent",
  },
  "nav.inbox": { de: "Angebotsprüfung", en: "Quote review" },
  "nav.tenders": { de: "Ausschreibungen", en: "Tenders" },
  "nav.evidence": { de: "Nachweise", en: "Evidence" },
  "nav.kpis": { de: "Kennzahlen", en: "KPIs" },
  "nav.outbox": { de: "Postausgang", en: "Outbox" },
  logout: { de: "Abmelden", en: "Sign out" },
  language: { de: "Sprache", en: "Language" },
  loginRequired: { de: "Anmeldung erforderlich", en: "Sign-in required" },
  errorTitle: {
    de: "Etwas ist schiefgelaufen",
    en: "Something went wrong",
  },
  errorBody: {
    de: "Die Ansicht konnte nicht geladen werden. Bitte laden Sie die Seite neu.",
    en: "This view could not be rendered. Please reload the page.",
  },
  reload: { de: "Seite neu laden", en: "Reload page" },
});

registerMessages("login", {
  title: { de: "Anmeldung", en: "Sign in" },
  intro: {
    de: "Kein Passwort — Sie erhalten einen Anmelde-Link per E-Mail.",
    en: "No password — you will receive a sign-in link by e-mail.",
  },
  sent: {
    de: "Wenn die Adresse berechtigt ist, wurde ein Link versendet. Bitte prüfen Sie Ihr Postfach.",
    en: "If the address is authorised, a link has been sent. Please check your inbox.",
  },
  placeholder: { de: "ihre@firma.de", en: "you@company.com" },
  request: { de: "Link anfordern", en: "Request link" },
});

registerMessages("inbox", {
  title: { de: "Vorgänge", en: "Inquiries" },
  capture: { de: "Anfrage erfassen", en: "Capture inquiry" },
  "col.status": { de: "Status", en: "Status" },
  "col.sender": { de: "Absender / Betreff", en: "Sender / Subject" },
  "col.received": { de: "Eingang", en: "Received" },
  "col.hints": { de: "Hinweise", en: "Notes" },
  "col.total": { de: "Angebot netto", en: "Quote net" },
  empty: { de: "Keine Vorgänge", en: "No inquiries" },
  loadError: {
    de: "Vorgänge konnten nicht geladen werden: {error}",
    en: "Inquiries could not be loaded: {error}",
  },
  "badge.escalation": { de: "Eskalation", en: "Escalation" },
  "badge.followup": { de: "Nachfassen", en: "Follow-up" },
  "badge.outcomeMissing": { de: "Ergebnis fehlt", en: "Outcome missing" },
  "badge.newMessage": { de: "Neue Nachricht", en: "New message" },
  "badge.replyAfterSend": { de: "Antwort nach Versand", en: "Reply after sending" },
  "badge.duplicate": { de: "Dublette?", en: "Duplicate?" },
  "badge.alerts": { de: "{n} Alarm(e)", en: "{n} alert(s)" },
  "badge.unpriced": { de: "{n} offen", en: "{n} open" },
  // English status chips; the German ones come from labels.ts
  // (INQUIRY_STATUS_DE, the single source of the German wording)
});

registerMessages("worklist", {
  "kind.reminder": { de: "Intern", en: "Internal" },
  "kind.escalation": { de: "Eskalation", en: "Escalation" },
  "kind.customer": { de: "Kunde", en: "Customer" },
  inquiry: { de: "Anfrage", en: "Inquiry" },
  quoteDue: {
    de: "Angebot v{version} {total} · fällig {due}",
    en: "Quote v{version} {total} · due {due}",
  },
  quoteSent: {
    de: "Angebot v{version} vom {sent} {total}",
    en: "Quote v{version} of {sent} {total}",
  },
  done: { de: "Erledigt", en: "Done" },
  escalations: { de: "Eskalationen ({n})", en: "Escalations ({n})" },
  followupsDue: { de: "Nachfassen fällig ({n})", en: "Follow-ups due ({n})" },
  outcomeMissing: { de: "Ergebnis fehlt ({n})", en: "Outcome missing ({n})" },
  outcomeHint: {
    de: "Nachfass-Kette ausgelaufen, seit {days} Tagen kein Ergebnis erfasst.",
    en: "Follow-up chain exhausted, no outcome recorded for {days} days.",
  },
  customerReplied: {
    de: "Der Kunde hat nach dem Angebot geschrieben — bitte Verlauf prüfen.",
    en: "The customer wrote after the quote — please check the history.",
  },
  loadError: {
    de: "Aufgaben konnten nicht geladen werden: {error}",
    en: "Tasks could not be loaded: {error}",
  },
});

registerMessages("capture", {
  tooBig: { de: "Zu groß (max. 25 MB): {names}", en: "Too large (max. 25 MB): {names}" },
  tooMany: { de: "Höchstens {n} Dateien pro Erfassung", en: "At most {n} files per capture" },
  needNoteOrFile: {
    de: "Bitte eine Notiz schreiben oder eine Datei anhängen",
    en: "Please write a note or attach a file",
  },
  doneDuplicate: {
    de: "Diese Erfassung war bereits gespeichert.",
    en: "This capture was already saved.",
  },
  doneCreated: {
    de: "Anfrage erfasst — die Verarbeitung läuft.",
    en: "Inquiry captured — processing is running.",
  },
  duplicateHint: {
    de: "Hinweis: ähnelt einem kürzlich eingegangenen Vorgang (Dublette?).",
    en: "Note: resembles a recently received inquiry (duplicate?).",
  },
  open: { de: "Vorgang öffnen", en: "Open inquiry" },
  another: { de: "Weitere Anfrage erfassen", en: "Capture another inquiry" },
  toList: { de: "Zu den Vorgängen", en: "Back to inquiries" },
  title: { de: "Anfrage erfassen", en: "Capture inquiry" },
  intro: {
    de: "Telefonnotiz, WhatsApp-Screenshot, Foto oder Datei — läuft durch dieselbe Verarbeitung wie eine E-Mail-Anfrage.",
    en: "Phone note, WhatsApp screenshot, photo or file — goes through the same processing as an e-mail inquiry.",
  },
  dropzone: { de: "Dateien hierher ziehen oder", en: "Drag files here or" },
  dropzoneChoose: { de: "auswählen", en: "choose" },
  dropzoneHint: {
    de: "Fotos, Screenshots, PDF, Excel, Word, CSV — max. 25 MB je Datei",
    en: "Photos, screenshots, PDF, Excel, Word, CSV — max. 25 MB per file",
  },
  remove: { de: "entfernen", en: "remove" },
  note: { de: "Notiz", en: "Note" },
  notePlaceholder: {
    de: "z. B. Hr. Meier (Haustechnik Meier) rief an:\n20 Stk Absperrklappe DN50 PN16 GGG40, Lieferung KW 42",
    en: "e.g. Mr Meier (Meier Building Services) called:\n20 pcs butterfly valve DN50 PN16 GGG40, delivery week 42",
  },
  senderLabel: { de: "E-Mail des Kunden (optional)", en: "Customer e-mail (optional)" },
  senderPlaceholder: { de: "einkauf@kunde.at", en: "purchasing@customer.com" },
  senderHint: {
    de: "Leer lassen, wenn unbekannt — Rückfragen dann telefonisch.",
    en: "Leave empty if unknown — questions are then handled by phone.",
  },
  subjectLabel: { de: "Betreff (optional)", en: "Subject (optional)" },
  subjectPlaceholder: { de: "Telefonat Meier", en: "Call with Meier" },
  cancel: { de: "Abbrechen", en: "Cancel" },
  submitting: { de: "Wird erfasst …", en: "Capturing …" },
  submit: { de: "Anfrage erfassen", en: "Capture inquiry" },
});

registerMessages("outbox", {
  "kind.clarification": { de: "Rückfrage", en: "Clarification" },
  "kind.quote": { de: "Angebot", en: "Quote" },
  "kind.followup": { de: "Nachfassen", en: "Follow-up" },
  "kind.reminder": { de: "Erinnerung (intern)", en: "Reminder (internal)" },
  "kind.escalation": { de: "Eskalation (intern)", en: "Escalation (internal)" },
  "kind.internal": { de: "intern", en: "internal" },
  "kind.mail": { de: "Mail", en: "Mail" },
  error: { de: "Fehler", en: "Error" },
  mailNotLoadable: { de: "Mail nicht ladbar: {error}", en: "Mail cannot be loaded: {error}" },
  from: { de: "Von", en: "From" },
  to: { de: "An", en: "To" },
  subject: { de: "Betreff", en: "Subject" },
  date: { de: "Datum", en: "Date" },
  inReplyTo: { de: "Antwort auf", en: "In reply to" },
  noText: { de: "(kein Textteil)", en: "(no text part)" },
  downloadEml: { de: ".eml herunterladen", en: "Download .eml" },
  title: { de: "Postausgang", en: "Outbox" },
  refresh: { de: "Aktualisieren", en: "Refresh" },
  intro: {
    de: "Mails, die das System geschrieben, aber nicht versendet hat — sie liegen als Datei im Postausgang, kein Empfänger hat sie erhalten.",
    en: "Mails the system wrote but did not send — they sit as files in the outbox, no recipient has received them.",
  },
  notLoadable: { de: "Postausgang nicht ladbar: {error}", en: "Outbox cannot be loaded: {error}" },
  inactive: {
    de: "Der Postausgang ist nicht aktiv — Mails gehen per SMTP hinaus.",
    en: "The outbox is not active — mails go out via SMTP.",
  },
  empty: { de: "Noch keine Mails im Postausgang.", en: "No mails in the outbox yet." },
  noSubject: { de: "(ohne Betreff)", en: "(no subject)" },
  toLine: { de: "an {to}", en: "to {to}" },
  inquiry: { de: "Vorgang", en: "Inquiry" },
});

registerMessages("intake", {
  "badge.captured": { de: "Erfasst", en: "Captured" },
  capturedBy: { de: "erfasst von {who}", en: "captured by {who}" },
  "badge.mail": { de: "Mail", en: "Mail" },
  "badge.forwarded": { de: "Weitergeleitet", en: "Forwarded" },
  forwardedBy: { de: "weitergeleitet von {who}", en: "forwarded by {who}" },
  "badge.reference": { de: "Wie letztes Mal", en: "Same as last time" },
  "badge.referenceMissing": { de: "Bezug nicht gefunden", en: "Reference not found" },
  "badge.phone": { de: "Telefonisch klären", en: "Clarify by phone" },
  "badge.noMailSender": { de: "Kein Mail-Absender", en: "No mail sender" },
  "language.de": { de: "Deutsch", en: "German" },
  "language.en": { de: "Englisch", en: "English" },
  "language.other": { de: "Fremdsprache", en: "Other language" },
  "field.dn": { de: "Nennweite (DN)", en: "Nominal size (DN)" },
  "field.pn": { de: "Druckstufe (PN)", en: "Pressure rating (PN)" },
  "field.werkstoff": { de: "Werkstoff", en: "Material" },
  "field.anschluss": { de: "Anschluss", en: "Connection" },
  "field.medium": { de: "Medium", en: "Medium" },
  "field.liefertermin": { de: "Liefertermin", en: "Delivery date" },
  "field.temperatur": { de: "Temperatur", en: "Temperature" },
  "field.quantity": { de: "Menge", en: "Quantity" },
  "field.product_family": { de: "Produktart", en: "Product type" },
  error: { de: "Eingangsdaten: {error}", en: "Intake data: {error}" },
  channel: { de: "Eingang:", en: "Received via:" },
  channelCapture: { de: "Erfasst", en: "Captured" },
  channelEmail: { de: "E-Mail", en: "E-mail" },
  by: { de: "von {who}", en: "by {who}" },
  forwardedByLabel: { de: "weitergeleitet von", en: "forwarded by" },
  language: { de: "Sprache:", en: "Language:" },
  unsure: { de: "(unsicher)", en: "(unsure)" },
  customer: { de: "Kunde:", en: "Customer:" },
  via: { de: "· über {basis}", en: "· via {basis}" },
  "basis.kontakt": { de: "Kontaktadresse", en: "contact address" },
  "basis.domain": { de: "Firmendomain", en: "company domain" },
  unassigned: { de: "nicht zugeordnet", en: "not assigned" },
  phoneTitle: { de: "Rückfrage telefonisch klären", en: "Clarify by phone" },
  noDraft: { de: "Es wurde keine E-Mail entworfen.", en: "No e-mail was drafted." },
  gapMissing: { de: "Position {n}: {label} fehlt", en: "Position {n}: {label} missing" },
  gapCheck: {
    de: "Position {n}: {label} prüfen (angegeben: {value})",
    en: "Position {n}: {label} check (stated: {value})",
  },
  familyUnknown: { de: "Position {n}: Produktart unklar", en: "Position {n}: product type unclear" },
  senderAdd: { de: "E-Mail des Kunden nachtragen", en: "Add the customer's e-mail" },
  senderPlaceholder: { de: "einkauf@kunde.at", en: "purchasing@customer.com" },
  save: { de: "Speichern", en: "Save" },
  senderSavedResumed: {
    de: "Absender gespeichert — Anfrage wird neu erfasst.",
    en: "Sender saved — the inquiry is being re-extracted.",
  },
  senderSaved: { de: "Absender gespeichert.", en: "Sender saved." },
  senderCustomer: { de: "Kunde: {name}.", en: "Customer: {name}." },
  noteSummaryAnswer: {
    de: "Antwort des Kunden erfassen (Telefon, WhatsApp …)",
    en: "Record the customer's answer (phone, WhatsApp …)",
  },
  noteSummary: { de: "Telefonnotiz zum Vorgang erfassen", en: "Add a phone note to the inquiry" },
  notePlaceholder: {
    de: "z. B. Rückruf Hr. Meier: PN16, Werkstoff GGG40",
    en: "e.g. call-back Mr Meier: PN16, material GGG40",
  },
  noteSave: { de: "Notiz speichern", en: "Save note" },
  noteSavedResumed: {
    de: "Notiz gespeichert — die Anfrage wird neu erfasst.",
    en: "Note saved — the inquiry is being re-extracted.",
  },
  noteSaved: { de: "Notiz gespeichert.", en: "Note saved." },
  refQuestion: { de: "Wie letztes Mal?", en: "Same as last time?" },
  refSearchManually: {
    de: "— bitte früheren Vorgang manuell suchen.",
    en: "— please search for the earlier inquiry manually.",
  },
  refLinked: { de: "Wie letztes Mal:", en: "Same as last time:" },
  openEarlier: { de: "Früheren Vorgang öffnen", en: "Open earlier inquiry" },
  previousQuote: {
    de: "Damaliges Angebot v{version} ({total} netto, versendet {sent})",
    en: "Previous quote v{version} ({total} net, sent {sent})",
  },
  "col.pos": { de: "Pos", en: "Item" },
  "col.article": { de: "Artikel", en: "Article" },
  "col.qty": { de: "Menge", en: "Qty" },
  "col.unitPrice": { de: "Einzelpreis", en: "Unit price" },
  "col.discount": { de: "Rabatt", en: "Discount" },
  "col.total": { de: "Summe", en: "Total" },
});

// Backend phrases shown by these pages. Anchored: a rule only ever
// rewrites the whole phrase it was written for.
registerPhrases([
  // app/followups.py _touch_item + internal_recipient, app/workers/followup.py
  [/^Mail an (\S+@\S+)$/, "Mail to $1"],
  [/^nur in der App$/, "in-app only"],
  [/^nur in der App — SMTP nicht konfiguriert$/, "in-app only — SMTP not configured"],
  [/^nur in der App — Empfänger nicht freigegeben$/, "in-app only — recipient not approved"],
  [/^nur in der App — kein freigebender Prüfer bekannt$/, "in-app only — no approving reviewer known"],
  [/^nur in der App — Prüfer nicht mehr berechtigt$/, "in-app only — reviewer no longer authorised"],
  [/^nur in der App — keine Eskalationsadresse konfiguriert$/, "in-app only — no escalation address configured"],
  [/^nur in der App — Empfänger wäre der Kunde$/, "in-app only — the recipient would be the customer"],
  [/^Zustellung der internen Mail unklar — bitte Postfach prüfen, dann als erledigt markieren$/,
   "Delivery of the internal mail is unclear — please check the mailbox, then mark it as done"],
  [/^überfällig — nicht ausgeführt \(Warteschlange prüfen\)$/, "overdue — not executed (check the queue)"],
  [/^Entwurf wartet auf Freigabe$/, "Draft awaiting approval"],
  [/^Zustellung unklar — bitte Postfach prüfen, die Mail wird nicht erneut gesendet$/,
   "Delivery unclear — please check the mailbox, the mail will not be sent again"],
  [/^überfällig — Entwurf nicht erstellt \(Warteschlange prüfen\)$/, "overdue — draft not created (check the queue)"],
  [/^keine Vorlage für diesen Kontakt$/, "no template for this touch"],
  // app/intake.py flags + unmailable_reason + match_customer
  [/^Kein E-Mail-Absender — Rückfragen und Angebot telefonisch bzw\. manuell klären$/,
   "No e-mail sender — clarify questions and the quote by phone or manually"],
  [/^Interne Weiterleitung ohne erkennbaren Original-Absender — Kunde manuell zuordnen$/,
   "Internal forward without a recognisable original sender — assign the customer manually"],
  [/^Absender ist intern \(keine Weiterleitung erkannt\) — Kunde manuell zuordnen$/,
   "Sender is internal (no forward detected) — assign the customer manually"],
  [/^Absender-Domain (\S+) ist (\d+) Kunden zugeordnet — Kunde manuell zuordnen$/,
   "Sender domain $1 is assigned to $2 customers — assign the customer manually"],
  [/^kein E-Mail-Absender$/, "no e-mail sender"],
  [/^Absender (\S+) ist intern$/, "sender $1 is internal"],
  // app/language.py LANGUAGE_FLAGS
  [/^Anfrage auf Englisch — Kundenausgabe auf Englisch$/, "Inquiry in English — customer output in English"],
  [/^Anfrage nicht auf Deutsch — Kundenausgabe auf Deutsch$/, "Inquiry not in German — customer output in German"],
  [/^Anfrage auf Englisch — Entwürfe sind deutsch$/, "Inquiry in English — drafts are German"],
  [/^Anfrage nicht auf Deutsch — Entwürfe sind deutsch$/, "Inquiry not in German — drafts are German"],
  // app/references.py reference notes
  [/^Bezug auf Anfrage (\S+) vom (\d{2})\.(\d{2})\.(\d{4}) \(Angebot v(\d+)\)$/,
   "Refers to inquiry $1 of $2/$3/$4 (quote v$5)"],
  [/^Bezug auf frühere Anfrage, aber keine gefunden$/, "Refers to an earlier inquiry, but none was found"],
  [/^Bezug auf frühere Anfrage, aber keine gefunden — kein Kunde\/Absender zum Suchen$/,
   "Refers to an earlier inquiry, but none was found — no customer/sender to search by"],
  // app/capture.py notes and errors
  [/^Kundenzuordnung unverändert — Preise sind bereits berechnet$/,
   "Customer assignment unchanged — prices are already calculated"],
  [/^Vorgang nicht gefunden$/, "Inquiry not found"],
  [/^Vorgang ist abgeschlossen$/, "Inquiry is closed"],
  [/^Vorgang hat bereits einen E-Mail-Absender$/, "Inquiry already has an e-mail sender"],
  [/^Vorgang hat keine Nachrichten-ID — Notiz kann nicht zugeordnet werden$/,
   "Inquiry has no message id — the note cannot be attached"],
  [/^E-Mail-Adresse fehlt$/, "E-mail address missing"],
  [/^Adresse nicht verwendbar: kein E-Mail-Absender$/, "Address not usable: no e-mail sender"],
  [/^Adresse nicht verwendbar: Absender (\S+) ist intern$/, "Address not usable: sender $1 is internal"],
  [/^Keine gültige E-Mail-Adresse: (.+)$/, "Not a valid e-mail address: $1"],
  [/^Bitte eine Notiz oder mindestens eine Datei erfassen$/, "Please enter a note or at least one file"],
  [/^Notiz zu lang \(max\. (\d+) Zeichen\)$/, "Note too long (max. $1 characters)"],
  [/^Zu viele Dateien \(max\. (\d+)\)$/, "Too many files (max. $1)"],
  [/^Datei (.+) ist größer als (\d+) MB$/, "File $1 is larger than $2 MB"],
  [/^Ungültige capture_id$/, "Invalid capture_id"],
  // field labels the phone-clarification gap list carries
  // (field_requirement.label_de + SPECIAL_FIELD_LABELS)
  [/^Menge$/, "Quantity"],
  [/^Nennweite \(DN\)$/, "Nominal size (DN)"],
  [/^Druckstufe \(PN\)$/, "Pressure rating (PN)"],
  [/^Werkstoff$/, "Material"],
  [/^Anschlussart$/, "Connection type"],
  [/^Liefertermin$/, "Delivery date"],
  [/^Betriebstemperatur$/, "Operating temperature"],
  [/^Produktart$/, "Product type"],
]);

/** BCP 47 tag of the UI language, for the few formats fmt does not
 *  cover (a locale's default short date keeps the German "30.9.2026"). */
export function locale(): string {
  return getLang() === "en" ? "en-GB" : "de-AT";
}

export function shortDate(iso: string | null | undefined): string {
  return iso ? new Date(iso).toLocaleDateString(locale()) : "—";
}

export function money(value: number | string | null | undefined): string {
  return value == null ? "—" : fmt.money(Number(value));
}

/** t() with a fallback for keys built from stored values (a status the
 *  dictionary does not know shows the stored value, never the key). */
export function tOr(key: string, fallback: string): string {
  const text = t(key);
  return text === key ? fallback : text;
}
