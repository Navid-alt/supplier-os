import { useEffect, useState } from "react";
import "../i18n/kpis";
import { getLang, t, tp } from "../i18n";
import { api, ApiError } from "../api";
import type { BaselineData, KpiDetails } from "../kpiTypes";
import { fmtHours } from "./KpiSections";

// The diagnostic baseline the pilot contract judges time-to-quote
// against. Every save is a NEW row with the reviewer as actor (the
// history below is the audit trail); nothing is ever overwritten.

const LOCALE = getLang() === "en" ? "en-GB" : "de-AT";

function num(n: number | null | undefined, digits = 1) {
  return n == null
    ? "—"
    : n.toLocaleString(LOCALE, { maximumFractionDigits: digits });
}

export default function KpiBaselineCard({
  baseline,
  current,
  onSaved,
}: {
  baseline: KpiDetails["time_to_quote_baseline"];
  current: number | null;
  onSaved: () => void;
}) {
  const [data, setData] = useState<BaselineData | null>(null);
  const [editing, setEditing] = useState(false);
  const [value, setValue] = useState("");
  const [measuredOn, setMeasuredOn] = useState("");
  const [note, setNote] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const load = () => api.kpiBaseline().then(setData).catch(() => {});
  useEffect(() => {
    load();
  }, []);

  const save = async () => {
    setBusy(true);
    setError(null);
    try {
      setData(await api.setKpiBaseline(value, measuredOn, note));
      setEditing(false);
      setValue("");
      setNote("");
      onSaved();
    } catch (e) {
      setError(e instanceof ApiError ? tp(e.message) : String(e));
    } finally {
      setBusy(false);
    }
  };

  const halved = baseline?.halbiert;
  return (
    <div className="bg-white rounded-xl shadow p-4">
      <div className="flex items-start justify-between">
        <div>
          <div className="text-sm font-medium">
            {t("kpis.baseline.title")}
          </div>
          <div className="text-2xl font-semibold tabular-nums mt-1">
            {fmtHours(current)}
            <span className="text-base text-slate-400 font-normal">
              {" "}/ {fmtHours(data?.current?.value_hours ?? null)}
            </span>
          </div>
        </div>
        {baseline && (
          <span
            className={`px-2 py-0.5 rounded-full text-xs font-medium ${
              halved == null
                ? "bg-slate-100 text-slate-600"
                : halved
                  ? "bg-emerald-100 text-emerald-800"
                  : "bg-amber-100 text-amber-800"
            }`}
          >
            {halved == null
              ? t("kpis.baseline.halvedUnknown")
              : halved
                ? t("kpis.baseline.halved")
                : t("kpis.baseline.notHalved")}
          </span>
        )}
      </div>
      <div className="text-xs text-slate-500 mt-2">
        {data?.current
          ? t("kpis.baseline.current", {
              date: new Date(data.current.measured_on).toLocaleDateString(LOCALE),
              actor: data.current.actor,
              note: data.current.note ? ` — ${data.current.note}` : "",
            })
          : t("kpis.baseline.none")}
      </div>

      {editing ? (
        <form
          className="mt-3 grid grid-cols-3 gap-2 text-sm"
          onSubmit={(e) => {
            e.preventDefault();
            save();
          }}
        >
          <label className="flex flex-col">
            <span className="text-xs text-slate-500">{t("kpis.baseline.hours")}</span>
            <input
              required
              inputMode="decimal"
              value={value}
              onChange={(e) => setValue(e.target.value)}
              placeholder={t("kpis.baseline.hoursPlaceholder")}
              className="border rounded px-2 py-1"
            />
          </label>
          <label className="flex flex-col">
            <span className="text-xs text-slate-500">{t("kpis.baseline.measuredOn")}</span>
            <input
              required
              type="date"
              value={measuredOn}
              onChange={(e) => setMeasuredOn(e.target.value)}
              className="border rounded px-2 py-1"
            />
          </label>
          <label className="flex flex-col">
            <span className="text-xs text-slate-500">{t("kpis.baseline.note")}</span>
            <input
              value={note}
              onChange={(e) => setNote(e.target.value)}
              placeholder={t("kpis.baseline.notePlaceholder")}
              className="border rounded px-2 py-1"
            />
          </label>
          <div className="col-span-3 flex gap-3 items-center">
            <button
              disabled={busy}
              className="bg-slate-900 text-white px-3 py-1.5 rounded-lg
                         disabled:opacity-50"
            >
              {t("kpis.baseline.save")}
            </button>
            <button
              type="button"
              onClick={() => setEditing(false)}
              className="text-slate-500 underline"
            >
              {t("kpis.baseline.cancel")}
            </button>
            {error && <span className="text-rose-600">{error}</span>}
          </div>
        </form>
      ) : (
        <button
          onClick={() => setEditing(true)}
          className="mt-3 text-sm text-indigo-700 underline"
        >
          {data?.current ? t("kpis.baseline.change") : t("kpis.baseline.enter")}
        </button>
      )}

      {data && data.history.length > 1 && (
        <details className="mt-2">
          <summary className="text-xs text-slate-500 cursor-pointer">
            {t("kpis.baseline.history", { n: data.history.length })}
          </summary>
          <ul className="text-xs text-slate-600 mt-1 space-y-0.5">
            {data.history.map((h) => (
              <li key={h.set_at}>
                {t("kpis.baseline.historyRow", {
                  ts: new Date(h.set_at).toLocaleString(LOCALE),
                  hours: num(h.value_hours),
                  date: new Date(h.measured_on).toLocaleDateString(LOCALE),
                  actor: h.actor,
                })}
              </li>
            ))}
          </ul>
        </details>
      )}
    </div>
  );
}
