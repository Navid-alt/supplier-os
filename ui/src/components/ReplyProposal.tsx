import { useEffect, useState } from "react";
import { api, type ReviewBundle } from "../api";
import { t } from "../i18n";
import "../i18n/review";
import { formatDateTime } from "../labels";
import type { ReplyProposalEntry } from "../replyTypes";

// The classification of a customer's reply to a SENT quote (LLM point
// #3) as a PROPOSAL. The system never closes a deal by itself: 'won' is
// one confirming click on the existing outcome path, 'lost' goes through
// the "Verloren" button with its loss reason, everything else is
// information. Low confidence reads 'unklar' — read the reply yourself.

const LABELS = ["won", "lost", "question", "negotiating", "other"];

function hasClassification(bundle: ReviewBundle) {
  return bundle.events.some((e) => e.detail?.reply_classification);
}

export default function ReplyProposal({
  bundle,
  busy,
  onConfirmWon,
}: {
  bundle: ReviewBundle;
  busy: boolean;
  onConfirmWon: () => void;
}) {
  const [entry, setEntry] = useState<ReplyProposalEntry | null>(null);
  const relevant = bundle.inquiry.status === "sent"
    && hasClassification(bundle);

  useEffect(() => {
    if (!relevant) {
      setEntry(null);
      return;
    }
    api.replyProposal(bundle.inquiry.id)
      .then((d) => setEntry(d.latest))
      .catch(() => setEntry(null));
  }, [relevant, bundle.inquiry.id, bundle.events.length]);

  if (!relevant || !entry) return null;

  const unclear = entry.proposal === "unklar";
  const tone = unclear
    ? "bg-slate-50 border-slate-300 text-slate-800"
    : entry.proposal === "won"
      ? "bg-emerald-50 border-emerald-300 text-emerald-900"
      : entry.proposal === "lost"
        ? "bg-rose-50 border-rose-300 text-rose-900"
        : "bg-sky-50 border-sky-300 text-sky-900";
  const label = LABELS.includes(entry.label)
    ? t(`review.replyLabel.${entry.label}`) : entry.label;

  return (
    <div className={`border px-4 py-3 rounded-lg text-sm ${tone}`}
         data-testid="reply-proposal" data-proposal={entry.proposal}>
      <div className="flex items-center justify-between gap-4">
        <div>
          <b>
            {unclear
              ? t("review.replyUnclear")
              : entry.proposal === "won"
                ? t("review.replyWon")
                : entry.proposal === "lost"
                  ? t("review.replyLost")
                  : t("review.replyOther", { label })}
          </b>
          <div className="text-xs opacity-80 mt-0.5">
            {unclear && t("review.replyGuess", { label })}
            {t("review.replyMeta", {
              pct: Math.round(entry.confidence * 100),
              at: formatDateTime(entry.at),
            })}
          </div>
        </div>
        {entry.proposal === "won" && (
          <button
            disabled={busy}
            onClick={onConfirmWon}
            className="bg-emerald-600 text-white px-3 py-1.5 rounded-lg
                       shrink-0 disabled:opacity-50"
          >
            {t("review.confirmWonButton")}
          </button>
        )}
      </div>
      {entry.evidence_quote ? (
        <p className="mt-2 italic">„{entry.evidence_quote}"</p>
      ) : (
        entry.redacted && (
          <p className="mt-2 text-xs opacity-70">
            {t("review.quoteRedacted")}
          </p>
        )
      )}
    </div>
  );
}
