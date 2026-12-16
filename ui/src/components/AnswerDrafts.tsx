// Bieterfragen (E3): Antwort-ENTWÜRFE über das qualifizierte
// tender_draft-Paket. Das Modell darf nur die eingegebenen Fakten
// verwenden; das Ergebnis landet als Datei im Paketordner und wird nie
// versendet. Prüfhinweise stammen aus derselben Rubrik, mit der das
// Paket qualifiziert wurde (answers.py) — angezeigt über tp().
import { useCallback, useEffect, useState } from "react";
import "../i18n/tenders";
import { t, tp } from "../i18n";
import { ApiError } from "../api";
import { AnswerDraft, evidenceApi } from "../evidenceApi";

const ANSWERABLE = ["decided_bid", "package_draft", "package_ready"];

export default function AnswerDrafts({
  procedureId, status, onChanged,
}: {
  procedureId: string;
  status: string;
  onChanged: () => void;
}) {
  const [drafts, setDrafts] = useState<AnswerDraft[] | null>(null);
  const [frage, setFrage] = useState("");
  const [fakten, setFakten] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(() => {
    evidenceApi.answers(procedureId).then(setDrafts).catch((e) =>
      setError(e instanceof ApiError ? tp(e.message) : t("tenders.error")));
  }, [procedureId]);

  useEffect(load, [load]);

  const submit = async () => {
    setBusy(true);
    setError(null);
    try {
      await evidenceApi.draftAnswer(
        procedureId, frage,
        fakten.split("\n").map((f) => f.trim()).filter(Boolean));
      setFrage("");
      load();
      onChanged();      // a signed-off package falls back to draft
    } catch (e) {
      setError(e instanceof ApiError
        ? tp(e.message) : t("tenders.answers.draftFailed"));
    } finally {
      setBusy(false);
    }
  };

  const canDraft = ANSWERABLE.includes(status);
  if (!canDraft && !drafts?.length) return null;

  return (
    <div className="space-y-3">
      <h2 className="font-semibold">
        {t("tenders.answers.title")}
        <span className="text-slate-400 font-normal text-sm">
          {" "}{t("tenders.answers.subtitle")}
        </span>
      </h2>
      {canDraft && (
        <div className="border rounded p-3 bg-white space-y-2">
          <textarea
            aria-label={t("tenders.answers.question")}
            value={frage}
            onChange={(e) => setFrage(e.target.value)}
            placeholder={t("tenders.answers.question")}
            rows={2}
            className="w-full border rounded p-2 text-sm"
          />
          <textarea
            aria-label={t("tenders.answers.facts")}
            value={fakten}
            onChange={(e) => setFakten(e.target.value)}
            placeholder={t("tenders.answers.facts")}
            rows={3}
            className="w-full border rounded p-2 text-sm"
          />
          <div className="flex items-center gap-3">
            <button
              disabled={busy || !frage.trim()}
              onClick={submit}
              className="px-4 py-2 rounded bg-slate-900 text-white
                         disabled:opacity-50"
            >
              {busy ? t("tenders.answers.drafting") : t("tenders.answers.draft")}
            </button>
            {status === "package_ready" && (
              <span className="text-xs text-amber-700">
                {t("tenders.answers.withdrawsRelease")}
              </span>
            )}
            {error && <span className="text-red-600 text-sm">{error}</span>}
          </div>
        </div>
      )}
      {drafts?.map((draft) => (
        <div key={draft.datei} className="border rounded p-3 bg-white">
          <div className="flex items-center gap-2 mb-1">
            <span className="text-xs px-2 py-0.5 rounded bg-amber-100
                             text-amber-800">
              {t("tenders.answers.badge")}
            </span>
            <span className="text-sm font-medium">{draft.frage}</span>
          </div>
          <div className="text-xs text-slate-400 mb-2">
            50_Antworten/{draft.datei} · {draft.erstellt.slice(0, 10)} ·{" "}
            {draft.akteur}
          </div>
          {draft.hinweise.length > 0 && (
            <ul className="text-sm text-red-700 mb-2 list-disc ml-5">
              {draft.hinweise.map((hint, i) => <li key={i}>{tp(hint)}</li>)}
            </ul>
          )}
          <pre className="text-sm whitespace-pre-wrap font-sans
                          text-slate-800">
            {draft.text === null
              ? t("tenders.answers.fileMissing")
              // the file's comment header repeats what is shown above
              : draft.text.replace(/^<!--.*-->\n?/gm, "").trim()}
          </pre>
        </div>
      ))}
    </div>
  );
}
