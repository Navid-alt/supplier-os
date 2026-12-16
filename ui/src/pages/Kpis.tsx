import { useCallback, useEffect, useState } from "react";
import "../i18n/kpis";
import { isAbortError } from "../hooks/useVisibilityPoll";
import { getLang, t } from "../i18n";
import { api, request } from "../api";
import KpiBaselineCard from "../components/KpiBaselineCard";
import {
  AcceptanceBreakdown, CoverageBreakdown, FieldAccuracyTable, MetricCard,
  WinRateTrend,
} from "../components/KpiSections";
import type { KpiData, KpiSnapshotRow } from "../kpiTypes";

// Core target metrics first (acceptance, time-to-quote vs baseline,
// follow-up coverage), then the operating numbers. Period = calendar
// month (Europe/Vienna) or all-time; every number carries its
// definition, provisional ones are marked as such. Labels, definitions
// and the period label arrive from the backend in the UI language
// (/kpis/metrics?lang=…); the numbers are the same in every language.

const OPERATING = [
  "inquiries_received", "drafts_created", "quotes_sent", "win_rate_pct",
  "sent_value_eur", "won_value_eur", "touch_rate_pct",
  "auto_match_rate_pct", "clarification_rate_pct",
  "clarification_loop_hours_median", "corrections_total",
  "reply_proposal_agreement_pct",
];
const GUARDRAILS = ["guardrail_alerts", "guardrail_catches",
                    "eur_protected"];

function loadKpis(period: string, langQuery: string, signal?: AbortSignal) {
  return request<KpiData>(
    `/kpis/metrics?period=${encodeURIComponent(period)}${langQuery}`,
    { signal },
  );
}

function monthLabel(key: string, loc: string) {
  const [y, m] = key.split("-").map(Number);
  return new Date(y, m - 1, 1).toLocaleDateString(loc, {
    month: "long", year: "numeric",
  });
}

function previousMonth() {
  const now = new Date();
  const d = new Date(now.getFullYear(), now.getMonth() - 1, 1);
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}`;
}

export default function Kpis() {
  const lang = getLang();
  const loc = lang === "en" ? "en-GB" : "de-AT";
  const langQuery = lang === "en" ? "&lang=en" : "";

  const [period, setPeriod] = useState<string>("all");
  const [data, setData] = useState<KpiData | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [snapshots, setSnapshots] = useState<KpiSnapshotRow[]>([]);

  const load = useCallback((signal?: AbortSignal) => {
    setError(null);
    loadKpis(period, langQuery, signal)
      .then(setData)
      .catch((e) => {
        if (isAbortError(e)) return;
        setError(e.message);
      });
  }, [period, langQuery]);

  useEffect(() => {
    const controller = new AbortController();
    load(controller.signal);
    return () => controller.abort();
  }, [load]);

  useEffect(() => {
    const controller = new AbortController();
    api.kpiSnapshots(controller.signal).then(setSnapshots).catch(() => {});
    return () => controller.abort();
  }, []);

  if (error) return <div className="p-8 text-rose-600">{error}</div>;
  if (!data) return <div className="p-8 text-slate-500">{t("kpis.loading")}</div>;

  const reportMonth = period === "all" ? previousMonth() : period;

  return (
    <div className="max-w-6xl mx-auto p-6 space-y-6">
      <div className="flex flex-wrap items-end justify-between gap-4">
        <div>
          <h2 className="text-lg font-semibold">{t("kpis.title")}</h2>
          <p className="text-sm text-slate-500">
            {t("kpis.intro", {
              ts: new Date(data.computed_at).toLocaleString(loc),
            })}
          </p>
        </div>
        <div className="flex items-center gap-3 text-sm">
          <label className="flex items-center gap-2">
            <span className="text-slate-500">{t("kpis.period")}</span>
            <select
              data-testid="kpi-period"
              value={period}
              onChange={(e) => setPeriod(e.target.value)}
              className="border rounded-lg px-2 py-1.5 bg-white"
            >
              <option value="all">{t("kpis.allTime")}</option>
              {data.available_periods.map((key) => (
                <option key={key} value={key}>{monthLabel(key, loc)}</option>
              ))}
            </select>
          </label>
          <a
            data-testid="kpi-report-pdf"
            href={`/kpis/report.pdf?month=${reportMonth}${langQuery}`}
            target="_blank"
            rel="noreferrer"
            className="bg-slate-900 text-white px-3 py-1.5 rounded-lg"
          >
            {t("kpis.pdfReport", { month: monthLabel(reportMonth, loc) })}
          </a>
        </div>
      </div>

      <section>
        <h3 className="font-medium mb-2">
          {t("kpis.pilot", { label: data.period.label })}
        </h3>
        <div className="grid grid-cols-1 lg:grid-cols-3 gap-4">
          <MetricCard data={data} metric="acceptance_no_touch_pct">
            <AcceptanceBreakdown data={data} />
          </MetricCard>
          <KpiBaselineCard
            baseline={data.details.time_to_quote_baseline}
            current={data.metrics.time_to_quote_hours_median}
            onSaved={() => load()}
          />
          <MetricCard data={data} metric="followup_coverage_pct">
            <CoverageBreakdown data={data} />
          </MetricCard>
        </div>
      </section>

      <section>
        <h3 className="font-medium mb-2">{t("kpis.operations")}</h3>
        <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-4">
          <MetricCard data={data} metric="time_to_quote_hours_median" />
          {OPERATING.map((key) => (
            <MetricCard key={key} data={data} metric={key} />
          ))}
        </div>
      </section>

      <section>
        <h3 className="font-medium mb-1">{t("kpis.priceProtection")}</h3>
        <p className="text-xs text-amber-800 mb-2">
          {t("kpis.provisionalNote", { note: data.provisional_note })}
        </p>
        <div className="grid grid-cols-1 sm:grid-cols-3 gap-4">
          {GUARDRAILS.map((key) => (
            <MetricCard key={key} data={data} metric={key} />
          ))}
        </div>
      </section>

      <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">
        <FieldAccuracyTable data={data} />
        <WinRateTrend data={data} />
      </div>

      {snapshots.length > 0 && (
        <section className="bg-white rounded-xl shadow p-4">
          <h3 className="font-medium mb-2">{t("kpis.archived")}</h3>
          <ul className="text-sm space-y-1">
            {snapshots.filter((s) => s.report).map((s) => (
              <li key={s.id}>
                <a
                  href={`/kpis/snapshots/${s.id}/report.pdf`}
                  target="_blank"
                  rel="noreferrer"
                  className="text-indigo-700 underline"
                >
                  {new Date(s.period_start).toLocaleDateString(loc, {
                    month: "long", year: "numeric",
                    timeZone: "Europe/Vienna",
                  })}
                </a>{" "}
                <span className="text-slate-400">
                  {t("kpis.createdAt", {
                    ts: new Date(s.created_at).toLocaleString(loc),
                  })}
                </span>
              </li>
            ))}
          </ul>
        </section>
      )}
    </div>
  );
}
