import { FormEvent, useState } from "react";
import { Link } from "react-router-dom";
import { ApiError } from "../api";
import { fmt, t, tp } from "../i18n";
import { money, shortDate } from "../i18n/core";
import {
  IntakeView,
  intakeApi,
  newCaptureId,
  ReferenceView,
} from "./intakeApi";

export function SenderForm({
  inquiryId,
  view,
  onDone,
}: {
  inquiryId: string;
  view: IntakeView;
  onDone: () => void;
}) {
  const [value, setValue] = useState("");
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<string | null>(null);
  if (view.mailable) return null;

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setMessage(null);
    try {
      const out = await intakeApi.setSender(inquiryId, value);
      setMessage(
        (out.resumed ? t("intake.senderSavedResumed") : t("intake.senderSaved"))
        + (out.customer ? ` ${t("intake.senderCustomer", { name: out.customer })}` : "")
        + (out.note ? ` ${tp(out.note)}` : ""),
      );
      setValue("");
      onDone();
    } catch (err) {
      setMessage(err instanceof ApiError ? tp(err.message) : String(err));
    } finally {
      setBusy(false);
    }
  };

  return (
    <form
      onSubmit={submit}
      className="flex flex-wrap items-center gap-2 text-sm"
    >
      <span className="text-slate-600">
        {t("intake.senderAdd")}
        {view.unmailable_reason &&
          view.unmailable_reason !== "kein E-Mail-Absender" &&
          ` (${tp(view.unmailable_reason)})`}
        :
      </span>
      <input
        type="email"
        required
        aria-label={t("intake.senderPlaceholder")}
        value={value}
        onChange={(e) => setValue(e.target.value)}
        placeholder={t("intake.senderPlaceholder")}
        className="border rounded-lg px-2 py-1 w-64"
      />
      <button
        disabled={busy}
        className="text-indigo-700 underline disabled:opacity-50"
      >
        {t("intake.save")}
      </button>
      {message && <span className="text-slate-500">{message}</span>}
    </form>
  );
}

export function NoteForm({
  inquiryId,
  open,
  onDone,
}: {
  inquiryId: string;
  open: boolean;
  onDone: () => void;
}) {
  const [captureId, setCaptureId] = useState(newCaptureId);
  const [note, setNote] = useState("");
  const [files, setFiles] = useState<File[]>([]);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<string | null>(null);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setMessage(null);
    try {
      const out = await intakeApi.capture({
        note,
        files,
        captureId,
        inquiryId,
      });
      setMessage(
        out.enqueued === "extraction"
          ? t("intake.noteSavedResumed")
          : t("intake.noteSaved"),
      );
      setNote("");
      setFiles([]);
      setCaptureId(newCaptureId());
      onDone();
    } catch (err) {
      setMessage(err instanceof ApiError ? tp(err.message) : String(err));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div>
      <details open={open} className="bg-white rounded-xl shadow p-4">
        <summary className="text-sm font-medium cursor-pointer">
          {open ? t("intake.noteSummaryAnswer") : t("intake.noteSummary")}
        </summary>
        <form onSubmit={submit} className="mt-2 space-y-2 text-sm">
          <textarea
            aria-label={t("intake.notePlaceholder")}
            value={note}
            onChange={(e) => setNote(e.target.value)}
            placeholder={t("intake.notePlaceholder")}
            className="w-full border rounded-lg p-2 h-24"
          />
          <div className="flex items-center justify-between gap-2">
            <input
              type="file"
              multiple
              onChange={(e) => setFiles(Array.from(e.target.files ?? []))}
              className="text-xs"
            />
            <button
              disabled={busy || (!note.trim() && files.length === 0)}
              className="bg-indigo-600 text-white px-3 py-1.5 rounded-lg
                         disabled:opacity-50"
            >
              {t("intake.noteSave")}
            </button>
          </div>
        </form>
      </details>
      {message && <p className="text-sm text-slate-500 mt-1">{message}</p>}
    </div>
  );
}

export function ReferenceBox({ reference }: { reference: ReferenceView }) {
  if (reference.status === "none_found") {
    return (
      <div className="bg-amber-50 border border-amber-200 text-amber-900
                      rounded-lg px-4 py-2 text-sm">
        <b>{t("intake.refQuestion")}</b> {tp(reference.note)}{" "}
        {t("intake.refSearchManually")}
      </div>
    );
  }
  const quote = reference.quote;
  return (
    <div className="bg-emerald-50 border border-emerald-200
                    text-emerald-900 rounded-lg px-4 py-2 text-sm">
      <div className="flex items-center justify-between">
        <span>
          <b>{t("intake.refLinked")}</b> {tp(reference.note)}
        </span>
        {reference.inquiry_id && (
          <Link
            to={`/inquiries/${reference.inquiry_id}`}
            className="text-indigo-700 underline shrink-0 ml-3"
          >
            {t("intake.openEarlier")}
          </Link>
        )}
      </div>
      {quote && quote.lines.length > 0 && (
        <details className="mt-2">
          <summary className="cursor-pointer text-emerald-800">
            {t("intake.previousQuote", {
              version: quote.version,
              total: money(quote.total_net),
              sent: shortDate(quote.sent_at),
            })}
          </summary>
          <table className="w-full mt-2 text-xs bg-white rounded">
            <thead className="text-left text-slate-500">
              <tr>
                <th className="px-2 py-1">{t("intake.col.pos")}</th>
                <th className="px-2 py-1">{t("intake.col.article")}</th>
                <th className="px-2 py-1 text-right">{t("intake.col.qty")}</th>
                <th className="px-2 py-1 text-right">
                  {t("intake.col.unitPrice")}
                </th>
                <th className="px-2 py-1 text-right">
                  {t("intake.col.discount")}
                </th>
                <th className="px-2 py-1 text-right">
                  {t("intake.col.total")}
                </th>
              </tr>
            </thead>
            <tbody>
              {quote.lines.map((l, i) => (
                <tr key={i} className="border-t text-slate-700">
                  <td className="px-2 py-1">{l.line_no}</td>
                  <td className="px-2 py-1">
                    {l.article_no ?? "—"}
                    {l.name && (
                      <span className="text-slate-400"> {l.name}</span>
                    )}
                  </td>
                  <td className="px-2 py-1 text-right tabular-nums">
                    {fmt.number(Number(l.quantity), 3)} {l.unit ?? ""}
                  </td>
                  <td className="px-2 py-1 text-right tabular-nums">
                    {money(l.unit_price)}
                  </td>
                  <td className="px-2 py-1 text-right tabular-nums">
                    {fmt.number(Number(l.discount_pct), 3)} %
                  </td>
                  <td className="px-2 py-1 text-right tabular-nums">
                    {money(l.line_total)}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </details>
      )}
    </div>
  );
}
