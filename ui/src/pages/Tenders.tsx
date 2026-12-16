// Ausschreibungs-Desk (S7f): Verfahren nach Frist, Verdikt-Badges.
// Bewusst minimal — die Detailarbeit passiert auf der Detailseite.
// Fristen zeigen Art + Resttage gegen JETZT (im Browser gerechnet);
// verstrichene/geschlossene Verfahren liegen im Archiv darunter.
import { useEffect, useState } from "react";
import { useNavigate } from "react-router-dom";
import "../i18n/tenders";
import { t } from "../i18n";
import { api, ProcedureRow } from "../api";
import DeadlineBadge from "../components/DeadlineBadge";
import { ReminderBadge } from "../components/TenderReminders";
import { STATUS_LABEL, VERDICT_LABEL } from "../components/tenderStatus";

const VERDICT_STYLE: Record<string, string> = {
  go: "bg-green-100 text-green-800",
  conditional: "bg-amber-100 text-amber-800",
  unknown: "bg-slate-100 text-slate-600",
  "no-go": "bg-red-100 text-red-700",
};

// the engine's "every deadline passed without a bid decision" finding
// and closed files — kept reachable, never mixed into the working desk
const ARCHIVED = new Set(["expired", "closed"]);

export default function Tenders() {
  const [rows, setRows] = useState<ProcedureRow[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [showArchive, setShowArchive] = useState(false);
  const navigate = useNavigate();

  useEffect(() => {
    // an outage must LOOK like an outage, never like an empty desk
    api.procedures()
      .then(setRows)
      .catch((e) => {
        setError(e instanceof Error ? e.message : t("tenders.error"));
        setRows([]);
      });
  }, []);

  if (rows === null) {
    return <div className="p-8 text-slate-500">{t("tenders.loading")}</div>;
  }

  const active = rows.filter((row) => !ARCHIVED.has(row.status));
  const archived = rows.filter((row) => ARCHIVED.has(row.status));

  const renderRow = (row: ProcedureRow) => (
    <button
      key={row.id}
      data-testid="tender-row"
      data-procedure-id={row.id}
      onClick={() => navigate(`/tenders/${row.id}`)}
      className="w-full text-left px-4 py-3 hover:bg-slate-50
                 flex items-center gap-4"
    >
      <div className="flex-1 min-w-0">
        <div className="truncate font-medium">
          {row.title ?? t("tenders.untitled")}
        </div>
        <div className="text-sm text-slate-500 truncate">
          {row.buyer_name ?? "?"} · {row.buyer_country ?? "?"}
          {row.assessed_at && (
            <span className="text-slate-400">
              {" "}{t("tenders.list.assessed", { date: row.assessed_at.slice(0, 10) })}
            </span>
          )}
        </div>
      </div>
      <DeadlineBadge facts={row} compact />
      <ReminderBadge reminders={row.reminders} />
      <span className="text-xs px-2 py-1 rounded bg-slate-100">
        {STATUS_LABEL[row.status] ?? row.status}
      </span>
      {row.verdict && (
        <span
          className={`text-xs px-2 py-1 rounded ${
            row.verdict_stale
              ? "bg-slate-100 text-slate-400 line-through"
              : VERDICT_STYLE[row.verdict] ?? ""
          }`}
          title={
            row.verdict_stale
              ? t("tenders.list.staleVerdict")
              : undefined
          }
        >
          {VERDICT_LABEL[row.verdict] ?? row.verdict}
        </span>
      )}
    </button>
  );

  return (
    <div className="max-w-5xl mx-auto p-6">
      <h1 className="text-xl font-semibold mb-4">{t("tenders.list.title")}</h1>
      {error && (
        <p className="text-red-600 mb-3">
          {t("tenders.list.loadError", { error })}
        </p>
      )}
      {rows.length === 0 && !error && (
        <p className="text-slate-500">
          {t("tenders.list.empty")}
        </p>
      )}
      {active.length > 0 && (
        <div className="divide-y border rounded bg-white">
          {active.map(renderRow)}
        </div>
      )}
      {active.length === 0 && archived.length > 0 && (
        <p className="text-slate-500">
          {t("tenders.list.noneOpen")}
        </p>
      )}
      {archived.length > 0 && (
        <div className="mt-6">
          <button
            onClick={() => setShowArchive(!showArchive)}
            className="text-sm text-slate-600 hover:underline"
          >
            {showArchive ? "▾" : "▸"} {t("tenders.list.archive", { n: archived.length })}
          </button>
          {showArchive && (
            <div className="divide-y border rounded bg-white mt-2">
              {archived.map(renderRow)}
            </div>
          )}
        </div>
      )}
    </div>
  );
}
