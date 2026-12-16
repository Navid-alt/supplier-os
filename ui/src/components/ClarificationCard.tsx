// Eine Rückfrage-Runde: welche Felder gefragt werden (strukturiert, nicht
// nur im Mailtext), wer sie angefordert hat, der Entwurf. Freigabe nur
// mit Text und solange der Vorgang noch auf diese Runde wartet.
import { useEffect, useState } from "react";
import { api } from "../api";
import { t, tp } from "../i18n";
import "../i18n/review";
import { ClarificationView } from "../reviewApi";

const STATUSES = [
  "draft", "approved", "sending", "sent", "answered", "expired", "superseded",
];

export default function ClarificationCard({
  c,
  busy,
  act,
}: {
  c: ClarificationView;
  busy: boolean;
  act: (fn: () => Promise<unknown>) => void;
}) {
  const [editing, setEditing] = useState(false);
  const [text, setText] = useState(c.draft ?? "");
  // the worker fills the text after the page loaded — follow it until
  // the reviewer starts editing
  useEffect(() => {
    if (!editing) setText(c.draft ?? "");
  }, [c.draft, editing]);

  const asked = c.missing_fields.filter((m) => m.kind !== "question");
  const questions = c.missing_fields.filter((m) => m.kind === "question");
  const status = STATUSES.includes(c.status)
    ? t(`review.clarification.${c.status}`) : c.status;

  return (
    <div className="border rounded-lg p-3 mb-2"
         data-testid="clarification" data-status={c.status}>
      <div className="flex items-center justify-between mb-1 gap-3">
        <span className="text-sm">
          <b>{t("review.round", { n: c.round })}</b> · {status}
          {c.requested_by && (
            <span className="text-slate-500">
              {" "}· {t("review.requestedBy", { who: c.requested_by })}
            </span>
          )}
        </span>
        {c.status === "draft" && !c.stale && (
          <div className="space-x-2 shrink-0">
            {editing ? (
              <button
                disabled={busy}
                className="text-emerald-700 underline text-sm"
                onClick={() => {
                  act(() => api.editClarification(c.id, text));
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
                {c.drafting ? t("review.writeYourself") : t("review.edit")}
              </button>
            )}
            <button
              data-testid="approve-clarification"
              disabled={busy || c.drafting || editing}
              className="text-emerald-700 underline text-sm
                         disabled:opacity-40"
              onClick={() => act(() => api.approveClarification(c.id))}
            >
              {t("review.approveSend")}
            </button>
          </div>
        )}
      </div>

      {(asked.length > 0 || questions.length > 0) && (
        <div className="flex flex-wrap gap-1 mb-2">
          {asked.map((m, i) => (
            <span key={i} className={`px-2 py-0.5 rounded-full text-xs
              ${m.kind === "missing"
                ? "bg-rose-100 text-rose-800"
                : "bg-orange-100 text-orange-800"}`}>
              {t("review.pos", { n: m.line_no ?? "" })} · {tp(m.label)}
              {m.kind === "verify" && m.value != null && ` ${tp(m.value)}?`}
            </span>
          ))}
          {questions.map((m, i) => (
            <span key={`q${i}`} className="px-2 py-0.5 rounded-full text-xs
                                          bg-sky-100 text-sky-800">
              {t("review.question", { text: m.text ?? t("review.deleted") })}
            </span>
          ))}
        </div>
      )}
      {c.note && (
        <p className="text-xs text-slate-500 mb-1">{t("review.note", { text: c.note })}</p>
      )}
      {c.stale && (
        <p className="text-xs text-rose-700 mb-1">
          {t("review.staleRound")}
        </p>
      )}

      {editing ? (
        <textarea
          value={text}
          onChange={(e) => setText(e.target.value)}
          className="w-full border rounded-lg p-2 text-sm h-40"
        />
      ) : c.drafting ? (
        <p className="text-sm text-slate-500 italic">
          {t("review.drafting")}
        </p>
      ) : (
        <pre className="whitespace-pre-wrap text-sm text-slate-600">
          {c.draft}
        </pre>
      )}
    </div>
  );
}
