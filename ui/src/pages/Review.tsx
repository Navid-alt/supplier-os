import { useCallback, useEffect, useState } from "react";
import { useNavigate, useParams } from "react-router-dom";
import { api, ApiError } from "../api";
import { isAbortError } from "../hooks/useVisibilityPoll";
import { t, tp } from "../i18n";
import "../i18n/review";
import { lossReasonLabel, reviewApi, ReviewBundleX } from "../reviewApi";
import ClarificationCard from "../components/ClarificationCard";
import ClarificationRequest from "../components/ClarificationRequest";
import ConfirmDialog from "../components/ConfirmDialog";
import DeliveryAddressCard from "../components/DeliveryAddress";
import FollowupCard from "../components/FollowupCard";
import GapPanel from "../components/GapPanel";
import IntakePanel from "../components/IntakePanel";
import OriginalInquiry from "../components/OriginalInquiry";
import OutcomePicker from "../components/OutcomePicker";
import PositionCard from "../components/PositionCard";
import QuoteExport from "../components/QuoteExport";
import ReplyProposal from "../components/ReplyProposal";
import ReviewAuditTrail from "../components/ReviewAuditTrail";
import {
  formatMoney, INQUIRY_STATUS_DE,
  label, PRE_MATCHING, QUOTE_STATUS_DE,
} from "../labels";

const euro = formatMoney;

