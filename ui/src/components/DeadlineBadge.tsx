// Frist-Anzeige des Ausschreibungs-Desks: Art der Frist
// (Angebots-/Teilnahmefrist), Datum in Wiener Zeit und die Resttage —
// im Browser gegen JETZT gerechnet, nie aus einem gespeicherten
// "läuft noch N Tage" (das war nach einem Tag falsch und blieb es).
import "../i18n/tenders";
import { getLang, t, tp } from "../i18n";

const VIENNA_DAY = new Intl.DateTimeFormat("en-CA", {
  timeZone: "Europe/Vienna",
  year: "numeric",
  month: "2-digit",
  day: "2-digit",
});

// de-AT: "12.10.2026, 11:00" · en-GB: "12/10/2026, 11:00" — the first ten
// characters are the day in both, which the compact badge relies on
const VIENNA_LABEL = new Intl.DateTimeFormat(
  getLang() === "en" ? "en-GB" : "de-AT", {
  timeZone: "Europe/Vienna",
  day: "2-digit",
  month: "2-digit",
  year: "numeric",
  hour: "2-digit",
  minute: "2-digit",
});

export function fristLabel(kind: string | null | undefined): string {
  if (kind === "angebot" || kind === "teilnahme") {
    return t(`tenders.deadline.kind.${kind}`);
  }
  return t("tenders.deadline.kind.generic");
}

function shortLabel(kind: string | null | undefined): string {
  if (kind === "angebot" || kind === "teilnahme") {
    return t(`tenders.deadline.short.${kind}`);
  }
  return t("tenders.deadline.kind.generic");
}

export function formatVienna(iso: string): string {
  return VIENNA_LABEL.format(new Date(iso));
}

/** Kalendertage in Wien von heute bis zum Fristtag (0 = heute). */
export function daysLeft(iso: string, now: Date = new Date()): number {
  const day = (d: Date) => Date.parse(VIENNA_DAY.format(d));
  return Math.round((day(new Date(iso)) - day(now)) / 86_400_000);
}

function remaining(days: number): string {
  if (days < 0) return days === -1 ? t("tenders.deadline.expiredYesterday")
    : t("tenders.deadline.expiredDays", { n: -days });
  if (days === 0) return t("tenders.deadline.today");
  if (days === 1) return t("tenders.deadline.tomorrow");
  return t("tenders.deadline.daysLeft", { n: days });
}

export interface DeadlineFacts {
  deadline: string | null;
  deadline_kind?: string | null;
  deadline_latest?: string | null;
  deadline_anomaly?: string | null;
}

export default function DeadlineBadge({
  facts,
  compact = false,
}: {
  facts: DeadlineFacts;
  compact?: boolean;
}) {
  const label = fristLabel(facts.deadline_kind);
  if (!facts.deadline) {
    if (facts.deadline_anomaly) {
      return (
        <span
          className="text-xs px-2 py-1 rounded bg-amber-100 text-amber-800"
          title={tp(facts.deadline_anomaly)}
        >
          {t("tenders.deadline.implausible")}
        </span>
      );
    }
    return (
      <span className="text-sm text-slate-500">
        {t("tenders.deadline.unknown")}
      </span>
    );
  }
  const now = new Date();
  const passed = new Date(facts.deadline).getTime() <= now.getTime();
  const latestOpen =
    passed &&
    facts.deadline_latest &&
    new Date(facts.deadline_latest).getTime() > now.getTime();
  const days = daysLeft(facts.deadline, now);
  const tone = passed && !latestOpen
    ? "bg-slate-200 text-slate-600"
    : days <= 1
      ? "bg-red-100 text-red-700"
      : days <= 7
        ? "bg-amber-100 text-amber-800"
        : "bg-slate-100 text-slate-700";
  const date = formatVienna(facts.deadline);
  return (
    <span
      className={`text-xs px-2 py-1 rounded whitespace-nowrap ${tone}`}
      title={`${label} ${date} ${t("tenders.deadline.vienna")}`}
    >
      {compact ? shortLabel(facts.deadline_kind) : label}{" "}
      {compact ? date.slice(0, 10) : date} ·{" "}
      {latestOpen
        ? t("tenders.deadline.furtherLots", {
            date: formatVienna(facts.deadline_latest!).slice(0, 10),
          })
        : remaining(days)}
    </span>
  );
}
