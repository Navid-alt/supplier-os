// Ein Nachfass-Kontakt. Kunden-Kontakte (Tag 5/12) gehen nur nach
// Freigabe raus: bearbeiten, verwerfen oder senden. Interne Kontakte
// (Tag 3 Erinnerung an den Vertrieb, Tag 20 Eskalation an die
// Vertriebsleitung) erreichen nie den Kunden — sie sind eine Aufgabe
// hier in der App (plus optional eine interne Mail) und werden quittiert.
import { useState } from "react";
import { api } from "../api";
import { t, tp } from "../i18n";
import "../i18n/review";
import { formatDay } from "../labels";
import { FollowupView, reviewApi } from "../reviewApi";

const KINDS: FollowupView["kind"][] = ["customer", "reminder", "escalation"];
const STATUSES = [
  "scheduled", "drafted", "approved", "sending", "sent", "due", "done",
  "cancelled",
];

export default function FollowupCard({
  f,
  busy,
  act,
}: {
  f: FollowupView;
  busy: boolean;
  act: (fn: () => Promise<unknown>) => void;
}) {
  const [editing, setEditing] = useState(false);
  const [text, setText] = useState(f.draft ?? "");
  const internal = f.kind !== "customer";
  const overdue =
    f.status === "scheduled" && new Date(f.due_at).getTime() < Date.now();
  const canAcknowledge =
    internal && (f.status === "due" || f.status === "sending" || overdue);
  const kind = KINDS.includes(f.kind) ? t(`review.followupKind.${f.kind}`) : f.kind;
  const status = STATUSES.includes(f.status)
    ? t(`review.followup.${f.status}`) : f.status;

  return (
    <div className={`border rounded-lg p-3 mb-2
      ${internal ? "border-dashed bg-slate-50" : ""}`}>
      <div className="flex items-center justify-between gap-3">
        <span className="text-sm">
          <b>{kind}</b> ·{" "}
          {formatDay(f.due_at)} ·{" "}
          {status}
          {overdue && ` ${t("review.overdue")}`}
          {f.outcome && ["cancelled", "done"].includes(f.status) &&
            ` (${tp(f.outcome)})`}
          {internal && f.status === "due" && (
            <span className="text-slate-500">
              {" "}· {f.recipient && f.sent_at
                ? t("review.mailTo", { recipient: f.recipient })
                : f.outcome ? tp(f.outcome) : t("review.inAppOnly")}
            </span>
          )}
        </span>
        <div className="space-x-2 shrink-0">
          {canAcknowledge && (
            <button
              disabled={busy}
              className="text-emerald-700 underline text-sm"
              onClick={() => act(() => reviewApi.followupDone(f.id))}
            >
              {t("review.done")}
            </button>
          )}
          {!internal && f.status === "drafted" && (
            <>
              {editing ? (
                <button
                  disabled={busy}
                  className="text-emerald-700 underline text-sm"
                  onClick={() => {
                    act(() => api.editFollowup(f.id, text));
                    setEditing(false);
                  }}
                >
                  {t("review.save")}
                </button>
              ) : (
                <button
                  className="text-slate-500 underline text-sm"
                  onClick={() => setEditing(true)}
                >
                  {t("review.edit")}
                </button>
              )}
              <button
                disabled={busy}
                className="text-slate-500 underline text-sm"
                onClick={() => act(() => reviewApi.followupDismiss(f.id))}
              >
                {t("review.doNotSend")}
              </button>
              <button
                disabled={busy}
                className="text-emerald-700 underline text-sm"
                onClick={() => act(() => api.approveFollowup(f.id))}
              >
                {t("review.approveSend")}
              </button>
            </>
          )}
        </div>
      </div>
      {editing ? (
        <textarea
          value={text}
          onChange={(e) => setText(e.target.value)}
          className="w-full border rounded-lg p-2 text-sm h-32 mt-1"
        />
      ) : (
        f.draft && (
          <pre className="whitespace-pre-wrap text-sm text-slate-600 mt-1">
            {f.draft}
          </pre>
        )
      )}
    </div>
  );
}
