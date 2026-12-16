// Review page: WIE die Anfrage hereinkam (M1) — Kanal, Weiterleitung,
// Sprache, Kundenzuordnung, Hinweise; die telefonische Rückfrage mit
// offenen Angaben, 'Antwort erfassen' und 'Absender nachtragen'; und der
// Bezug 'wie letztes Mal' mit dem alten Angebot (nur lesend).
import { useCallback, useEffect, useState } from "react";
import { isAbortError } from "../hooks/useVisibilityPoll";
import { t, tp } from "../i18n";
import { tOr } from "../i18n/core";
import { NoteForm, ReferenceBox, SenderForm } from "./IntakeForms";
import { IntakeView, intakeApi, languageLabel } from "./intakeApi";

// a gap's field label: the server's German label (translated by the
// phrase rules), else the dictionary's, else the raw key
function gapLabel(field: string, label?: string): string {
  return label ? tp(label) : tOr(`intake.field.${field}`, field);
}

export default function IntakePanel({
  inquiryId,
  status,
  onChange,
}: {
  inquiryId: string;
  status: string;
  onChange: () => void;
}) {
  const [view, setView] = useState<IntakeView | null>(null);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(
    (signal?: AbortSignal) => {
      setError(null);
      intakeApi
        .intake(inquiryId, signal)
        .then(setView)
        .catch((e) => {
          if (isAbortError(e)) return;
          setError(e instanceof Error ? e.message : String(e));
        });
    },
    [inquiryId],
  );

  useEffect(() => {
    const controller = new AbortController();
    load(controller.signal);
    return () => controller.abort();
  }, [load, status]);

  if (error) {
    return (
      <p className="text-sm text-rose-600">
        {t("intake.error", { error: tp(error) })}
      </p>
    );
  }
  if (!view) return null;

  const refresh = () => {
    load();
    onChange();
  };
  const phone = view.phone_clarification;

  return (
    <section className="space-y-3" data-testid="intake-panel">
      <div className="flex flex-wrap gap-x-4 gap-y-1 text-sm text-slate-600">
        <span>
          {t("intake.channel")}{" "}
          <b>
            {view.channel === "capture"
              ? t("intake.channelCapture")
              : t("intake.channelEmail")}
          </b>
          {view.captured_by && ` ${t("intake.by", { who: view.captured_by })}`}
        </span>
        {view.forwarded_by && (
          <span>
            {t("intake.forwardedByLabel")} <b>{view.forwarded_by}</b>
          </span>
        )}
        <span>
          {t("intake.language")} {languageLabel(view.language)}
          {view.language_sure === false && ` ${t("intake.unsure")}`}
        </span>
        <span>
          {t("intake.customer")}{" "}
          {view.customer ? (
            <>
              <b>{view.customer.name}</b>
              {view.customer.erp_customer_no &&
                ` (${view.customer.erp_customer_no})`}
              {view.customer_match && (
                <span className="text-slate-400">
                  {" "}
                  {t("intake.via", {
                    basis:
                      view.customer_match === "kontakt"
                        ? t("intake.basis.kontakt")
                        : t("intake.basis.domain"),
                  })}
                </span>
              )}
            </>
          ) : (
            <span className="text-slate-400">{t("intake.unassigned")}</span>
          )}
        </span>
      </div>

      {view.flags.length > 0 && (
        <ul
          className="bg-amber-50 border border-amber-200 text-amber-900
                     rounded-lg px-4 py-2 text-sm list-disc list-inside"
        >
          {view.flags.map((f, i) => (
            <li key={i}>{tp(f)}</li>
          ))}
        </ul>
      )}

      {phone && (
        <div
          className="bg-sky-50 border border-sky-300 text-sky-900
                     rounded-lg px-4 py-3 text-sm space-y-2"
        >
          <p>
            <b>{t("intake.phoneTitle")}</b>
            {phone.reason && ` — ${tp(phone.reason)}`}. {t("intake.noDraft")}
          </p>
          {(phone.open_gaps.length > 0 || phone.unknown_family.length > 0) && (
            <ul className="list-disc list-inside">
              {phone.open_gaps.map((g, i) => (
                <li key={i}>
                  {g.value != null
                    ? t("intake.gapCheck", {
                        n: g.line_no,
                        label: gapLabel(g.field, g.label),
                        value: String(g.value),
                      })
                    : t("intake.gapMissing", {
                        n: g.line_no,
                        label: gapLabel(g.field, g.label),
                      })}
                </li>
              ))}
              {phone.unknown_family.map((line) => (
                <li key={`f${line}`}>
                  {t("intake.familyUnknown", { n: line })}
                </li>
              ))}
            </ul>
          )}
        </div>
      )}

      {(phone || !view.mailable) && (
        <SenderForm inquiryId={inquiryId} view={view} onDone={refresh} />
      )}

      <NoteForm inquiryId={inquiryId} open={!!phone} onDone={refresh} />

      {view.reference && <ReferenceBox reference={view.reference} />}
    </section>
  );
}
