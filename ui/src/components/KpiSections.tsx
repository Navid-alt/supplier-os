import { Link } from "react-router-dom";
import "../i18n/kpis";
import { getLang, t, tp } from "../i18n";
import type { KpiData } from "../kpiTypes";

// Building blocks of the KPI page. Every number shows its definition
// (the backend's text, verbatim, in the UI language) — a number without
// its denominator is not evidence.

const LOCALE = getLang() === "en" ? "en-GB" : "de-AT";

// durations: under an hour a "0 h" reads as missing data — a draft that
// took three minutes shows as minutes
export function fmtHours(value: number | null | undefined): string {
  if (value == null) return "—";
  if (value < 1) return t("kpis.minutes", { n: Math.max(1, Math.round(value * 60)) });
  return t("kpis.hours", {
    n: value.toLocaleString(LOCALE, { maximumFractionDigits: 1 }),
  });
}

export function fmtMetric(key: string, value: number | null | undefined) {
  if (value == null) return "—";
  if (key.includes("_hours")) return fmtHours(value);
  if (key.endsWith("_eur") || key.startsWith("eur_")) {
    return value.toLocaleString(LOCALE, {
      style: "currency", currency: "EUR",
    });
  }
  const text = value.toLocaleString(LOCALE, { maximumFractionDigits: 1 });
  return key.endsWith("_pct") ? `${text} %` : text;
}

export function targetState(data: KpiData, key: string) {
  const target = data.targets[key];
  const value = data.metrics[key];
  if (!target) return null;
  const text = t("kpis.target", { op: target.op, value: target.value });
  if (value == null) return { met: null, text };
  const met = target.op === ">=" ? value >= target.value
                                 : value <= target.value;
  return { met, text };
}

function TargetBadge({ state }: {
  state: { met: boolean | null; text: string } | null;
}) {
  if (!state) return null;
  const color = state.met == null
    ? "bg-slate-100 text-slate-600"
    : state.met ? "bg-emerald-100 text-emerald-800"
                : "bg-rose-100 text-rose-800";
  return (
    <span className={`px-2 py-0.5 rounded-full text-xs font-medium ${color}`}>
      {state.text}{" "}
      {state.met == null ? t("kpis.target.noData")
        : state.met ? t("kpis.target.met") : t("kpis.target.missed")}
    </span>
  );
}

export function MetricCard({
  data,
  metric,
  children,
}: {
  data: KpiData;
  metric: string;
  children?: React.ReactNode;
}) {
  const provisional = data.provisional.includes(metric);
  return (
    <div className="bg-white rounded-xl shadow p-4 flex flex-col">
      <div className="flex items-start justify-between gap-2">
        <div className="text-2xl font-semibold tabular-nums">
          {fmtMetric(metric, data.metrics[metric])}
        </div>
        <TargetBadge state={targetState(data, metric)} />
      </div>
      <div className="text-sm font-medium mt-1">
        {data.labels[metric] ?? metric}
        {provisional && (
          <span className="ml-2 px-1.5 py-0.5 rounded text-[10px]
                           bg-amber-100 text-amber-800 align-middle">
            {t("kpis.provisional")}
          </span>
        )}
      </div>
      {children}
      <details className="mt-2">
        <summary className="text-xs text-slate-400 cursor-pointer">
          {t("kpis.definition")}
        </summary>
        <p className="text-xs text-slate-500 mt-1">
          {data.definitions[metric]}
        </p>
      </details>
    </div>
  );
}

export function AcceptanceBreakdown({ data }: { data: KpiData }) {
  const a = data.details.acceptance;
  return (
    <p className="text-xs text-slate-600 mt-2">
      {t("kpis.acceptance", {
        noTouch: a.ohne_eingriff, cohort: a.kohorte,
        touched: a.eingriff_vor_entwurf, notReached: a.nicht_erreicht,
        inProgress: a.noch_in_bearbeitung,
      })}
    </p>
  );
}