export default function Review() {
  const { id } = useParams<{ id: string }>();
  const [bundle, setBundle] = useState<ReviewBundleX | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [rejectDialogOpen, setRejectDialogOpen] = useState(false);
  const [confirmWonOpen, setConfirmWonOpen] = useState(false);
  const navigate = useNavigate();

  const reload = useCallback((signal?: AbortSignal) => {
    if (!id) return;
    reviewApi.review(id, signal)
      .then(setBundle)
      .catch((e) => {
        if (isAbortError(e)) return;
        setError(tp(e.message));
      });
  }, [id]);

  useEffect(() => {
    const controller = new AbortController();
    reload(controller.signal);
    return () => controller.abort();
  }, [reload]);

  // a reviewer-requested round is drafted by the worker after the click:
  // follow it until the text is there
  const drafting = bundle?.clarifications.some((c) => c.drafting) ?? false;
  useEffect(() => {
    if (!drafting) return;
    const timer = setInterval(() => reload(), 4000);
    return () => clearInterval(timer);
  }, [drafting, reload]);

  // a failed ACTION keeps the page (banner below); only a failed load
  // replaces it
  if (error && !bundle) return <div className="p-8 text-rose-600">{error}</div>;
  if (!bundle) return <div className="p-8 text-slate-500">{t("review.loading")}</div>;

  const status = bundle.inquiry.status;
  const editable = status === "in_review";
  const parkedForHuman = status === "awaiting_clarification" &&
    bundle.parked != null && bundle.parked.reason !== "reviewer_request";

  const act = async (fn: () => Promise<unknown>) => {
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      await fn();
      reload();
    } catch (e) {
      setError(e instanceof ApiError ? tp(e.message) : String(e));
    } finally {
      setBusy(false);
    }
  };

  const rejectButton = (
    <button
      disabled={busy}
      onClick={() => setRejectDialogOpen(true)}
      className="bg-rose-600 text-white px-4 py-2 rounded-lg
                 font-medium disabled:opacity-50"
    >
      {t("review.reject")}
    </button>
  );

  return (
    <div className="max-w-7xl mx-auto p-6 space-y-6">
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div>
          <h2 className="text-lg font-semibold" data-testid="review-subject">
            {bundle.messages[0]?.subject ?? t("review.subjectFallback")}
          </h2>
          <p className="text-sm text-slate-500">
            {bundle.inquiry.sender_email} · {t("review.status")}:{" "}
            {label(INQUIRY_STATUS_DE, status)}
            {bundle.quote &&
              t("review.quoteTag", {
                version: bundle.quote.version,
                status: label(QUOTE_STATUS_DE, bundle.quote.status),
              })}
            {bundle.quote?.loss_reason &&
              t("review.lossReasonTag",
                { reason: lossReasonLabel(bundle.quote.loss_reason) })}
          </p>
        </div>
        <div className="flex flex-wrap items-start gap-2">
          {/* Aktionen */}
          {editable && (
            <>
              <button
                data-testid="approve-quote"
                disabled={busy}
                onClick={() => act(() => api.approve(bundle.inquiry.id))}
                className="bg-emerald-600 text-white px-4 py-2 rounded-lg
                           font-medium disabled:opacity-50"
              >
                {t("review.approveSend")}
              </button>
              <ClarificationRequest
                inquiryId={bundle.inquiry.id}
                options={bundle.clarification_options}
                disabled={busy}
                onDone={(warning) => {
                  if (warning) setNotice(warning);
                  reload();
                }}
              />
              {rejectButton}
            </>
          )}
          {parkedForHuman && rejectButton}
          {status === "sent" && (
            <OutcomePicker inquiryId={bundle.inquiry.id} onDone={reload} />
          )}
          <button onClick={() => navigate("/")} className="text-slate-500
                     underline text-sm px-2 py-2">
            {t("review.back")}
          </button>
        </div>
      </div>

      {error && (
        <div className="bg-rose-50 border border-rose-200 text-rose-700
                        px-4 py-2 rounded-lg">{error}</div>
      )}
      {notice && (
        <div className="bg-amber-50 border border-amber-300 text-amber-900
                        px-4 py-2 rounded-lg text-sm">{notice}</div>
      )}

      <ReplyProposal
        bundle={bundle}
        busy={busy}
        onConfirmWon={() => setConfirmWonOpen(true)}
      />

      {/* counted by the backend only while the release is still ahead */}
      {bundle.stale_messages > 0 && (
        <div className="bg-violet-50 border border-violet-300
                        text-violet-900 px-4 py-2 rounded-lg text-sm">
          <b>{t("review.staleTitle")}</b> — {t("review.staleText",
            { n: bundle.stale_messages })}
        </div>
      )}

      {/* a reply to the sent quote that the reply proposal above does not
          cover (not yet classified, a bounce, a captured note) */}
      {bundle.unclassified_replies > 0 && (
        <div className="bg-sky-50 border border-sky-300 text-sky-900
                        px-4 py-2 rounded-lg text-sm">
          <b>{t("review.unclassifiedTitle")}</b> — {t("review.unclassifiedText",
            { n: bundle.unclassified_replies })}
        </div>
      )}

      {bundle.revision_notes.length > 0 && (
        <div className="bg-amber-50 border border-amber-300 text-amber-900
                        px-4 py-2 rounded-lg text-sm">
          <b>{t("review.revisionTitle")}</b> {t("review.revisionHint")}
          <ul className="list-disc pl-5 mt-1">
            {bundle.revision_notes.map((note, i) => (
              <li key={i}>{tp(note)}</li>
            ))}
          </ul>
        </div>
      )}

      {/* Lücken + Park-Grund */}
      <GapPanel status={status} gaps={bundle.gaps} parked={bundle.parked} />
      {/* Eingang: Kanal, Weiterleitung, telefonische Rückfrage, Bezug */}
      <IntakePanel inquiryId={bundle.inquiry.id}
                   status={status} onChange={reload} />

      {/* Arbeitsbereich: Original neben den Positionen (schmal: gestapelt) */}
      <div className="grid grid-cols-1 lg:grid-cols-[minmax(0,2fr)_minmax(0,3fr)]
                      gap-6 items-start">
        <OriginalInquiry
          inquiryId={bundle.inquiry.id}
          messages={bundle.messages}
          className="lg:sticky lg:top-4 lg:max-h-[calc(100vh-2rem)]
                     lg:overflow-auto"
        />

        <div className="space-y-6 min-w-0">
          <DeliveryAddressCard address={bundle.inquiry.delivery_address} />

          {/* Positionen */}
          {bundle.positions.map((p) => (
            <PositionCard
              key={p.id}
              position={p}
              editable={editable}
              preMatching={PRE_MATCHING.has(status)}
              busy={busy}
              act={act}
            />
          ))}
          {bundle.positions.length === 0 && (
            <p className="text-sm text-slate-400">{t("review.noPositions")}</p>
          )}

          {bundle.quote && (
            <div className="text-right text-lg font-semibold"
                 data-testid="quote-total">
              {t("review.totalNet")} {bundle.quote.total_net != null
                ? euro(bundle.quote.total_net) : "—"}
            </div>
          )}

          {bundle.quote && ["sent", "won", "lost"].includes(status) && (
            <a
              href={`/inquiries/${bundle.inquiry.id}/quote.pdf`}
              target="_blank"
              rel="noreferrer"
              className="inline-block text-indigo-700 underline text-sm mr-4"
            >
              {t("review.openPdf")}
            </a>
          )}

          {bundle.quote && (
            <QuoteExport inquiryId={bundle.inquiry.id}
                         version={bundle.quote.version} />
          )}
        </div>
      </div>

      {/* Klärungen */}
      {bundle.clarifications.length > 0 && (
        <section className="bg-white rounded-xl shadow p-4"
                 data-testid="clarifications">
          <h3 className="font-medium mb-2">{t("review.clarifications")}</h3>
          {bundle.clarifications.map((c) => (
            <ClarificationCard key={c.id} c={c} busy={busy} act={act} />
          ))}
        </section>
      )}

      {/* Nachfassen */}
      {bundle.followups.length > 0 && (
        <section className="bg-white rounded-xl shadow p-4"
                 data-testid="followups">
          <h3 className="font-medium mb-2">{t("review.followups")}</h3>
          {bundle.followups.map((f) => (
            <FollowupCard key={f.id} f={f} busy={busy} act={act} />
          ))}
        </section>
      )}

      {/* Verlauf + Korrekturen */}
      <ReviewAuditTrail
        events={bundle.events}
        corrections={bundle.corrections}
      />

      <ConfirmDialog
        open={rejectDialogOpen}
        title={t("review.rejectPrompt")}
        confirmLabel={t("review.reject")}
        tone="danger"
        input={{ defaultValue: "" }}
        onCancel={() => setRejectDialogOpen(false)}
        onConfirm={(reason) => {
          setRejectDialogOpen(false);
          act(() => api.reject(bundle.inquiry.id, reason));
        }}
      />

      <ConfirmDialog
        open={confirmWonOpen}
        title={t("review.won")}
        message={t("review.confirmWon")}
        confirmLabel={t("review.confirmAction")}
        onCancel={() => setConfirmWonOpen(false)}
        onConfirm={() => {
          setConfirmWonOpen(false);
          act(() => api.outcome(bundle.inquiry.id, "won"));
        }}
      />
    </div>
  );
}
