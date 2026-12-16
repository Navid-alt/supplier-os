// Text for every alert kind the backend emits (pricing guards, quote
// builder, gap check): the German map ALERT_TEXT (the product's default)
// and its English twin ALERT_TEXT_EN behind the language switch.
// tests/test_alert_labels.py parses the keys of ALERT_TEXT and fails when
// app/ emits a kind that has no entry here — so a new alert can never
// render as "Rabatt undefined% über undefined%" — and pins the English
// map to the same key set. A backend-written `note` is shown as it is
// in German and through the phrase rules (tp) in English. Unknown kinds
// (and missing fields) still fall back to readable text.
import { getLang, t, tp } from "../i18n";
import "../i18n/review";

export interface Alert {
  kind?: string;
  [key: string]: unknown;
}

const LOCALE = () => (getLang() === "en" ? "en-GB" : "de-AT");

function num(value: unknown): string {
  return typeof value === "number" && Number.isFinite(value)
    ? value.toLocaleString(LOCALE(), { maximumFractionDigits: 2 })
    : "?";
}

function euro(value: unknown): string {
  return typeof value === "number" && Number.isFinite(value)
    ? value.toLocaleString(LOCALE(), { style: "currency", currency: "EUR" })
    : "?";
}

function str(value: unknown): string {
  return value == null ? "" : String(value);
}

export const ALERT_TEXT: Record<string, (a: Alert) => string> = {
  margin_floor: (a) =>
    `Marge ${num(a.margin_pct)} % unter Mindestmarge ${num(a.floor_pct)} %` +
    (a.floor_source && a.floor_source !== "Standard"
      ? ` (${str(a.floor_source)})`
      : "") +
    (a.cost != null
      ? ` · EK ${euro(a.cost)}${a.cost_source ? ` (${str(a.cost_source)})` : ""}`
      : ""),
  discount_anomaly: (a) =>
    `Rabatt ${num(a.discount_pct)} % über Warnschwelle ${num(a.threshold_pct)} %`,
  discount_history: (a) =>
    a.note
      ? str(a.note)
      : `Rabatt weicht vom bisher Üblichen ab: aktuell ${num(a.current_pct)} %, ` +
        `bisher ${num(a.reference_pct)} %`,
  rule_not_evaluated: (a) =>
    a.note
      ? str(a.note)
      : `Preisregel „${str(a.rule)}“ wurde nicht angewendet`,
  rule_precedence: (a) =>
    a.note
      ? str(a.note)
      : `Allgemeine Regel „${str(a.rule)}“ ersetzt eine Kundenkondition — bitte prüfen`,
  quantity_missing: () => "Menge fehlt — Position nicht bepreist",
  candidates_excluded: (a) =>
    a.note
      ? str(a.note)
      : "Katalogtreffer ausgeschlossen (Temperatur) — Position nicht bepreist",
  list_price_missing: (a) =>
    `Kein Listenpreis im Katalog${a.article_no ? ` (${str(a.article_no)})` : ""}` +
    " — Position nicht bepreist",
  missing: (a) => `Pflichtangabe fehlt${a.field ? `: ${str(a.field)}` : ""}`,
  verify: (a) =>
    `Wert prüfen${a.field ? `: ${str(a.field)}` : ""}` +
    (a.value != null ? ` = ${str(a.value)}` : ""),
  // a reviewer's free-text question in a clarification round
  question: (a) => `Frage an den Kunden${a.text ? `: ${str(a.text)}` : ""}`,
  // tender bid-arc reminders (app/tenders/reminders.py); the backend's
  // own text names the deadline, the fallback never reads 'undefined'
  frist_t7: (a) => (a.text ? str(a.text) : "Frist in 7 Tagen"),
  frist_t3: (a) => (a.text ? str(a.text) : "Frist in 3 Tagen"),
  frist_t1: (a) => (a.text ? str(a.text) : "Frist morgen oder heute"),
  frist_abgelaufen: (a) =>
    a.text ? str(a.text) : "Frist abgelaufen — Verfahren nachziehen",
  los_frist_abgelaufen: (a) =>
    a.text ? str(a.text) : "Frist eines Loses abgelaufen — weitere Lose offen",
  frist_unbekannt: (a) =>
    a.text ? str(a.text) : "Keine belastbare Frist bekannt",
  spaetester_start: (a) =>
    a.text ? str(a.text) : "Spätester Bearbeitungsstart erreicht",
};

