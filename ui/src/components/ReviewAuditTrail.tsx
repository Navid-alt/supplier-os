import { t, tp } from "../i18n";
import "../i18n/review";
import {
  actorLabel,
  formatDateTime,
  INQUIRY_STATUS_DE,
  label,
} from "../labels";
import type { ReviewBundleX } from "../reviewApi";

export default function ReviewAuditTrail({
  events,
  corrections,
}: {
  events: ReviewBundleX["events"];
  corrections: ReviewBundleX["corrections"];
}) {
  return (
    <section className="grid grid-cols-1 md:grid-cols-2 gap-6">
      <div className="bg-white rounded-xl shadow p-4">
        <h3 className="font-medium mb-2">{t("review.history")}</h3>
        <ol className="text-sm space-y-1">
          {events.map((e, i) => (
            <li key={i} className="text-slate-600">
              <span className="text-slate-400">{formatDateTime(e.at)}</span>{" "}
              {e.from ? label(INQUIRY_STATUS_DE, e.from) : "•"} →{" "}
              <b>{label(INQUIRY_STATUS_DE, e.to)}</b>{" "}
              <span className="text-slate-400">[{actorLabel(e.actor)}]</span>
            </li>
          ))}
        </ol>
      </div>
      <div className="bg-white rounded-xl shadow p-4">
        <h3 className="font-medium mb-2">{t("review.corrections")}</h3>
        {corrections.length === 0 ? (
          <p className="text-sm text-slate-400">{t("review.noCorrections")}</p>
        ) : (
          <ol className="text-sm space-y-1">
            {corrections.map((c, i) => (
              <li key={i} className="text-slate-600">
                {c.entity}.{c.field}:{" "}
                {c.confirmed ? (
                  <>
                    {c.new !== null && <>„{tp(c.new)}" </>}
                    {t("review.confirmed")}
                  </>
                ) : (
                  <>
                    „{c.old == null ? "—" : tp(c.old)}" → „
                    {c.new == null ? "—" : tp(c.new)}"
                  </>
                )}{" "}
                <span className="text-slate-400">[{c.actor}]</span>
              </li>
            ))}
          </ol>
        )}
      </div>
    </section>
  );
}
