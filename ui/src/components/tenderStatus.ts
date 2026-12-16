// Bezeichnungen der Verfahrens-Status (procedure.P) — eine Quelle für
// Liste und Detailseite. Sprachabhängig über das i18n-Wörterbuch
// (ui/src/i18n/tenders.ts); die gespeicherten Werte bleiben englische
// Maschinenwerte, gelesen wird in der UI-Sprache.
import "../i18n/tenders";
import { t } from "../i18n";

function labels(prefix: string, keys: string[]): Record<string, string> {
  return Object.fromEntries(keys.map((key) => [key, t(`tenders.${prefix}.${key}`)]));
}

export const STATUS_LABEL: Record<string, string> = labels("status", [
  "discovered", "screened", "docs_pending", "assessed", "expired",
  "decided_bid", "decided_pass", "package_draft", "package_ready",
  "submitted", "closed",
]);

// Verdikt der deterministischen Go/No-go-Prüfung (gonogo.py) — der
// gespeicherte Wert bleibt englisch, gelesen wird in der UI-Sprache
export const VERDICT_LABEL: Record<string, string> = labels("verdict", [
  "go", "conditional", "unknown", "no-go",
]);

// Kriterien-Familien (tender_criterion.family)
export const FAMILY_LABEL: Record<string, string> = labels("family", [
  "ausschluss", "eignung-befugt", "eignung-wirtschaftlich",
  "eignung-technisch", "formal", "produkt", "sonstig",
]);