// Same kinds, English wording; backend notes and texts pass through the
// phrase rules. Keys are pinned to ALERT_TEXT's by the test.
export const ALERT_TEXT_EN: Record<string, (a: Alert) => string> = {
  margin_floor: (a) =>
    t("review.alert.marginFloor", { margin: num(a.margin_pct), floor: num(a.floor_pct) }) +
    (a.floor_source && a.floor_source !== "Standard"
      ? ` (${tp(str(a.floor_source))})`
      : "") +
    (a.cost != null
      ? t("review.alert.cost", { cost: euro(a.cost) }) +
        (a.cost_source ? ` (${tp(str(a.cost_source))})` : "")
      : ""),
  discount_anomaly: (a) =>
    t("review.alert.discountAnomaly", { discount: num(a.discount_pct), threshold: num(a.threshold_pct) }),
  discount_history: (a) =>
    a.note
      ? tp(str(a.note))
      : t("review.alert.discountHistory", { current: num(a.current_pct), reference: num(a.reference_pct) }),
  rule_not_evaluated: (a) =>
    a.note ? tp(str(a.note)) : t("review.alert.ruleNotEvaluated", { rule: str(a.rule) }),
  rule_precedence: (a) =>
    a.note ? tp(str(a.note)) : t("review.alert.rulePrecedence", { rule: str(a.rule) }),
  quantity_missing: () => t("review.alert.quantityMissing"),
  candidates_excluded: (a) =>
    a.note ? tp(str(a.note)) : t("review.alert.candidatesExcluded"),
  list_price_missing: (a) =>
    t("review.alert.listPriceMissing") +
    (a.article_no ? ` (${str(a.article_no)})` : "") +
    t("review.alert.notPriced"),
  missing: (a) =>
    t("review.alert.missing") + (a.field ? `: ${tp(str(a.field))}` : ""),
  verify: (a) =>
    t("review.alert.verify") + (a.field ? `: ${tp(str(a.field))}` : "") +
    (a.value != null ? ` = ${tp(str(a.value))}` : ""),
  question: (a) => t("review.alert.question") + (a.text ? `: ${str(a.text)}` : ""),
  frist_t7: (a) => (a.text ? tp(str(a.text)) : t("review.alert.frist_t7")),
  frist_t3: (a) => (a.text ? tp(str(a.text)) : t("review.alert.frist_t3")),
  frist_t1: (a) => (a.text ? tp(str(a.text)) : t("review.alert.frist_t1")),
  frist_abgelaufen: (a) =>
    a.text ? tp(str(a.text)) : t("review.alert.frist_abgelaufen"),
  los_frist_abgelaufen: (a) =>
    a.text ? tp(str(a.text)) : t("review.alert.los_frist_abgelaufen"),
  frist_unbekannt: (a) =>
    a.text ? tp(str(a.text)) : t("review.alert.frist_unbekannt"),
  spaetester_start: (a) =>
    a.text ? tp(str(a.text)) : t("review.alert.spaetester_start"),
};

export function alertText(alert: Alert | null | undefined): string {
  const english = getLang() === "en";
  const table = english ? ALERT_TEXT_EN : ALERT_TEXT;
  const render = alert?.kind ? table[alert.kind] : undefined;
  if (render) return render(alert as Alert);
  const rawNote = alert && typeof alert.note === "string" ? alert.note : null;
  const note = rawNote == null ? "" : `: ${english ? tp(rawNote) : rawNote}`;
  const head = english ? t("review.alert.fallback") : "Prüfhinweis";
  return `${head}${alert?.kind ? ` (${alert.kind})` : ""}${note}`;
}
