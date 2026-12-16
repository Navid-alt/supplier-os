// Strukturierte Lückenliste + Park-Grund (R4) — aus gespeicherten Daten,
// kein Sprachmodell. Früher sah der Prüfer die Lücken nur im Text des
// Rückfrage-Entwurfs, und warum ein Vorgang geparkt ist, stand nur im
// Ereignis-Detail. Labels, Park-Grund und Anzeigewerte kommen deutsch
// vom Backend; tp() übersetzt sie hinter dem Sprachschalter.
import { GapItem, Gaps, Parked } from "../reviewApi";
import { t, tp } from "../i18n";
import "../i18n/review";
import { actorLabel, formatDateTime } from "../labels";

const ACTIVE = new Set([
  "gap_check", "awaiting_clarification", "matching", "pricing", "in_review",
]);

function item(g: GapItem) {
  return `${t("review.pos", { n: g.line_no })} · ${tp(g.label)}`;
}

export default function GapPanel({
  status,
  gaps,
  parked,
}: {
  status: string;
  gaps: Gaps;
  parked: Parked | null;
}) {
  const hasGaps =
    gaps.missing.length + gaps.verify.length + gaps.uncertain.length +
      gaps.unknown_family.length > 0;
  if (!parked && !(hasGaps && ACTIVE.has(status))) return null;

  // the note is the system's own text when the gap stage parked for a
  // phone call; on a reviewer round it is the reviewer's free text (data)
  const parkedNote = parked?.note
    ? parked.reason === "phone_clarification" ? tp(parked.note) : parked.note
    : null;

  return (
    <section className="space-y-3" data-testid="gap-panel">
      {parked && (
        <div className={`border px-4 py-3 rounded-lg text-sm
          ${parked.reason === "reviewer_request"
            ? "bg-sky-50 border-sky-300 text-sky-900"
            : "bg-amber-50 border-amber-300 text-amber-900"}`}>
          <b>{tp(parked.label)}</b>
          <span className="text-xs opacity-70">
            {" "}· {formatDateTime(parked.at)} ·{" "}
            {actorLabel(parked.actor)}
          </span>
          {parked.open_gaps.length > 0 && (
            <p className="mt-1">
              {t("review.stillOpen")}{" "}
              {parked.open_gaps
                .map((g) => item(g) + (g.value ? ` (${tp(g.value)})` : ""))
                .join(" · ")}
            </p>
          )}
          {parkedNote && <p className="mt-1">{t("review.note", { text: parkedNote })}</p>}
          {parked.reason === "rounds_exhausted" && (
            <p className="mt-1 text-xs">
              {t("review.roundsExhaustedHint")}
            </p>
          )}
          {parked.reason === "phone_clarification" && (
            <p className="mt-1 text-xs">
              {t("review.phoneHint")}
            </p>
          )}
          {parked.reason === "no_positions" && parked.reference && (
            <p className="mt-1 text-xs">
              {t("review.referenceHint")}
            </p>
          )}
          {parked.reason === "no_positions" && !parked.reference && (
            <p className="mt-1 text-xs">
              {t("review.noPositionsHint")}
            </p>
          )}
        </div>
      )}

      {hasGaps && ACTIVE.has(status) && (
        <div className="bg-white rounded-xl shadow p-4 text-sm space-y-1">
          {gaps.missing.length > 0 && (
            <p>
              <b className="text-rose-700">
                {t("review.missingTitle")}
              </b>{" "}
              {gaps.missing.map(item).join(" · ")}
            </p>
          )}
          {gaps.unknown_family.length > 0 && (
            <p>
              <b className="text-rose-700">{t("review.unknownFamilyTitle")}</b>{" "}
              {gaps.unknown_family.map((n) => t("review.pos", { n })).join(" · ")}
            </p>
          )}
          {gaps.verify.length > 0 && (
            <p>
              <b className="text-orange-700">
                {t("review.verifyTitle")}
              </b>{" "}
              {gaps.verify.map((g) => `${item(g)} ${tp(g.value)}`).join(" · ")}
            </p>
          )}
          {gaps.uncertain.length > 0 && (
            <p>
              <b className="text-amber-700">{t("review.uncertainTitle")}</b>{" "}
              {gaps.uncertain
                .map((g) =>
                  // a stated field WITHOUT a confidence is flagged too
                  `${item(g)} ${tp(g.value)} (${g.confidence != null
                    ? `${Math.round(g.confidence * 100)} %`
                    : t("review.noConfidence")})`)
                .join(" · ")}
            </p>
          )}
        </div>
      )}
    </section>
  );
}
