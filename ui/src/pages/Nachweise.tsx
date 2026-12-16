// Nachweis-Bibliothek (E2): was gilt, was bald abläuft, was abgelaufen
// oder ersetzt ist — dringendstes zuerst. Nur lesend: gepflegt wird die
// Bibliothek über `python -m scripts.evidence` (Erneuerungen als neue
// Einträge, die alten bleiben als Historie). Status-Werte und Detail-
// Texte schreibt evidence_status.py auf Deutsch; angezeigt wird in der
// UI-Sprache (Wörterbuch bzw. Regelübersetzung).
import { useEffect, useState } from "react";
import "../i18n/tenders";
import { isAbortError } from "../hooks/useVisibilityPoll";
import { t, tp } from "../i18n";
import {
  EvidenceOverview, EvidenceStatus, evidenceApi,
} from "../evidenceApi";

const STATUS_STYLE: Record<EvidenceStatus, string> = {
  abgelaufen: "bg-red-100 text-red-700",
  "läuft bald ab": "bg-amber-100 text-amber-800",
  "noch nicht gültig": "bg-sky-100 text-sky-800",
  gültig: "bg-green-100 text-green-800",
  ersetzt: "bg-slate-100 text-slate-500",
};

const statusLabel = (status: EvidenceStatus) =>
  t(`tenders.evidence.status.${status}`);

const KINDS = ["zertifikat", "registrierung", "versicherung", "referenz",
               "eigenerklaerung", "hersteller-zertifikat", "sonstig"];
const kindLabel = (kind: string) =>
  KINDS.includes(kind) ? t(`tenders.evidence.kind.${kind}`) : kind;

export default function Nachweise() {
  const [data, setData] = useState<EvidenceOverview | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [showReplaced, setShowReplaced] = useState(false);

  useEffect(() => {
    const controller = new AbortController();
    setError(null);
    // an outage must LOOK like an outage, never like an empty library
    evidenceApi.library(showReplaced, controller.signal)
      .then(setData)
      .catch((e) => {
        if (isAbortError(e)) return;
        setError(e instanceof Error ? tp(e.message) : t("tenders.error"));
      });
    return () => controller.abort();
  }, [showReplaced]);

  if (!data && !error) {
    return <div className="p-8 text-slate-500">{t("tenders.loading")}</div>;
  }

  return (
    <div className="max-w-5xl mx-auto p-6">
      <h1 className="text-xl font-semibold">{t("tenders.evidence.title")}</h1>
      {data && (
        <p className="text-sm text-slate-500 mb-4">
          {t("tenders.evidence.intro", {
            date: data.stand.slice(0, 10), n: data.soon_days,
          })}{" "}
          <code>python -m scripts.evidence</code>
        </p>
      )}
      {error && (
        <p className="text-red-600 mb-3">
          {t("tenders.evidence.loadError", { error })}
        </p>
      )}
      {data && (
        <>
          <div className="flex flex-wrap gap-2 items-center mb-4">
            {(Object.keys(STATUS_STYLE) as EvidenceStatus[])
              .filter((status) => data.counts[status])
              .map((status) => (
                <span key={status}
                      className={`text-xs px-2 py-1 rounded
                                  ${STATUS_STYLE[status]}`}>
                  {data.counts[status]} {statusLabel(status)}
                </span>
              ))}
            <label className="ml-auto text-sm text-slate-600 flex
                              items-center gap-2">
              <input type="checkbox" checked={showReplaced}
                     onChange={(e) => setShowReplaced(e.target.checked)} />
              {t("tenders.evidence.showReplaced")}
            </label>
          </div>
          {data.items.length === 0 ? (
            <p className="text-slate-500">
              {t("tenders.evidence.emptyBefore")}{" "}
              <code>python -m scripts.evidence add</code>{" "}
              {t("tenders.evidence.emptyAfter")}
            </p>
          ) : (
            <table className="w-full text-sm border rounded bg-white">
              <thead className="text-left text-slate-500 bg-slate-50">
                <tr>
                  <th className="px-3 py-2">{t("tenders.evidence.col.status")}</th>
                  <th className="px-3 py-2">{t("tenders.evidence.col.kind")}</th>
                  <th className="px-3 py-2">{t("tenders.evidence.col.title")}</th>
                  <th className="px-3 py-2">{t("tenders.evidence.col.validity")}</th>
                  <th className="px-3 py-2">{t("tenders.evidence.col.file")}</th>
                </tr>
              </thead>
              <tbody className="divide-y">
                {data.items.map((item) => (
                  <tr key={item.id}
                      className={item.status === "ersetzt"
                        ? "text-slate-400" : ""}>
                    <td className="px-3 py-2 whitespace-nowrap">
                      <span className={`text-xs px-2 py-1 rounded
                                        ${STATUS_STYLE[item.status]}`}>
                        {statusLabel(item.status)}
                      </span>
                    </td>
                    <td className="px-3 py-2 whitespace-nowrap">
                      {kindLabel(item.kind)}
                    </td>
                    <td className="px-3 py-2">
                      <div className="font-medium">
                        {item.demo && (
                          <span className="text-xs font-semibold px-1.5
                                           py-0.5 rounded bg-red-100
                                           text-red-800 mr-2"
                                title={t("tenders.evidence.demoTitle")}>
                            {t("tenders.demo")}
                          </span>
                        )}
                        {item.title}
                      </div>
                      {item.issuer && (
                        <div className="text-slate-500">{item.issuer}</div>
                      )}
                    </td>
                    <td className="px-3 py-2 text-slate-600">
                      {tp(item.status_detail)}
                    </td>
                    <td className="px-3 py-2 whitespace-nowrap">
                      {item.file_name === null ? (
                        <span className="text-slate-400">—</span>
                      ) : item.file_present ? (
                        <span title={item.file_name}>✓</span>
                      ) : (
                        <span className="text-red-600"
                              title={item.file_name}>
                          {t("tenders.evidence.fileMissing")}
                        </span>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </>
      )}
    </div>
  );
}
