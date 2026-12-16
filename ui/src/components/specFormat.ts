// Display of stored spec values. Pair fields are ONE value shaped as a
// two-element array (liefertermin [start, end], temperatur [min, max]);
// every other array is a candidate set. formatSpec shows the stored
// value as it is (the chip); the edit field MUST start from the server's
// spec_text (app.normalization.format_spec), the text that normalizes
// back to exactly the stored value — submitting it unchanged is how a
// reviewer confirms an uncertain reading, and 'AG / IG' or
// '2026-10-12 / 2026-10-18' was refused as not interpretable.

import { getLang, t } from "../i18n";
import { liefertermin, specValueLabel } from "../labels";

function num(v: number): string {
  return getLang() === "en" ? String(v) : String(v).replace(".", ",");
}

export function formatTemperatur(value: unknown): string {
  if (!Array.isArray(value) || value.length !== 2) return String(value);
  const [lo, hi] = value as (number | null)[];
  if (lo == null && hi == null) return "—";
  if (lo == null) return t("review.temp.max", { v: num(hi as number) });
  if (hi == null) return t("review.temp.min", { v: num(lo) });
  if (lo === hi) return `${num(hi)} °C`;
  return t("review.temp.range", { lo: num(lo), hi: num(hi) });
}

export function formatSpec(field: string, value: unknown): string {
  if (field === "temperatur") return formatTemperatur(value);
  if (field === "liefertermin") return liefertermin(value);
  if (Array.isArray(value))
    return value.map((v) => specValueLabel(field, v)).join(" / ");
  return specValueLabel(field, value);
}

export function specText(
  position: { spec_text?: Record<string, string> },
  field: string,
  value: unknown,
): string {
  return position.spec_text?.[field] ?? formatSpec(field, value);
}
