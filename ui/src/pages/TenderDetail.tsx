// Verfahrens-Detail (S7f): Verdikt + Gründe, Nachweis-Check in vier
// Abschnitten, Kriterienliste, die menschlichen Entscheidungsknöpfe.
// Die Knöpfe sind die HUMAN-ONLY-Kanten der Zustandsmaschine — der
// Server weist alles andere ab (409), die Seite zeigt das ehrlich an.
// Vom Backend geschriebene Gründe (Verdikt, Nachweis-Zeilen, Rechtslage,
// Frist-Anomalie) laufen durch tp(): Regelübersetzung, nie frei;
// Kriterien-Zitate und Titel sind Daten und bleiben, wie sie sind.
import { useCallback, useEffect, useState } from "react";
import { useParams } from "react-router-dom";
import "../i18n/tenders";
import { isAbortError } from "../hooks/useVisibilityPoll";
import { t, tp } from "../i18n";
import { api, ApiError, ProcedureDetail } from "../api";
import AnswerDrafts from "../components/AnswerDrafts";
import CriteriaList from "../components/CriteriaList";
import DeadlineBadge, {
  fristLabel,
  formatVienna,
} from "../components/DeadlineBadge";
import ReminderList from "../components/TenderReminders";
import {
  FAMILY_LABEL, STATUS_LABEL, VERDICT_LABEL,
} from "../components/tenderStatus";

const SECTION_META: [string, string][] = [
  ["fehlt", "border-red-300"],
  ["unklar", "border-slate-300"],
  ["beschaffbar", "border-amber-300"],
  ["gedeckt", "border-green-300"],
];

