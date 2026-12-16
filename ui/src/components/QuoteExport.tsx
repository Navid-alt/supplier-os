// ERP handover downloads for the shown quote version. Unpriced positions
// arrive with empty price cells and the reason in the "Hinweis" column.
import { t } from "../i18n";
import "../i18n/review";

export default function QuoteExport({
  inquiryId,
  version,
}: {
  inquiryId: string;
  version: number;
}) {
  const base = `/inquiries/${inquiryId}/quote`;
  const link = "text-indigo-700 underline text-sm";
  return (
    <span className="inline-flex items-center gap-3 text-sm">
      <span className="text-slate-500">{t("review.erpHandover", { version })}</span>
      <a href={`${base}.csv?version=${version}`} className={link}>
        CSV
      </a>
      <a href={`${base}.xlsx?version=${version}`} className={link}>
        XLSX
      </a>
    </span>
  );
}
