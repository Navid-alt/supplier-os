// Aufgaben über dem Posteingang: fällige Nachfassungen (interne
// Erinnerungen an Tag 3, Kunden-Entwürfe zur Freigabe, nicht ausgeführte
// Kontakte), Eskalationen (Tag 20) und "Ergebnis fehlt" — versendete
// Angebote, deren Nachfass-Kette ausgelaufen ist, ohne erfasstes
// Ergebnis. Dort ist "Keine Antwort" nur vorgeschlagen; ein Mensch
// bestätigt.
import { useCallback, useState } from "react";
import { useNavigate } from "react-router-dom";
import { ApiError } from "../api";
import { isAbortError, useVisibilityPoll } from "../hooks/useVisibilityPoll";
import { t, tp } from "../i18n";
import { money, shortDate, tOr } from "../i18n/core";
import {
  reviewApi, Worklist as WorklistData, WorklistTouch,
} from "../reviewApi";
import OutcomePicker from "./OutcomePicker";

export default function Worklist() {
  const [data, setData] = useState<WorklistData | null>(null);
  const [error, setError] = useState<string | null>(null);
  const navigate = useNavigate();

  const load = useCallback(async (signal?: AbortSignal) => {
    try {
      const next = await reviewApi.worklist(signal);
      setData(next);
      setError(null);
    } catch (e) {
      if (isAbortError(e)) return;
      setError(
        t("worklist.loadError", {
          error: e instanceof Error ? tp(e.message) : String(e),
        }),
      );
    }
  }, []);

  useVisibilityPoll(load, 15000);

  const total = data
    ? data.followups_due.length +
      data.escalations.length +
      data.outcome_missing.length
    : 0;
  if (!data || total === 0) {
    if (!error) return null;
    return (
      <div
        role="alert"
        className="mb-4 rounded-xl border border-rose-200 bg-rose-50 px-4 py-2 text-sm text-rose-800"
      >
        {error}
      </div>
    );
  }

  const done = async (item: WorklistTouch) => {
    setError(null);
    try {
      await reviewApi.followupDone(item.followup_id);
      load();
    } catch (e) {
      setError(e instanceof ApiError ? e.message : String(e));
    }
  };

  const touchRows = (items: WorklistTouch[]) =>
    items.map((item) => (
      <li key={item.followup_id}
          className="flex items-center justify-between gap-3 py-2">
        <button
          onClick={() => navigate(`/inquiries/${item.inquiry_id}`)}
          className="text-left min-w-0"
        >
          <span className={`px-2 py-0.5 rounded-full text-xs mr-2
            ${item.kind === "customer"
              ? "bg-indigo-100 text-indigo-800"
              : item.kind === "escalation"
                ? "bg-rose-100 text-rose-800"
                : "bg-slate-200 text-slate-700"}`}>
            {tOr(`worklist.kind.${item.kind}`, item.kind)}
          </span>
          <span className="font-medium">{item.sender_email}</span>
          <span className="text-slate-500">
            {" "}· {item.subject ?? t("worklist.inquiry")} ·{" "}
            {t("worklist.quoteDue", {
              version: item.quote_version ?? "",
              total: money(item.quote_total),
              due: shortDate(item.due_at),
            })}
          </span>
          <span className="block text-xs text-slate-500">{tp(item.note)}</span>
        </button>
        {item.kind !== "customer" && (
          <button
            onClick={() => done(item)}
            className="text-emerald-700 underline text-sm shrink-0"
          >
            {t("worklist.done")}
          </button>
        )}
      </li>
    ));

  return (
    <div className="bg-white rounded-xl shadow p-4 mb-6 space-y-4 text-sm"
         data-testid="worklist">
      {error && <p className="text-rose-600">{error}</p>}
      {data.escalations.length > 0 && (
        <section>
          <h3 className="font-medium text-rose-800">
            {t("worklist.escalations", { n: data.escalations.length })}
          </h3>
          <ul className="divide-y">{touchRows(data.escalations)}</ul>
        </section>
      )}
      {data.followups_due.length > 0 && (
        <section>
          <h3 className="font-medium">
            {t("worklist.followupsDue", { n: data.followups_due.length })}
          </h3>
          <ul className="divide-y">{touchRows(data.followups_due)}</ul>
        </section>
      )}
      {data.outcome_missing.length > 0 && (
        <section>
          <h3 className="font-medium">
            {t("worklist.outcomeMissing", { n: data.outcome_missing.length })}
          </h3>
          <p className="text-xs text-slate-500">
            {t("worklist.outcomeHint", { days: data.grace_days })}
          </p>
          <ul className="divide-y">
            {data.outcome_missing.map((item) => (
              <li key={item.inquiry_id}
                  className="flex items-start justify-between gap-3 py-2">
                <button
                  onClick={() => navigate(`/inquiries/${item.inquiry_id}`)}
                  className="text-left min-w-0"
                >
                  <span className="font-medium">{item.sender_email}</span>
                  <span className="text-slate-500">
                    {" "}· {item.subject ?? t("worklist.inquiry")} ·{" "}
                    {t("worklist.quoteSent", {
                      version: item.quote_version ?? "",
                      sent: shortDate(item.sent_at),
                      total: money(item.quote_total),
                    })}
                  </span>
                  {item.customer_replied && (
                    <span className="block text-xs text-violet-700">
                      {t("worklist.customerReplied")}
                    </span>
                  )}
                </button>
                <OutcomePicker
                  compact
                  inquiryId={item.inquiry_id}
                  suggested={item.suggested_reason}
                  onDone={load}
                />
              </li>
            ))}
          </ul>
        </section>
      )}
    </div>
  );
}
