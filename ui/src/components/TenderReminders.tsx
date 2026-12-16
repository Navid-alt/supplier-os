// Frist-Erinnerungen des Bietbogens (T6-D4): Ereignisse, die die
// tägliche Kette schreibt — nie Mails. Badge für die Liste, Liste für
// die Detailseite; gezeigt werden nur Erinnerungen zur AKTUELLEN Frist.
// Die Texte schreibt reminders.py auf Deutsch; die Anzeige übersetzt
// sie regelbasiert (i18n/tenders.ts), nie frei.
import "../i18n/tenders";
import { t, tp } from "../i18n";
import { TenderReminder } from "../api";

const KIND_TONE: Record<string, string> = {
  frist_abgelaufen: "border-red-300",
  los_frist_abgelaufen: "border-amber-300",
  frist_t1: "border-red-300",
  frist_t3: "border-amber-300",
  spaetester_start: "border-amber-300",
  frist_t7: "border-slate-300",
  frist_unbekannt: "border-slate-300",
};

export function ReminderBadge({ reminders }: { reminders?: TenderReminder[] }) {
  if (!reminders || reminders.length === 0) return null;
  const urgent = reminders.some((r) =>
    ["frist_abgelaufen", "frist_t1"].includes(r.kind));
  return (
    <span
      className={`text-xs px-2 py-1 rounded whitespace-nowrap ${
        urgent ? "bg-red-600 text-white" : "bg-amber-100 text-amber-800"
      }`}
      title={reminders.map((r) => tp(r.text)).join("\n")}
    >
      ⏰ {reminders.length}
    </span>
  );
}

export default function ReminderList({
  reminders,
}: {
  reminders?: TenderReminder[];
}) {
  if (!reminders || reminders.length === 0) return null;
  return (
    <div className="space-y-2">
      <h2 className="font-semibold">
        {t("tenders.reminders.title", { n: reminders.length })}
      </h2>
      {reminders.map((reminder, i) => (
        <div
          key={i}
          className={`border-l-4 ${
            KIND_TONE[reminder.kind] ?? "border-slate-300"
          } bg-white border rounded p-3 text-sm`}
        >
          <div className="text-slate-800">{tp(reminder.text)}</div>
          {reminder.due && (
            <div className="text-slate-400 text-xs">
              {t("tenders.reminders.dueSince", { date: reminder.due })}
            </div>
          )}
        </div>
      ))}
    </div>
  );
}
