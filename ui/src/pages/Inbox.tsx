import { useCallback, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { api, InquiryRow } from "../api";
import IntakeBadges from "../components/IntakeBadges";
import Worklist from "../components/Worklist";
import { isAbortError, useVisibilityPoll } from "../hooks/useVisibilityPoll";
import { fmt, t, tp } from "../i18n";
import { INQUIRY_STATUS_DE } from "../labels";

// worklist flags on the rows (GET /inquiries badges, followups.worklist)
type FollowupBadges = Partial<
  Record<"followup_due" | "escalation" | "outcome_missing", boolean>>;

// labels.ts is the single source for status chips in both languages
// (the review page shows the same words); an unknown status shows
// its stored value
function statusLabel(status: string): string {
  return INQUIRY_STATUS_DE[status] ?? status;
}

const STATUS_COLOR: Record<string, string> = {
  in_review: "bg-amber-100 text-amber-800",
  awaiting_clarification: "bg-sky-100 text-sky-800",
  sent: "bg-indigo-100 text-indigo-800",
  won: "bg-emerald-100 text-emerald-800",
  lost: "bg-rose-100 text-rose-800",
  rejected: "bg-slate-200 text-slate-600",
};

function FollowupBadgeChips({ badges }: { badges: FollowupBadges }) {
  return (
    <>
      {badges.escalation && (
        <span className="inline-block whitespace-nowrap px-2 py-0.5 rounded-full text-xs
                         bg-rose-100 text-rose-800">{t("inbox.badge.escalation")}</span>
      )}
      {badges.followup_due && (
        <span className="inline-block whitespace-nowrap px-2 py-0.5 rounded-full text-xs
                         bg-sky-100 text-sky-800">{t("inbox.badge.followup")}</span>
      )}
      {badges.outcome_missing && (
        <span className="inline-block whitespace-nowrap px-2 py-0.5 rounded-full text-xs
                         bg-amber-100 text-amber-900">{t("inbox.badge.outcomeMissing")}</span>
      )}
    </>
  );
}

export default function Inbox() {
  const [rows, setRows] = useState<InquiryRow[]>([]);
  const [error, setError] = useState<string | null>(null);
  const navigate = useNavigate();

  const load = useCallback(async (signal: AbortSignal) => {
    try {
      const next = await api.inquiries(signal);
      setRows(next);
      setError(null);
    } catch (e) {
      if (isAbortError(e)) return;
      setError(e instanceof Error ? tp(e.message) : String(e));
    }
  }, []);

  useVisibilityPoll(load, 15000);

  return (
    <div className="max-w-5xl mx-auto p-6">
      <div className="flex items-center justify-between mb-4">
        <h2 className="text-lg font-semibold">{t("inbox.title")}</h2>
        <Link to="/capture" className="bg-slate-900 hover:bg-slate-800 text-white px-3.5 py-1.5
                                       rounded-lg text-sm font-medium transition-colors">
          {t("inbox.capture")}
        </Link>
      </div>
      {error && (
        <div
          role="alert"
          className="mb-4 rounded-xl border border-rose-200 bg-rose-50 px-4 py-3 text-sm text-rose-800"
        >
          {t("inbox.loadError", { error })}
        </div>
      )}
      <Worklist />
      <div className="bg-white rounded-xl shadow overflow-hidden">
        <table className="w-full text-sm">
          <thead className="bg-slate-50 text-left text-slate-500">
            <tr>
              <th className="px-4 py-2">{t("inbox.col.status")}</th>
              <th className="px-4 py-2">{t("inbox.col.sender")}</th>
              <th className="px-4 py-2">{t("inbox.col.received")}</th>
              <th className="px-4 py-2">{t("inbox.col.hints")}</th>
              <th className="px-4 py-2 text-right">{t("inbox.col.total")}</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((r) => (
              <tr
                key={r.id}
                data-testid="inbox-row"
                data-inquiry-id={r.id}
                onClick={(e) => {
                  if (!(e.target as HTMLElement).closest("a, button")) {
                    navigate(`/inquiries/${r.id}`);
                  }
                }}
                className="border-t hover:bg-slate-50 cursor-pointer"
              >
                <td className="px-4 py-2 whitespace-nowrap">
                  <span
                    className={`inline-block whitespace-nowrap px-2 py-0.5 rounded-full text-xs font-medium
                      ${STATUS_COLOR[r.status] ?? "bg-slate-100 text-slate-700"}`}
                  >
                    {statusLabel(r.status)}
                  </span>
                </td>
                <td className="px-4 py-2">
                  <Link
                    to={`/inquiries/${r.id}`}
                    className="block font-medium text-slate-900 hover:underline focus:outline-none focus:underline"
                  >
                    {r.sender_email ?? "—"}
                  </Link>
                  {r.subject && (
                    <div className="text-xs text-slate-500 truncate max-w-xs"
                         title={r.subject}>
                      {r.subject}
                    </div>
                  )}
                </td>
                <td className="px-4 py-2 text-slate-500 whitespace-nowrap">
                  {fmt.dateTime(r.created_at)}
                </td>
                <td className="px-4 py-2">
                  <div className="flex flex-wrap items-center gap-1">
                  <IntakeBadges row={r} />
                  {r.badges.stale_messages && (
                    <span className="inline-block whitespace-nowrap px-2 py-0.5 rounded-full text-xs
                                     bg-violet-100 text-violet-800">
                      {t("inbox.badge.newMessage")}
                    </span>
                  )}
                  {r.badges.reply_after_send && (
                    <span className="inline-block whitespace-nowrap px-2 py-0.5 rounded-full text-xs
                                     bg-sky-100 text-sky-800">
                      {t("inbox.badge.replyAfterSend")}
                    </span>
                  )}
                  {r.badges.duplicate_suspect && (
                    <span className="inline-block whitespace-nowrap px-2 py-0.5 rounded-full text-xs
                                     bg-orange-100 text-orange-800">
                      {t("inbox.badge.duplicate")}
                    </span>
                  )}
                  {r.badges.alerts > 0 && (
                    <span className="inline-block whitespace-nowrap px-2 py-0.5 rounded-full text-xs
                                     bg-rose-100 text-rose-800">
                      {t("inbox.badge.alerts", { n: r.badges.alerts })}
                    </span>
                  )}
                  {r.badges.unpriced > 0 && (
                    <span className="inline-block whitespace-nowrap px-2 py-0.5 rounded-full text-xs
                                     bg-slate-200 text-slate-700">
                      {t("inbox.badge.unpriced", { n: r.badges.unpriced })}
                    </span>
                  )}
                  <FollowupBadgeChips badges={r.badges as FollowupBadges} />
                  </div>
                </td>
                <td className="px-4 py-2 text-right tabular-nums">
                  {r.quote_total != null ? fmt.money(r.quote_total) : "—"}
                </td>
              </tr>
            ))}
            {rows.length === 0 && (
              <tr>
                <td colSpan={5} className="px-4 py-8 text-center
                                           text-slate-400">
                  {t("inbox.empty")}
                </td>
              </tr>
            )}
          </tbody>
        </table>
      </div>
    </div>
  );
}
