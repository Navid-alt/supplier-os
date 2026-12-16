import { useEffect, useId, useRef, useState } from "react";
import { t } from "../i18n";
import "../i18n/review";

export type ConfirmDialogInput = {
  defaultValue?: string;
  placeholder?: string;
  numeric?: boolean;
};

export type ConfirmDialogProps = {
  open: boolean;
  title: string;
  message?: string;
  confirmLabel: string;
  cancelLabel?: string;
  tone?: "primary" | "danger";
  input?: ConfirmDialogInput;
  onConfirm: (value: string) => void;
  onCancel: () => void;
};

export function parseLocalizedNumber(raw: string): number | null {
  const trimmed = raw.trim().replace(",", ".");
  if (!trimmed) return null;
  const num = Number(trimmed);
  return Number.isFinite(num) ? num : null;
}

export default function ConfirmDialog({
  open,
  title,
  message,
  confirmLabel,
  cancelLabel,
  tone = "primary",
  input,
  onConfirm,
  onCancel,
}: ConfirmDialogProps) {
  const [value, setValue] = useState(input?.defaultValue ?? "");
  const titleId = useId();
  const dialogRef = useRef<HTMLDivElement>(null);
  const inputRef = useRef<HTMLInputElement>(null);
  const cancelRef = useRef<HTMLButtonElement>(null);
  const previousFocusRef = useRef<HTMLElement | null>(null);
  const onCancelRef = useRef(onCancel);
  onCancelRef.current = onCancel;
  const hasInput = Boolean(input);
  const defaultValue = input?.defaultValue ?? "";

  useEffect(() => {
    if (!open) return;
    setValue(defaultValue);
  }, [open, defaultValue]);

  useEffect(() => {
    if (!open) return;
    previousFocusRef.current =
      document.activeElement instanceof HTMLElement
        ? document.activeElement
        : null;
    if (hasInput) {
      inputRef.current?.focus();
      inputRef.current?.select();
    } else {
      // Focus Cancel on irreversible confirmations so accidental Enter/Space
      // never commits a terminal action.
      cancelRef.current?.focus();
    }
    return () => {
      previousFocusRef.current?.focus();
    };
  }, [open, hasInput]);

  useEffect(() => {
    if (!open) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        onCancelRef.current();
        return;
      }
      if (e.key !== "Tab" || !dialogRef.current) return;
      const focusable = Array.from(
        dialogRef.current.querySelectorAll<HTMLElement>(
          'button:not([disabled]), input:not([disabled]), [tabindex]:not([tabindex="-1"])',
        ),
      );
      if (focusable.length === 0) return;
      const first = focusable[0];
      const last = focusable[focusable.length - 1];
      if (e.shiftKey && document.activeElement === first) {
        e.preventDefault();
        last.focus();
      } else if (!e.shiftKey && document.activeElement === last) {
        e.preventDefault();
        first.focus();
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [open]);

  if (!open) return null;

  const numericInvalid =
    Boolean(input?.numeric) && parseLocalizedNumber(value) === null;

  const confirmStyle =
    tone === "danger"
      ? "bg-rose-600 hover:bg-rose-700 text-white"
      : "bg-emerald-600 hover:bg-emerald-700 text-white";

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/40 p-4"
      onMouseDown={(e) => {
        if (e.target === e.currentTarget) onCancel();
      }}
    >
      <div
        ref={dialogRef}
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
        className="w-full max-w-md rounded-xl bg-white p-5 shadow-xl space-y-4 text-left"
      >
        <h3 id={titleId} className="text-base font-semibold text-slate-900">
          {title}
        </h3>
        {message && <p className="text-sm text-slate-600">{message}</p>}
        <form
          onSubmit={(e) => {
            e.preventDefault();
            if (numericInvalid) return;
            onConfirm(value);
          }}
          className="space-y-4"
        >
          {input && (
            <div className="space-y-1">
              <input
                ref={inputRef}
                value={value}
                onChange={(e) => setValue(e.target.value)}
                placeholder={input.placeholder}
                inputMode={input.numeric ? "decimal" : undefined}
                className="w-full rounded-lg border border-slate-300 px-3 py-2 text-sm focus:border-slate-500 focus:outline-none"
              />
              {numericInvalid && value.trim() !== "" && (
                <p className="text-xs text-rose-600">
                  {t("review.invalidNumber")}
                </p>
              )}
            </div>
          )}
          <div className="flex justify-end gap-2">
            <button
              ref={cancelRef}
              type="button"
              onClick={onCancel}
              className="rounded-lg border border-slate-200 px-3 py-1.5 text-sm text-slate-600 hover:bg-slate-50"
            >
              {cancelLabel ?? t("review.cancel")}
            </button>
            <button
              type="submit"
              disabled={numericInvalid}
              className={`rounded-lg px-4 py-1.5 text-sm font-medium disabled:opacity-50 ${confirmStyle}`}
            >
              {confirmLabel}
            </button>
          </div>
        </form>
      </div>
    </div>
  );
}