export default function TenderDetail() {
  const { id } = useParams<{ id: string }>();
  const [detail, setDetail] = useState<ProcedureDetail | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const load = useCallback((signal?: AbortSignal) => {
    if (!id) return;
    api.procedure(id, signal)
      .then(setDetail)
      .catch((e) => {
        if (isAbortError(e)) return;
        setError(e instanceof ApiError ? tp(e.message) : t("tenders.error"));
      });
  }, [id]);

  useEffect(() => {
    const controller = new AbortController();
    load(controller.signal);
    return () => controller.abort();
  }, [load]);

  const decide = async (decision: string) => {
    if (!id) return;
    setBusy(true);
    setError(null);
    try {
      await api.decideProcedure(id, decision);
      load();
    } catch (e) {
      setError(e instanceof ApiError
        ? tp(String(e.message))
        : t("tenders.detail.decisionFailed"));
    } finally {
      setBusy(false);
    }
  };

  if (!detail) {
    return (
      <div className="p-8 text-slate-500">
        {error ? (
          <span className="text-red-600">
            {t("tenders.detail.errorPrefix", { error })}
          </span>
        ) : (
          t("tenders.loading")
        )}
      </div>
    );
  }

  // buttons mirror the machine's HUMAN-legal edges per status —
  // incl. re-opening a decision and closing from any live status
  const close: [string, string] = ["close", t("tenders.detail.action.close")];
  const ACTIONS_BY_STATUS: Record<string, [string, string][]> = {
    assessed: [["bid", t("tenders.detail.action.bid")],
               ["pass", t("tenders.detail.action.pass")]],
    // the engine archived it (every deadline passed, no decision):
    // bidding is gone, closing the file is not
    expired: [close],
    decided_bid: [["pass", t("tenders.detail.action.passAfterAll")], close],
    decided_pass: [["bid", t("tenders.detail.action.bidAfterAll")], close],
    package_draft: [["ready", t("tenders.detail.action.ready")], close],
    package_ready: [["submitted", t("tenders.detail.action.submitted")], close],
    submitted: [close],
  };
  const actions = ACTIONS_BY_STATUS[detail.status] ?? [];

  return (
    <div className="max-w-4xl mx-auto p-6 space-y-6">
      <div>
        <h1 className="text-xl font-semibold">
          {detail.title ?? t("tenders.untitled")}
        </h1>
        <p className="text-slate-500">
          {detail.buyer_name ?? "?"} · {t("tenders.detail.status")}{" "}
          {STATUS_LABEL[detail.status] ?? detail.status}
        </p>
        <div className="flex flex-wrap items-center gap-2 mt-2 text-sm">
          <DeadlineBadge facts={detail} />
          {detail.deadline && (
            <span className="text-slate-500">
              {fristLabel(detail.deadline_kind)}
              {detail.deadline_kind === "teilnahme" &&
                ` ${t("tenders.detail.twoStage")}`}
            </span>
          )}
          {detail.deadline_latest &&
            detail.deadline &&
            detail.deadline_latest !== detail.deadline && (
              <span className="text-slate-500">
                {t("tenders.detail.lastLotDeadline", {
                  date: formatVienna(detail.deadline_latest),
                })}
              </span>
            )}
        </div>
        {detail.deadline_anomaly && (
          <p className="mt-2 text-sm text-amber-800 bg-amber-50 border
                        border-amber-200 rounded px-3 py-2">
            {t("tenders.detail.implausible", { text: tp(detail.deadline_anomaly) })}
          </p>
        )}
        {detail.status === "expired" && (
          <p className="mt-2 text-sm text-slate-600 bg-slate-50 border
                        rounded px-3 py-2">
            {t("tenders.detail.expiredNote")}
          </p>
        )}
      </div>

      <ReminderList reminders={detail.reminders} />

      {detail.verdict && (
        <div className="border rounded p-4 bg-white" data-testid="verdict">
          <div className="font-medium mb-1 flex items-baseline gap-3">
            <span>
              {t("tenders.detail.verdict", {
                verdict: VERDICT_LABEL[detail.verdict] ?? detail.verdict,
              })}
            </span>
            <span className="text-xs text-slate-400 font-normal">
              {t("tenders.detail.assessedAt", {
                date: detail.assessed_at ? formatVienna(detail.assessed_at) : "—",
              })}
            </span>
          </div>
          {detail.verdict_stale && (
            <p className="text-sm text-red-700 mb-2">
              {t("tenders.detail.staleVerdict")}
            </p>
          )}
          <p className="text-sm text-slate-600 whitespace-pre-wrap">
            {tp(detail.verdict_reasons)}
          </p>
        </div>
      )}

      {actions.length > 0 && (
        <div className="flex gap-3 items-center">
          {actions.map(([decision, label]) => {
            const isSecondary = decision === "pass" || decision === "close";
            return (
              <button
                key={decision}
                disabled={busy}
                onClick={() => decide(decision)}
                className={`px-4 py-2 rounded-lg text-sm font-medium transition-colors disabled:opacity-50 ${
                  isSecondary
                    ? "bg-white hover:bg-slate-50 text-slate-700 border border-slate-300"
                    : "bg-slate-900 hover:bg-slate-800 text-white"
                }`}
              >
                {label}
              </button>
            );
          })}
          {error && <span className="text-red-600 text-sm">{error}</span>}
        </div>
      )}

      {detail.nachweis_check ? (
        <div className="space-y-3" data-testid="nachweis-check">
          <h2 className="font-semibold">
            {t("tenders.detail.check.title")}
            <span className="text-slate-400 font-normal text-sm">
              {" "}{t("tenders.detail.check.matchedOn", {
                date: detail.nachweis_check.abgleich?.slice(0, 10) ?? "",
              })}
            </span>
          </h2>
          {detail.nachweis_check.rechtslage && (
            <p className="text-sm text-slate-600">
              {t("tenders.detail.check.rechtslage", {
                text: tp(detail.nachweis_check.rechtslage.text),
              })}
            </p>
          )}
          {(detail.nachweis_check.demo_evidence ?? 0) > 0 && (
            <p className="text-sm font-medium text-red-800 bg-red-50 border
                          border-red-300 rounded px-3 py-2"
               data-testid="demo-evidence-warning">
              {t("tenders.detail.check.demoWarning", {
                n: detail.nachweis_check.demo_evidence ?? 0,
              })}
            </p>
          )}
          {SECTION_META.map(([key, border]) => {
            const entries = detail.nachweis_check!.sections[key] ?? [];
            if (entries.length === 0) return null;
            return (
              <div key={key} className={`border-l-4 ${border} bg-white
                                         border rounded p-3`}>
                <div className="font-medium text-sm mb-2">
                  {t(`tenders.detail.section.${key}`)} ({entries.length})
                </div>
                {entries.map((entry, i) => (
                  <div key={i} className="text-sm mb-2"
                       data-testid="nachweis-entry"
                       data-status={key}>
                    <div className="text-slate-800">
                      {entry.demo && (
                        <span className="text-xs font-semibold px-1.5
                                         py-0.5 rounded bg-red-100
                                         text-red-800 mr-2">
                          {t("tenders.demo")}
                        </span>
                      )}
                      [{FAMILY_LABEL[entry.family] ?? entry.family}] {entry.quote}
                    </div>
                    <div className="text-slate-500">{tp(entry.reasons)}</div>
                  </div>
                ))}
              </div>
            );
          })}
        </div>
      ) : (
        <p className="text-slate-500 text-sm">
          {t("tenders.detail.check.none")}
        </p>
      )}

      {id && (
        <AnswerDrafts procedureId={id} status={detail.status}
                      onChanged={() => load()} />
      )}

      <CriteriaList criteria={detail.criteria} />
    </div>
  );
}
