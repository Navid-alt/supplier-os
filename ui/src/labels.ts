// Display labels for stored machine values, in the UI language (German
// by default, English behind the switch — the dictionary lives in
// ./i18n/review.ts). The stored values stay what the backend writes
// (state machine, spec normalization); only what a reviewer READS is
// translated here — an unknown value falls back to itself, never to
// "undefined". The maps are built once at load: switching the language
// reloads the page (see ./i18n).
import { getLang, t } from "./i18n";
import "./i18n/review";

function pick(namespace: string, keys: string[]): Record<string, string> {
  return Object.fromEntries(keys.map((k) => [k, t(`review.${namespace}.${k}`)]));
}

export const INQUIRY_STATUS_DE: Record<string, string> = pick("inquiry", [
  "received", "parsing", "extracting", "gap_check", "awaiting_clarification",
  "matching", "pricing", "in_review", "approved", "sent", "won", "lost",
  "rejected",
]);

export const QUOTE_STATUS_DE: Record<string, string> = pick("quote", [
  "draft", "approved", "sent", "won", "lost", "superseded",
]);

// statuses before the matcher ran: an empty candidate list means "not
// matched YET", not "no catalog hit"
export const PRE_MATCHING = new Set([
  "received", "parsing", "extracting", "gap_check", "awaiting_clarification",
]);

const FAMILY_DE: Record<string, string> = pick("family", [
  "absperrklappe", "kugelhahn", "membranventil", "absperrschieber",
  "strangregulierventil", "rueckflussverhinderer", "regelventil",
]);

const ANSCHLUSS_DE: Record<string, string> = pick("anschluss", [
  "wafer", "lug", "flansch", "IG", "AG", "schweiss", "press",
]);

const MEDIUM_DE: Record<string, string> = pick("medium", [
  "heisswasser", "ruecklauf",
]);

export function label(map: Record<string, string>, value: string): string {
  return map[value] ?? value;
}

export function familyLabel(value: string): string {
  return FAMILY_DE[value] ?? value.charAt(0).toUpperCase() + value.slice(1);
}

function isoDate(value: string): string {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(value);
  if (!m) return value;
  return getLang() === "en" ? `${m[3]}/${m[2]}/${m[1]}` : `${m[3]}.${m[2]}.${m[1]}`;
}

// one spec VALUE for display (scalars and candidate-set members)
export function specValueLabel(field: string, value: unknown): string {
  const text = String(value);
  if (field === "anschluss") return ANSCHLUSS_DE[text] ?? text;
  if (field === "medium") {
    const known = MEDIUM_DE[text];
    return known ?? text.charAt(0).toUpperCase() + text.slice(1);
  }
  return text;
}

// liefertermin is a (start, end) ISO pair: one day or a range
export function liefertermin(value: unknown): string {
  if (!Array.isArray(value) || value.length !== 2) return String(value);
  const [start, end] = value.map((v) => (v == null ? null : String(v)));
  if (start && end && start === end) return isoDate(start);
  if (start && end) return `${isoDate(start)} – ${isoDate(end)}`;
  return isoDate(start ?? end ?? "—");
}

const UNIT_DE: Record<string, string> = pick("unit", ["Stk", "m", "Paar", "Satz"]);

// normalized quantity unit (Stk | m | Paar | Satz); unknown units pass
export function unitLabel(unit: string | null | undefined): string {
  if (unit == null) return "";
  return UNIT_DE[unit] ?? unit;
}

export function actorLabel(actor: string): string {
  return actor.startsWith("worker:") ? t("review.system") : actor;
}

// Browser-locale formatting: de-AT (the product's default, unchanged
// output) or en-GB behind the switch.
const LOCALE = () => (getLang() === "en" ? "en-GB" : "de-AT");

export function formatDay(value: string | Date): string {
  return new Date(value).toLocaleDateString(LOCALE());
}

export function formatDateTime(value: string | Date): string {
  return new Date(value).toLocaleString(LOCALE());
}

export function formatMoney(value: number): string {
  return value.toLocaleString(LOCALE(), { style: "currency", currency: "EUR" });
}

export function formatNumber(value: number, digits = 2): string {
  return value.toLocaleString(LOCALE(), { maximumFractionDigits: digits });
}
