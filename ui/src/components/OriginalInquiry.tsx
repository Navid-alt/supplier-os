// Original-Anfrage mit öffnenbaren Anhängen (R5). PDFs und Bilder öffnet
// der Browser direkt (der Server prüft die Bytes, nicht die Absender-
// Angabe), alles andere wird heruntergeladen.
import { t } from "../i18n";
import "../i18n/review";
import { formatDateTime } from "../labels";
import { MessageView, reviewApi } from "../reviewApi";

function size(bytes: number | null) {
  if (bytes == null) return "";
  return bytes < 1024 * 1024
    ? ` · ${Math.max(1, Math.round(bytes / 1024))} KB`
    : ` · ${(bytes / 1024 / 1024).toFixed(1)} MB`;
}

export default function OriginalInquiry({
  inquiryId,
  messages,
  className = "",
}: {
  inquiryId: string;
  messages: MessageView[];
  className?: string;
}) {
  return (
    <section className={`bg-white rounded-xl shadow p-4 ${className}`}
             data-testid="original-inquiry">
      <h3 className="font-medium mb-2">{t("review.originalInquiry")}</h3>
      {messages.length === 0 && (
        <p className="text-sm text-slate-400">{t("review.noMessage")}</p>
      )}
      {messages.map((m, i) => (
        <div key={i} className="mb-4 last:mb-0">
          {(messages.length > 1 || m.subject) && (
            <p className="text-xs text-slate-500 mb-1">
              {m.received_at && formatDateTime(m.received_at)}
              {m.subject && ` · ${m.subject}`}
            </p>
          )}
          <pre className="whitespace-pre-wrap text-sm text-slate-700
                          bg-slate-50 rounded-lg p-3">
            {m.body ?? t("review.bodyRemoved")}
          </pre>
          {m.attachments.length > 0 && (
            <ul className="mt-2 space-y-1 text-sm">
              {m.attachments.map((a) => (
                <li key={a.index} className="flex items-center gap-2">
                  <span className="text-xs text-slate-400 shrink-0">
                    {t("review.attachment")}
                  </span>
                  {a.available ? (
                    <a
                      href={reviewApi.attachmentUrl(inquiryId, a.index)}
                      target="_blank"
                      rel="noreferrer"
                      className="text-indigo-700 underline break-all"
                    >
                      {a.name ?? t("review.attachmentN", { n: a.index + 1 })}
                    </a>
                  ) : (
                    <span className="text-slate-400 break-all">
                      {a.name ?? t("review.attachmentN", { n: a.index + 1 })} {t("review.unavailable")}
                    </span>
                  )}
                  <span className="text-xs text-slate-400 shrink-0">
                    {a.status ?? "?"}
                    {size(a.size)}
                  </span>
                </li>
              ))}
            </ul>
          )}
        </div>
      ))}
    </section>
  );
}
