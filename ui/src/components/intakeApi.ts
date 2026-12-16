// Intake/capture API (M1). Uses api.ts:request(), which automatically
// omits the JSON Content-Type header for FormData bodies so the browser
// sets the multipart boundary itself.
import { request } from "../api";
import { t } from "../i18n";

export interface InquiryIntake {
  channel: string; // email | capture
  captured_by: string | null;
  forwarded_by: string | null;
  internal_sender: string | null;
  language: string; // de | en | other
  language_sure: boolean | null;
  customer_match: string | null; // kontakt | domain
  flags: string[];
  mailable: boolean;
  unmailable_reason: string | null;
  reference?: string | null; // linked | none_found (Inbox only)
  phone_clarification?: boolean | PhoneClarification | null;
}

export interface PhoneClarification {
  reason: string | null;
  // label + value rendered by the server (the review gap panel's own)
  open_gaps: {
    line_no: number;
    field: string;
    label?: string;
    value?: string | null;
  }[];
  unknown_family: number[];
}

export interface ReferenceLine {
  line_no: number;
  unit: string | null;
  article_no: string | null;
  name: string | null;
  quantity: string;
  unit_price: string;
  discount_pct: string;
  line_total: string;
}

export interface ReferenceView {
  status: "linked" | "none_found";
  note: string | null;
  inquiry_id?: string;
  inquiry_status?: string;
  created_at?: string;
  quote?: {
    version: number;
    status: string;
    sent_at: string;
    total_net: string | null;
    lines: ReferenceLine[];
  } | null;
}

export interface IntakeView
    extends Omit<InquiryIntake, "reference" | "phone_clarification"> {
  sender_email: string | null;
  customer: { id: string; name: string; erp_customer_no: string | null } |
    null;
  phone_clarification: PhoneClarification | null;
  reference: ReferenceView | null;
}

export interface CaptureResult {
  status: string; // created | attached | duplicate
  inquiry_id: string;
  enqueued: string | null;
  duplicate_suspects: unknown[];
}

export const intakeApi = {
  capture: (form: {
    note: string;
    files: File[];
    senderEmail?: string;
    subject?: string;
    captureId: string;
    inquiryId?: string;
  }) => {
    const body = new FormData();
    body.append("note", form.note);
    body.append("capture_id", form.captureId);
    if (form.senderEmail) body.append("sender_email", form.senderEmail);
    if (form.subject) body.append("subject", form.subject);
    if (form.inquiryId) body.append("inquiry_id", form.inquiryId);
    form.files.forEach((f) => body.append("files", f, f.name));
    return request<CaptureResult>("/inquiries/capture", {
      method: "POST",
      body,
    });
  },
  intake: (id: string, signal?: AbortSignal) =>
    request<IntakeView>(`/inquiries/${id}/intake`, { signal }),
  setSender: (id: string, senderEmail: string) =>
    request<{
      sender_email: string;
      customer: string | null;
      resumed: boolean;
      note?: string;
    }>(`/inquiries/${id}/sender`, {
      method: "PATCH",
      body: JSON.stringify({ sender_email: senderEmail }),
    }),
};

export function newCaptureId(): string {
  // one id per form instance: a double click or a resend after a queue
  // outage dedupes server-side instead of creating a second inquiry
  if (typeof crypto !== "undefined" && "randomUUID" in crypto) {
    return crypto.randomUUID().replace(/-/g, "");
  }
  return Array.from({ length: 32 }, () =>
    Math.floor(Math.random() * 16).toString(16)).join("");
}

export const LANGUAGE_DE: Record<string, string> = {
  de: "Deutsch",
  en: "Englisch",
  other: "Fremdsprache",
};

// the language badge/label in the UI language (unknown codes as stored)
export function languageLabel(code: string): string {
  const key = `intake.language.${code}`;
  const text = t(key);
  return text === key ? (LANGUAGE_DE[code] ?? code) : text;
}
