// "Unsicher erkannt": fields the extraction read below the confidence
// threshold. They are NOT gaps (the customer stated them) and the matcher
// never auto-chooses on them; confirming or correcting the value in the
// spec chip clears the flag.
import { t } from "../i18n";
import "../i18n/review";

export type UncertainMap = Record<string, number | null>;

function percent(conf: number | null | undefined): string {
  return conf == null ? t("review.noConfidence") : `${Math.round(conf * 100)} %`;
}

export function uncertainTitle(conf: number | null | undefined): string {
  return t("review.uncertainHelp", { pct: percent(conf) });
}

export function UncertainBadge({ conf }: { conf: number | null | undefined }) {
  return (
    <span
      title={uncertainTitle(conf)}
      className="ml-1 px-1.5 py-0.5 rounded-full text-[10px] font-semibold
                 uppercase tracking-wide bg-amber-200 text-amber-900"
    >
      {t("review.uncertainBadge")}
    </span>
  );
}

export function UncertainCount({ uncertain }: { uncertain?: UncertainMap }) {
  const fields = Object.keys(uncertain ?? {});
  if (fields.length === 0) return null;
  return (
    <span
      title={t("review.uncertainCountTitle", { fields: fields.join(", ") })}
      className="ml-2 px-2 py-0.5 rounded-full text-xs font-medium
                 bg-amber-100 text-amber-900 border border-amber-300"
    >
      {t("review.uncertainCount", { n: fields.length })}
    </span>
  );
}