export function CoverageBreakdown({ data }: { data: KpiData }) {
  const c = data.details.followup_coverage;
  return (
    <div className="text-xs text-slate-600 mt-2 space-y-1">
      <p>
        {t("kpis.coverage", {
          covered: c.abgedeckt, due: c.faellig,
          threshold: fmtMetric("x_eur", c.schwelle_eur),
          day: c.erster_kundenkontakt_tag,
          source: c.erster_kundenkontakt_quelle
            ? t("kpis.coverage.source", {
                source: tp(c.erster_kundenkontakt_quelle),
              })
            : "",
          byMail: c.per_kunden_mail, byOutcome: c.per_ergebnis,
          notYet: c.noch_nicht_faellig,
        })}
      </p>
      {c.offen.length > 0 && (
        <p>
          {t("kpis.open")}{" "}
          {c.offen.map((id, i) => (
            <span key={id}>
              {i > 0 && ", "}
              <Link to={`/inquiries/${id}`} className="text-indigo-700
                                                       underline">
                {id.slice(0, 8)}
              </Link>
            </span>
          ))}
        </p>
      )}
    </div>
  );
}

const FIELDS = ["dn", "pn", "werkstoff", "anschluss", "medium",
                "liefertermin", "temperatur", "article_no", "unit_price",
                "discount_pct"];
const fieldLabel = (field: string) =>
  FIELDS.includes(field) ? t(`kpis.field.${field}`) : field;

export function FieldAccuracyTable({ data }: { data: KpiData }) {
  const report = data.details.field_corrections;
  const rows = Object.entries(report.felder);
  return (
    <section className="bg-white rounded-xl shadow p-4">
      <h3 className="font-medium">{data.labels.field_corrections}</h3>
      <p className="text-xs text-slate-500 mb-2">
        {t("kpis.positions", {
          n: report.positionen, definition: data.definitions.field_corrections,
        })}
      </p>
      <table className="w-full text-sm">
        <thead className="text-left text-slate-500">
          <tr>
            <th className="py-1">{t("kpis.col.field")}</th>
            <th className="py-1 text-right">{t("kpis.col.corrected")}</th>
            <th className="py-1 text-right">{t("kpis.col.confirmed")}</th>
            <th className="py-1 text-right">{t("kpis.col.rate")}</th>
            <th className="py-1 text-right">{t("kpis.col.accuracy")}</th>
          </tr>
        </thead>
        <tbody>
          {rows.map(([field, f]) => (
            <tr key={field} className="border-t">
              <td className="py-1">
                {fieldLabel(field)}
                {f.art === "preis" && (
                  <span className="text-xs text-slate-400"> {t("kpis.price")}</span>
                )}
              </td>
              <td className="py-1 text-right tabular-nums">{f.korrigiert}</td>
              <td className="py-1 text-right tabular-nums text-slate-500">
                {f.bestaetigt ?? 0}
              </td>
              <td className="py-1 text-right tabular-nums">
                {fmtMetric("x_pct", f.quote_pct)}
              </td>
              <td className="py-1 text-right tabular-nums font-medium">
                {fmtMetric("x_pct", f.genauigkeit_pct)}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      {Object.keys(report.texte).length > 0 && (
        <p className="text-xs text-slate-500 mt-2">
          {t("kpis.textChanges")}{" "}
          {Object.entries(report.texte)
            .map(([k, n]) => `${k} ${n}×`)
            .join(" · ")}
        </p>
      )}
    </section>
  );
}

export function WinRateTrend({ data }: { data: KpiData }) {
  const trend = data.details.win_rate_trend;
  return (
    <section className="bg-white rounded-xl shadow p-4">
      <h3 className="font-medium">{data.labels.win_rate_trend}</h3>
      <p className="text-xs text-slate-500 mb-3">
        {data.definitions.win_rate_trend}
      </p>
      <div className="flex items-end gap-2 h-32">
        {trend.map((t_) => (
          <div key={t_.monat} className="flex-1 flex flex-col items-center
                                        justify-end h-full">
            <span className="text-[10px] text-slate-500 tabular-nums">
              {t_.quote_pct == null ? "—" : `${Math.round(t_.quote_pct)} %`}
            </span>
            <div
              title={t("kpis.wonLost", {
                label: t_.label, won: t_.gewonnen, lost: t_.verloren,
              })}
              className={`w-full rounded-t ${
                t_.quote_pct == null ? "bg-slate-100" : "bg-indigo-500"}`}
              style={{ height: `${t_.quote_pct == null ? 4
                                  : Math.max(4, t_.quote_pct)}%` }}
            />
            <span className="text-[10px] text-slate-400 mt-1">
              {t_.monat.slice(5)}/{t_.monat.slice(2, 4)}
            </span>
          </div>
        ))}
      </div>
    </section>
  );
}
