// Inbox badges for HOW an inquiry came in (M1): capture vs mail,
// internal forward, language, 'wie letztes Mal', phone clarification.
import { InquiryRow } from "../api";
import { t, tp } from "../i18n";
import { InquiryIntake, languageLabel } from "./intakeApi";

const pill = "inline-block whitespace-nowrap px-2 py-0.5 rounded-full text-xs";

export default function IntakeBadges({
  row,
}: {
  // the Inbox row as served; `intake` rides along without api.ts edits
  row: InquiryRow & { intake?: InquiryIntake };
}) {
  const intake = row.intake;
  if (!intake) return null;
  return (
    <>
      {intake.channel === "capture" ? (
        <span className={`${pill} bg-teal-100 text-teal-800`}
              title={intake.captured_by
                ? t("intake.capturedBy", { who: intake.captured_by })
                : undefined}>
          {t("intake.badge.captured")}
        </span>
      ) : (
        // the default channel stays quiet: a label, not a pill
        <span className="text-xs text-slate-400">{t("intake.badge.mail")}</span>
      )}
      {intake.forwarded_by && (
        <span className={`${pill} bg-slate-100 text-slate-700`}
              title={t("intake.forwardedBy", { who: intake.forwarded_by })}>
          {t("intake.badge.forwarded")}
        </span>
      )}
      {intake.language !== "de" && (
        <span className={`${pill} bg-fuchsia-100 text-fuchsia-800`}>
          {languageLabel(intake.language)}
        </span>
      )}
      {intake.reference === "linked" && (
        <span className={`${pill} bg-emerald-100 text-emerald-800`}>
          {t("intake.badge.reference")}
        </span>
      )}
      {intake.reference === "none_found" && (
        <span className={`${pill} bg-amber-100 text-amber-800`}>
          {t("intake.badge.referenceMissing")}
        </span>
      )}
      {intake.phone_clarification === true && (
        <span className={`${pill} bg-sky-100 text-sky-800`}>
          {t("intake.badge.phone")}
        </span>
      )}
      {!intake.mailable && intake.phone_clarification !== true && (
        <span className={`${pill} bg-slate-200 text-slate-700`}
              title={intake.unmailable_reason
                ? tp(intake.unmailable_reason) : undefined}>
          {t("intake.badge.noMailSender")}
        </span>
      )}
    </>
  );
}
