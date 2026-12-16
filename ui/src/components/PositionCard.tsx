import { useState } from "react";
import { api, PositionView } from "../api";
import { t, tp } from "../i18n";
import { familyLabel, formatMoney, unitLabel } from "../labels";
import ConfirmDialog, { parseLocalizedNumber } from "./ConfirmDialog";
import PriceDetails from "./PriceDetails";
import { formatSpec, specText } from "./specFormat";
import {
  UncertainBadge,
  UncertainCount,
  uncertainTitle,
} from "./Uncertainty";

// Spec chips in display order; labels live in i18n/review.ts
const FIELDS = [
  "dn", "pn", "werkstoff", "anschluss", "medium", "liefertermin", "temperatur",
];

const euro = formatMoney;

export default function PositionCard({
  position: p,
  editable,
  preMatching,
  busy,
  act,
}: {
  position: PositionView;
  editable: boolean;
  preMatching: boolean;
  busy: boolean;
  act: (fn: () => Promise<unknown>) => void;
}) {
  const [editField, setEditField] = useState<string | null>(null);
  const [editValue, setEditValue] = useState("");
  const [pricePrompt, setPricePrompt] = useState<
    "discount_pct" | "unit_price" | null
  >(null);
  const chosen = p.candidates.find((c) => c.chosen);

  return (
    <section
      className="bg-white rounded-xl shadow p-4"
      data-testid="position-card"
      data-line-no={p.line_no}
    >
      <div className="flex items-baseline justify-between mb-2">
        <h3 className="font-medium">
          {t("review.position", { n: p.line_no })}
          {p.quantity != null && ` — ${p.quantity} ${unitLabel(p.unit)}`}
          {p.family && ` · ${familyLabel(p.family)}`}
          <UncertainCount uncertain={p.uncertain} />
        </h3>
        {p.line ? (
          <span className="tabular-nums">
            {Number(p.line.discount_pct) !== 0
              ? <>{euro(p.line.unit_price)} · −{p.line.discount_pct}% ={" "}</>
              : <>{euro(p.line.unit_price)} ={" "}</>}
            <b>{euro(p.line.line_total)}</b>
          </span>
        ) : preMatching ? (
          <span className="text-slate-500 text-sm">
            {t("review.matchingAfterClarification")}
          </span>
        ) : (
          <span className="text-rose-600 text-sm font-medium">
            {t("review.noQuoteLine")}
          </span>
        )}
      </div>
      {p.free_text && (
        <p className="text-xs text-slate-400 mb-2">„{p.free_text}"</p>
      )}

      <div className="flex flex-wrap gap-2 mb-3">
        {FIELDS.map((field) => {
          const value = p.specs[field];
          const conf = p.confidence?.[field];
          const unsure = p.uncertain != null && field in p.uncertain;
          const low = unsure || (conf != null && conf < 0.85);
          if (editField === field) {
            return (
              <form
                key={field}
                className="inline-flex items-center gap-1"
                onSubmit={(e) => {
                  e.preventDefault();
                  act(() => api.editSpec(p.id, field, editValue || null));
                  setEditField(null);
                }}
              >
                <input
                  autoFocus
                  aria-label={t(`review.field.${field}`)}
                  value={editValue}
                  onChange={(e) => setEditValue(e.target.value)}
                  className="border rounded px-2 py-1 text-sm w-52"
                />
                <button className="text-emerald-700 text-sm">
                  {t("review.ok")}
                </button>
                <button
                  type="button"
                  onClick={() => setEditField(null)}
                  className="text-slate-400 text-sm"
                >
                  ✕
                </button>
              </form>
            );
          }
          return (
            <button
              key={field}
              disabled={!editable || busy}
              title={
                unsure
                  ? uncertainTitle(p.uncertain?.[field])
                  : conf != null
                    ? t("review.confidenceTitle", { pct: (conf * 100).toFixed(0) })
                    : undefined
              }
              onClick={() => {
                setEditField(field);
                setEditValue(value == null ? "" : specText(p, field, value));
              }}
              className={`px-2 py-1 rounded-lg text-sm border
                ${value == null
                  ? "border-dashed border-slate-300 text-slate-400"
                  : low
                    ? "border-amber-300 bg-amber-50 text-amber-900"
                    : "border-slate-200 bg-slate-50 text-slate-700"}`}
            >
              {t(`review.field.${field}`)}:{" "}
              {value == null ? "—" : formatSpec(field, value)}
              {unsure ? <UncertainBadge conf={p.uncertain?.[field]} /> : low && " ⚠"}
            </button>
          );
        })}
      </div>

      <PriceDetails
        appliedRules={p.line?.applied_rules}
        pricingAlerts={p.pricing_alerts}
      />

      <details open={!chosen}>
        <summary className="text-sm text-slate-500 cursor-pointer">
          {t("review.matching")}
          {chosen
            ? `: ${chosen.article_no}`
            : preMatching
              ? t("review.notYetMatched")
              : t("review.matchOpen")}
        </summary>
        <ul className="mt-2 space-y-1">
          {p.candidates.map((c) => (
            <li
              key={c.id}
              data-testid="candidate"
              data-layer={c.layer}
              data-chosen={c.chosen ? "true" : "false"}
              className={`flex items-center justify-between rounded-lg px-3
                py-2 text-sm ${c.chosen
                  ? "bg-emerald-50"
                  : c.layer === "ausgeschlossen"
                    ? "bg-rose-50 text-slate-500"
                    : "bg-slate-50"}`}
            >
              <div>
                <b>{c.article_no}</b> — {c.name}
                <div className="text-xs text-slate-500">{tp(c.reasoning)}</div>
              </div>
              {!c.chosen && editable && (
                <button
                  disabled={busy}
                  onClick={() => act(() => api.chooseMatch(p.id, c.id))}
                  className="text-indigo-700 underline text-sm shrink-0 ml-3"
                >
                  {t("review.choose")}
                </button>
              )}
            </li>
          ))}
          {p.candidates.length === 0 && (
            <li className="text-sm text-slate-400">
              {preMatching
                ? t("review.matchingFollows")
                : t("review.noCatalogHit")}
            </li>
          )}
        </ul>
      </details>

      {p.line && editable && (
        <div className="mt-2 text-sm space-x-3">
          <button
            disabled={busy}
            className="text-slate-500 underline"
            onClick={() => setPricePrompt("discount_pct")}
          >
            {t("review.changeDiscount")}
          </button>
          <button
            disabled={busy}
            className="text-slate-500 underline"
            onClick={() => setPricePrompt("unit_price")}
          >
            {t("review.changePrice")}
          </button>
        </div>
      )}

      {p.line && (
        <ConfirmDialog
          open={pricePrompt !== null}
          title={
            pricePrompt === "discount_pct"
              ? t("review.changeDiscountPrompt")
              : t("review.changePricePrompt")
          }
          confirmLabel={t("review.save")}
          input={{
            defaultValue:
              pricePrompt === "discount_pct"
                ? String(p.line.discount_pct)
                : String(p.line.unit_price),
            numeric: true,
          }}
          onCancel={() => setPricePrompt(null)}
          onConfirm={(raw) => {
            const field = pricePrompt;
            setPricePrompt(null);
            const parsed = parseLocalizedNumber(raw);
            if (field && parsed !== null) {
              act(() => api.overrideLine(p.line!.id, field, parsed));
            }
          }}
        />
      )}
    </section>
  );
}
