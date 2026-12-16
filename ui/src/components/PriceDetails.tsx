import { t, tp } from "../i18n";
import "../i18n/review";
import { Alert, alertText } from "./alertText";

// Price transparency for one position: the rules that set the price
// (incl. "Rabattgruppe AKE: 35 % ersetzt Stammrabatt 12 %"), then every
// alert as a chip — from the quote line, or the reason a position has
// no quote line at all. The backend's notes are German; tp() translates
// them at display time behind the language switch.

interface RuleEntry {
  rule?: string;
  note?: string;
  pct?: number;
}

export default function PriceDetails({
  appliedRules,
  pricingAlerts,
}: {
  appliedRules?: Record<string, unknown> | null;
  pricingAlerts?: Alert[];
}) {
  const rules = Array.isArray(appliedRules?.rules)
    ? (appliedRules!.rules as RuleEntry[])
    : [];
  const alerts = [
    ...(Array.isArray(appliedRules?.alerts)
      ? (appliedRules!.alerts as Alert[])
      : []),
    ...(pricingAlerts ?? []),
  ];
  if (rules.length === 0 && alerts.length === 0) return null;

  return (
    <div className="mb-2 space-y-1" data-testid="price-details">
      {rules.length > 0 && (
        <p className="text-xs text-slate-500">
          {t("review.priceRules")}{" "}
          {rules
            .map((r) => r.note ? tp(r.note)
                        : `${r.rule ?? t("review.rule")} ${r.pct ?? "?"} %`)
            .join(" · ")}
        </p>
      )}
      {alerts.length > 0 && (
        <div className="flex flex-wrap gap-2">
          {alerts.map((a, i) => (
            <span
              key={i}
              className="px-2 py-0.5 rounded-full text-xs bg-rose-100 text-rose-800"
            >
              {alertText(a)}
            </span>
          ))}
        </div>
      )}
    </div>
  );
}
