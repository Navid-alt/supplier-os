// Anfrage erfassen (M1): Telefonnotiz, WhatsApp-Screenshot, Foto oder
// Datei — landet über denselben Eingang wie eine E-Mail (Archiv,
// Dublettenprüfung, Verarbeitung). Eine capture_id pro Formular macht
// Doppelklick und erneutes Absenden unschädlich.
import { FormEvent, useState } from "react";
import { Link } from "react-router-dom";
import { ApiError } from "../api";
import FileDropzone from "../components/FileDropzone";
import {
  CaptureResult,
  intakeApi,
  newCaptureId,
} from "../components/intakeApi";
import { t, tp } from "../i18n";
import { formatBytes } from "../utils/format";

const MAX_FILES = 20;
const MAX_FILE_BYTES = 25 * 1024 * 1024;

export default function Capture() {
  const [captureId, setCaptureId] = useState(newCaptureId);
  const [note, setNote] = useState("");
  const [sender, setSender] = useState("");
  const [subject, setSubject] = useState("");
  const [files, setFiles] = useState<File[]>([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [done, setDone] = useState<CaptureResult | null>(null);

  const addFiles = (list: FileList | null) => {
    if (!list) return;
    const next = [...files, ...Array.from(list)];
    const tooBig = next.filter((f) => f.size > MAX_FILE_BYTES);
    if (tooBig.length) {
      setError(t("capture.tooBig", {
        names: tooBig.map((f) => f.name).join(", ") }));
    } else if (next.length > MAX_FILES) {
      setError(t("capture.tooMany", { n: MAX_FILES }));
    } else {
      setError(null);
    }
    setFiles(next.filter((f) => f.size <= MAX_FILE_BYTES)
      .slice(0, MAX_FILES));
  };

  const reset = () => {
    setCaptureId(newCaptureId());
    setNote("");
    setSender("");
    setSubject("");
    setFiles([]);
    setError(null);
    setDone(null);
  };

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    if (!note.trim() && files.length === 0) {
      setError(t("capture.needNoteOrFile"));
      return;
    }
    setBusy(true);
    setError(null);
    try {
      setDone(await intakeApi.capture({
        note, files, captureId,
        senderEmail: sender.trim() || undefined,
        subject: subject.trim() || undefined,
      }));
    } catch (err) {
      // same captureId stays: a resend after 503 re-arms, never doubles
      setError(err instanceof ApiError ? tp(err.message) : String(err));
    } finally {
      setBusy(false);
    }
  };

  if (done) {
    return (
      <div className="max-w-3xl mx-auto p-6 space-y-4">
        <div className="bg-emerald-50 border border-emerald-200
                        text-emerald-900 rounded-xl p-4">
          <p className="font-medium">
            {done.status === "duplicate"
              ? t("capture.doneDuplicate")
              : t("capture.doneCreated")}
          </p>
          {done.duplicate_suspects.length > 0 && (
            <p className="text-sm mt-1 text-orange-800">
              {t("capture.duplicateHint")}
            </p>
          )}
        </div>
        <div className="space-x-4">
          <Link to={`/inquiries/${done.inquiry_id}`}
                className="text-indigo-700 underline">
            {t("capture.open")}
          </Link>
          <button onClick={reset} className="text-slate-600 underline">
            {t("capture.another")}
          </button>
          <Link to="/" className="text-slate-500 underline">
            {t("capture.toList")}
          </Link>
        </div>
      </div>
    );
  }

  return (
    <div className="max-w-3xl mx-auto p-6">
      <h2 className="text-lg font-semibold mb-1">{t("capture.title")}</h2>
      <p className="text-sm text-slate-500 mb-4">
        {t("capture.intro")}
      </p>
      <form onSubmit={submit}
            className="bg-white rounded-xl shadow p-4 space-y-4">
        <FileDropzone onFiles={addFiles} />
        {files.length > 0 && (
          <ul className="text-sm divide-y border rounded-lg">
            {files.map((f, i) => (
              <li key={`${f.name}-${i}`}
                  className="flex justify-between px-3 py-1.5">
                <span>
                  {f.name}{" "}
                  <span className="text-slate-400">({formatBytes(f.size)})</span>
                </span>
                <button type="button"
                        className="text-slate-400 hover:text-rose-600"
                        onClick={() =>
                          setFiles(files.filter((_, j) => j !== i))}>
                  {t("capture.remove")}
                </button>
              </li>
            ))}
          </ul>
        )}
        <label className="block text-sm">
          <span className="text-slate-600">{t("capture.note")}</span>
          <textarea
            value={note}
            onChange={(e) => setNote(e.target.value)}
            placeholder={t("capture.notePlaceholder")}
            className="mt-1 w-full border rounded-lg p-2 h-40"
          />
        </label>
        <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
          <label className="block text-sm">
            <span className="text-slate-600">{t("capture.senderLabel")}</span>
            <input
              type="email"
              value={sender}
              onChange={(e) => setSender(e.target.value)}
              placeholder={t("capture.senderPlaceholder")}
              className="mt-1 w-full border rounded-lg px-2 py-1.5"
            />
            <span className="text-xs text-slate-400">
              {t("capture.senderHint")}
            </span>
          </label>
          <label className="block text-sm">
            <span className="text-slate-600">{t("capture.subjectLabel")}</span>
            <input
              value={subject}
              onChange={(e) => setSubject(e.target.value)}
              placeholder={t("capture.subjectPlaceholder")}
              className="mt-1 w-full border rounded-lg px-2 py-1.5"
            />
          </label>
        </div>
        {error && (
          <div className="bg-rose-50 border border-rose-200 text-rose-700
                          px-3 py-2 rounded-lg text-sm">{error}</div>
        )}
        <div className="flex items-center justify-between">
          <Link to="/" className="text-slate-500 underline text-sm">
            {t("capture.cancel")}
          </Link>
          <button
            disabled={busy}
            className="bg-indigo-600 text-white px-4 py-2 rounded-lg
                       font-medium disabled:opacity-50"
          >
            {busy ? t("capture.submitting") : t("capture.submit")}
          </button>
        </div>
      </form>
    </div>
  );
}
