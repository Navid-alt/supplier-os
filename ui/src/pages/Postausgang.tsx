// Postausgang: jede Mail, die das System statt des Versands in den
// Mail-Sink geschrieben hat (Demo, Schattenbetrieb, Diagnose). Nur
// lesend — neueste zuerst, ein Klick zeigt den Text, Anhänge und die
// vollständige .eml stehen zum Download bereit.
import { useCallback, useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { isAbortError } from "../hooks/useVisibilityPoll";
import { t } from "../i18n";
import { locale, tOr } from "../i18n/core";
import { OutboxList, OutboxMail, outboxApi } from "../outboxApi";
import { formatBytes } from "../utils/format";

function formatTime(iso: string): string {
  const date = new Date(iso);
  return Number.isNaN(date.getTime())
    ? iso
    : date.toLocaleString(locale(), {
        day: "2-digit", month: "2-digit", year: "numeric",
        hour: "2-digit", minute: "2-digit",
      });
}

function MailView({ name }: { name: string }) {
  const [mail, setMail] = useState<OutboxMail | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    const controller = new AbortController();
    setError(null);
    outboxApi.view(name, controller.signal)
      .then(setMail)
      .catch((e) => {
        if (isAbortError(e)) return;
        setError(e instanceof Error ? e.message : t("outbox.error"));
      });
    return () => controller.abort();
  }, [name]);

  if (error) {
    return (
      <p className="px-4 py-3 text-red-600">
        {t("outbox.mailNotLoadable", { error })}
      </p>
    );
  }
  if (!mail) {
    return <p className="px-4 py-3 text-slate-500">{t("app.loading")}</p>;
  }
  return (
    <div className="px-4 py-3 bg-slate-50 border-t text-sm">
      <dl className="grid grid-cols-[8rem_1fr] gap-x-3 gap-y-1 mb-3">
        <dt className="text-slate-500">{t("outbox.from")}</dt>
        <dd>{mail.from}</dd>
        <dt className="text-slate-500">{t("outbox.to")}</dt>
        <dd>{mail.to}</dd>
        <dt className="text-slate-500">{t("outbox.subject")}</dt>
        <dd>{mail.subject}</dd>
        <dt className="text-slate-500">{t("outbox.date")}</dt>
        <dd>{formatTime(mail.time)}</dd>
        {mail.in_reply_to && (
          <>
            <dt className="text-slate-500">{t("outbox.inReplyTo")}</dt>
            <dd className="break-all">{mail.in_reply_to}</dd>
          </>
        )}
      </dl>
      <pre className="whitespace-pre-wrap font-sans bg-white border rounded
                      p-3 mb-3">
        {mail.text || t("outbox.noText")}
      </pre>
      <div className="flex flex-wrap gap-3 items-center">
        {mail.attachments.map((a) => (
          <a key={a.index} className="underline text-slate-700"
             href={outboxApi.attachmentUrl(mail.name, a.index)}>
            📎 {a.name} ({formatBytes(a.size)})
          </a>
        ))}
        <a className="underline text-slate-500 ml-auto"
           href={outboxApi.emlUrl(mail.name)}>
          {t("outbox.downloadEml")}
        </a>
      </div>
    </div>
  );
}

export default function Postausgang() {
  const [data, setData] = useState<OutboxList | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [open, setOpen] = useState<string | null>(null);

  const load = useCallback((signal?: AbortSignal) => {
    setError(null);
    // an outage must LOOK like an outage, never like an empty outbox
    outboxApi.list(signal)
      .then(setData)
      .catch((e) => {
        if (isAbortError(e)) return;
        setError(e instanceof Error ? e.message : t("outbox.error"));
      });
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    load(controller.signal);
    return () => controller.abort();
  }, [load]);

  if (!data && !error) {
    return <div className="p-8 text-slate-500">{t("app.loading")}</div>;
  }

  return (
    <div className="max-w-5xl mx-auto p-6">
      <div className="flex items-center mb-1">
        <h1 className="text-xl font-semibold">{t("outbox.title")}</h1>
        <button onClick={() => load()} className="ml-auto text-sm underline">
          {t("outbox.refresh")}
        </button>
      </div>
      <p className="text-sm text-slate-500 mb-4">
        {t("outbox.intro")}
      </p>
      {error && (
        <p className="text-red-600 mb-3">{t("outbox.notLoadable", { error })}</p>
      )}
      {data && !data.active && (
        <p className="text-amber-700 bg-amber-50 border border-amber-200
                      rounded px-3 py-2 mb-3 text-sm">
          {t("outbox.inactive")}
        </p>
      )}
      {data && data.items.length === 0 && data.active && (
        <p className="text-slate-500">{t("outbox.empty")}</p>
      )}
      {data && data.items.length > 0 && (
        <div className="bg-white border rounded divide-y">
          {data.items.map((row) => (
            <div key={row.name} data-testid="outbox-row"
                 data-kind={row.kind}>
              <div className="flex items-center hover:bg-slate-50">
                <button
                  onClick={() => setOpen(open === row.name ? null : row.name)}
                  className="flex-1 min-w-0 text-left px-4 py-3 flex
                             items-center gap-4"
                >
                  <span className="text-sm text-slate-500 w-36 shrink-0">
                    {formatTime(row.time)}
                  </span>
                  <span className="text-xs px-2 py-1 rounded bg-slate-100
                                   text-slate-700 w-36 shrink-0 text-center">
                    {tOr(`outbox.kind.${row.kind}`, row.kind)}
                  </span>
                  <span className="flex-1 min-w-0">
                    <span className="block truncate font-medium">
                      {row.subject || t("outbox.noSubject")}
                    </span>
                    <span className="block truncate text-sm text-slate-500">
                      {t("outbox.toLine", { to: row.to })}
                    </span>
                  </span>
                </button>
                {row.inquiry_id && (
                  <Link to={`/inquiries/${row.inquiry_id}`}
                        className="text-sm underline shrink-0 px-4">
                    {t("outbox.inquiry")}
                  </Link>
                )}
              </div>
              {open === row.name && <MailView name={row.name} />}
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
