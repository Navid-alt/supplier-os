// Gewonnen / Verloren mit Pflicht-Verlustgrund (Brief M7). Ein Verlust
// ohne Grund lehrt nichts — der Server weist ihn ab (422), hier ist der
// Knopf erst mit gewähltem Grund aktiv. `suggested` (z. B. keine_antwort
// bei ausgelaufener Nachfass-Kette) ist nur vorausgewählt; bestätigen
// muss ein Mensch.
import { useState } from "react";
import { ApiError } from "../api";
import { t } from "../i18n";
import "../i18n/review";
import { LOSS_REASONS, reviewApi } from "../reviewApi";
import ConfirmDialog from "./ConfirmDialog";

export default function OutcomePicker({
  inquiryId,
  suggested = null,
  compact = false,
  onDone,
}: {
  inquiryId: string;
  suggested?: string | null;
  compact?: boolean;
  onDone: () => void;
}) {
  const [open, setOpen] = useState(false);
  const [confirmWonOpen, setConfirmWonOpen] = useState(false);
  const [reason, setReason] = useState<string | null>(suggested);
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const submit = async (outcome: "won" | "lost") => {
    setBusy(true);
    setError(null);
    try {
      await reviewApi.outcome(
        inquiryId,
        outcome,
        outcome === "lost" ? reason ?? undefined : undefined,
        note.trim() || undefined,
      );
      setOpen(false);
      onDone();
    } catch (e) {
      setError(e instanceof ApiError ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };

  const size = compact ? "px-2 py-1 text-xs" : "px-3 py-2";

  return (
    <div className="inline-flex flex-col items-end gap-2">
      <div className="space-x-2">
        <button
          disabled={busy}
          onClick={() => setConfirmWonOpen(true)}
          className={`bg-emerald-600 text-white rounded-lg disabled:opacity-50
                      ${size}`}
        >
          {t("review.won")}
        </button>
        <button
          disabled={busy}
          onClick={() => setOpen((v) => !v)}
          className={`bg-slate-500 text-white rounded-lg disabled:opacity-50
                      ${size}`}
        >
          {t("review.lostMenu")}
        </button>
      </div>
      {open && (
        <div className="bg-white border rounded-lg shadow p-3 w-80 text-left
                        text-sm space-y-2">
          <p className="font-medium">{t("review.whyLost")}</p>
          <div className="flex flex-wrap gap-1">
            {LOSS_REASONS.map(([value, label]) => (
              <button
                key={value}
                type="button"
                onClick={() => setReason(value)}
                className={`px-2 py-1 rounded-full border text-xs
                  ${reason === value
                    ? "bg-slate-800 text-white border-slate-800"
                    : "bg-slate-50 text-slate-700 border-slate-200"}`}
              >
                {label}
                {suggested === value && reason !== value && ` ${t("review.suggested")}`}
              </button>
            ))}
          </div>
          <input
            value={note}
            onChange={(e) => setNote(e.target.value)}
            placeholder={t("review.notePlaceholder")}
            className="w-full border rounded px-2 py-1"
          />
          <div className="flex justify-end gap-2">
            <button
              type="button"
              onClick={() => setOpen(false)}
              className="text-slate-500 underline"
            >
              {t("review.cancel")}
            </button>
            <button
              disabled={busy || !reason}
              onClick={() => submit("lost")}
              className="bg-rose-600 text-white px-3 py-1 rounded-lg
                         disabled:opacity-50"
            >
              {t("review.recordLoss")}
            </button>
          </div>
        </div>
      )}
      {error && <p className="text-rose-600 text-xs">{error}</p>}
      <ConfirmDialog
        open={confirmWonOpen}
        title={t("review.won")}
        message={t("review.confirmWon")}
        confirmLabel={t("review.confirmAction")}
        onCancel={() => setConfirmWonOpen(false)}
        onConfirm={() => {
          setConfirmWonOpen(false);
          submit("won");
        }}
      />
    </div>
  );
}
