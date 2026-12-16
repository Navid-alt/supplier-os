// "Rückfrage stellen" aus der Prüfung: Feld-Checkboxen je Position
// (fehlende, ungewöhnliche und unsichere Felder sind vorausgewählt),
// freie Zusatzfragen, interne Notiz. Es entsteht ein ENTWURF — gesendet
// wird erst nach Freigabe im Abschnitt "Rückfragen". Freie Fragen gehen
// wörtlich in die Mail, nicht durch das Sprachmodell.
import { useEffect, useId, useMemo, useRef, useState } from "react";
import { ApiError } from "../api";
import { t, tp } from "../i18n";
import "../i18n/review";
import { AskableField, FieldChoice, reviewApi } from "../reviewApi";

const REASON_STYLE: Record<string, string> = {
  fehlt: "bg-rose-100 text-rose-800",
  prüfen: "bg-orange-100 text-orange-800",
  unsicher: "bg-amber-100 text-amber-900",
};

// the backend's three reasons (app/review.py askable_fields)
const reasonLabel = (reason: string) =>
  reason in REASON_STYLE ? t(`review.reason.${reason}`) : reason;

const key = (f: { line_no: number; field: string }) =>
  `${f.line_no}:${f.field}`;

export default function ClarificationRequest({
  inquiryId,
  options,
  disabled,
  onDone,
}: {
  inquiryId: string;
  options: {
    rounds_used: number;
    rounds_max: number;
    fields: AskableField[];
  };
  disabled: boolean;
  onDone: (warning?: string) => void;
}) {
  const [open, setOpen] = useState(false);
  const [chosen, setChosen] = useState<Set<string>>(new Set());
  const [questions, setQuestions] = useState("");
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const headingId = useId();
  const dialogRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!open) return;
    dialogRef.current?.focus();
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") setOpen(false);
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [open]);

  const exhausted = options.rounds_used >= options.rounds_max;
  const byPosition = useMemo(() => {
    const groups = new Map<number, AskableField[]>();
    for (const f of options.fields) {
      groups.set(f.line_no, [...(groups.get(f.line_no) ?? []), f]);
    }
    return [...groups.entries()];
  }, [options.fields]);

  const start = () => {
    setChosen(new Set(options.fields.filter((f) => f.preselect).map(key)));
    setQuestions("");
    setNote("");
    setError(null);
    setOpen(true);
  };

  const toggle = (k: string) =>
    setChosen((prev) => {
      const next = new Set(prev);
      if (next.has(k)) next.delete(k);
      else next.add(k);
      return next;
    });

  const questionList = questions
    .split("\n")
    .map((q) => q.trim())
    .filter(Boolean);

  const submit = async () => {
    setBusy(true);
    setError(null);
    const fields: FieldChoice[] = options.fields
      .filter((f) => chosen.has(key(f)))
      .map((f) => ({ line_no: f.line_no, field: f.field }));
    try {
      const result = await reviewApi.requestClarification(
        inquiryId, fields, questionList, note.trim());
      setOpen(false);
      onDone(result.warning);
    } catch (e) {
      setError(e instanceof ApiError ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };

  return (
    <>
      <button
        disabled={disabled || exhausted}
        title={exhausted
          ? t("review.limitReached",
              { used: options.rounds_used, max: options.rounds_max })
          : t("review.askTitle")}
        onClick={start}
        className="bg-sky-600 text-white px-4 py-2 rounded-lg font-medium
                   disabled:opacity-50"
      >
        {t("review.ask")}
      </button>
      {open && (
        <div
          className="fixed inset-0 bg-black/30 z-20 flex items-center
                     justify-center p-4"
          onMouseDown={(e) => {
            if (e.target === e.currentTarget) setOpen(false);
          }}
        >
          <div
            ref={dialogRef}
            role="dialog"
            aria-modal="true"
            aria-labelledby={headingId}
            tabIndex={-1}
            className="bg-white rounded-xl shadow-xl w-full max-w-2xl
                       max-h-[90vh] overflow-auto p-6 space-y-4 text-left
                       focus:outline-none"
          >
            <div>
              <h3 id={headingId} className="text-lg font-semibold">
                {t("review.askHeading")}
              </h3>
              <p className="text-sm text-slate-500">
                {t("review.askIntro",
                   { n: options.rounds_used + 1, max: options.rounds_max })}
              </p>
            </div>

            {byPosition.map(([lineNo, fields]) => (
              <fieldset key={lineNo} className="border rounded-lg p-3">
                <legend className="text-sm font-medium px-1">
                  {t("review.position", { n: lineNo })}
                </legend>
                <div className="grid grid-cols-1 sm:grid-cols-2 gap-1">
                  {fields.map((f) => (
                    <label key={key(f)}
                           className="flex items-center gap-2 text-sm">
                      <input
                        type="checkbox"
                        checked={chosen.has(key(f))}
                        onChange={() => toggle(key(f))}
                      />
                      <span>
                        {tp(f.label)}:{" "}
                        <span className="text-slate-500">
                          {f.value == null ? "—" : tp(f.value)}
                        </span>
                      </span>
                      {f.reason && (
                        <span className={`px-1.5 rounded text-xs
                          ${REASON_STYLE[f.reason] ?? "bg-slate-100"}`}>
                          {reasonLabel(f.reason)}
                        </span>
                      )}
                    </label>
                  ))}
                </div>
              </fieldset>
            ))}

            <label className="block text-sm">
              <span className="font-medium">{t("review.additionalQuestions")}</span>{" "}
              <span className="text-slate-400">{t("review.additionalQuestionsHint")}</span>
              <textarea
                value={questions}
                onChange={(e) => setQuestions(e.target.value)}
                className="w-full border rounded-lg p-2 mt-1 h-20"
              />
            </label>
            <label className="block text-sm">
              <span className="font-medium">{t("review.noteLabel")}</span>{" "}
              <span className="text-slate-400">{t("review.noteHint")}</span>
              <input
                value={note}
                onChange={(e) => setNote(e.target.value)}
                className="w-full border rounded-lg px-2 py-1 mt-1"
              />
            </label>

            {error && (
              <div className="bg-rose-50 border border-rose-200 text-rose-700
                              px-3 py-2 rounded-lg text-sm">{error}</div>
            )}
            <div className="flex justify-end gap-3">
              <button onClick={() => setOpen(false)}
                      className="text-slate-500 underline text-sm">
                {t("review.cancel")}
              </button>
              <button
                disabled={busy || (chosen.size === 0 &&
                                   questionList.length === 0)}
                onClick={submit}
                className="bg-sky-600 text-white px-4 py-2 rounded-lg
                           font-medium disabled:opacity-50"
              >
                {t("review.createDraft")}
              </button>
            </div>
          </div>
        </div>
      )}
    </>
  );
}
