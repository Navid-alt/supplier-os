import "../i18n/tenders";
import { t } from "../i18n";
import type { ProcedureDetail } from "../api";
import { FAMILY_LABEL } from "./tenderStatus";

export default function CriteriaList({
  criteria,
}: {
  criteria: ProcedureDetail["criteria"];
}) {
  return (
    <div>
      <h2 className="font-semibold mb-2">
        {t("tenders.detail.criteria", { n: criteria.length })}
      </h2>
      <div className="divide-y border rounded bg-white">
        {criteria.map((criterion) => (
          <div key={criterion.id} className="px-4 py-2 text-sm">
            <span className="text-xs px-1.5 py-0.5 rounded bg-slate-100 mr-2">
              {FAMILY_LABEL[criterion.family] ?? criterion.family}
            </span>
            <span className="text-slate-800">
              {criterion.quote ?? criterion.description ?? "—"}
            </span>
            <span className="text-slate-400">
              {" "}
              · {criterion.source_tier}/{criterion.extraction}
              {criterion.code ? ` · ${criterion.code}` : ""}
            </span>
          </div>
        ))}
      </div>
    </div>
  );
}
