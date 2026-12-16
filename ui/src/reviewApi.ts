// Reviewer-workflow calls (M6/M7): outcome with loss reason, reviewer
// clarification rounds, follow-up worklist + internal items, attachment
// links — and the review bundle fields that came with them. Kept apart
// from api.ts so the shared client stays small.
import { request, ReviewBundle } from "./api";
import { t } from "./i18n";
import "./i18n/review";
import { formatDay, formatMoney } from "./labels";

export const LOSS_REASONS: [string, string][] = [
  "preis", "lieferzeit", "spezifikation", "wettbewerber", "keine_antwort",
  "sonstiges",
].map((value) => [value, t(`review.loss.${value}`)]);

export const lossReasonLabel = (value: string | null | undefined) =>
  LOSS_REASONS.find(([v]) => v === value)?.[1] ?? value ?? "";

export interface GapItem {
  line_no: number;
  field: string;
  label: string;
  value?: string | null;
  confidence?: number | null;
}

export interface Gaps {
  missing: GapItem[];
  verify: GapItem[];
  unknown_family: number[];
  uncertain: GapItem[];
}

export interface Parked {
  reason: "rounds_exhausted" | "no_positions" | "reviewer_request"
    | "phone_clarification";
  label: string;
  at: string;
  actor: string;
  note: string | null;
  open_gaps: GapItem[];
  // no_positions on a 'wie letztes Mal' inquiry whose reference resolved
  reference?: boolean;
}

export interface AskableField {
  line_no: number;
  field: string;
  label: string;
  value: string | null;
  preselect: boolean;
  reason: string | null;
}

// Derived from api.ts's ReviewBundle (not re-declared), so fields other
// modules add there flow through, and a ReviewBundleX stays assignable to
// ReviewBundle (checked at the bottom of this file).
type BaseClarification = ReviewBundle["clarifications"][number];
type BaseFollowup = ReviewBundle["followups"][number];
type BaseMessage = ReviewBundle["messages"][number];
type BaseAttachment = BaseMessage["attachments"][number];

export interface ClarificationView extends BaseClarification {
  missing_fields: {
    kind: string;
    line_no?: number;
    field?: string;
    label: string;
    value?: string | null;
    // null: blanked by the DSGVO scrub
    text?: string | null;
    origin?: string;
  }[];
  requested_by: string | null;
  note: string | null;
  drafting: boolean;
  stale: boolean;
  sent_at: string | null;
}

export interface FollowupView extends BaseFollowup {
  kind: "customer" | "reminder" | "escalation";
  recipient: string | null;
}

export interface AttachmentView extends BaseAttachment {
  index: number;
  mime: string | null;
  size: number | null;
  available: boolean;
}

export interface MessageView extends Omit<BaseMessage, "attachments"> {
  attachments: AttachmentView[];
}

export type ReviewBundleX = Omit<
  ReviewBundle,
  "messages" | "quote" | "clarifications" | "followups"
> & {
  messages: MessageView[];
  quote:
    | (NonNullable<ReviewBundle["quote"]> & {
        sent_at: string | null;
        loss_reason: string | null;
      })
    | null;
  clarifications: ClarificationView[];
  followups: FollowupView[];
  gaps: Gaps;
  parked: Parked | null;
  // what the pass after a reviewer-asked round could not merge silently
  revision_notes: string[];
  clarification_options: {
    rounds_used: number;
    rounds_max: number;
    fields: AskableField[];
  };
};

interface WorklistBase {
  inquiry_id: string;
  sender_email: string | null;
  subject: string | null;
  quote_version: number | null;
  quote_total: number | null;
  sent_at: string | null;
}

export interface WorklistTouch extends WorklistBase {
  followup_id: string;
  kind: FollowupView["kind"];
  touch_no: number;
  due_at: string;
  status: string;
  note: string;
}

export interface WorklistOutcome extends WorklistBase {
  since: string;
  customer_replied: boolean;
  suggested_reason: string | null;
}

export interface Worklist {
  followups_due: WorklistTouch[];
  escalations: WorklistTouch[];
  outcome_missing: WorklistOutcome[];
  grace_days: number;
}

export interface FieldChoice {
  line_no: number;
  field: string;
}

export const reviewApi = {
  review: (id: string, signal?: AbortSignal) =>
    request<ReviewBundleX>(`/inquiries/${id}/review`, { signal }),
  outcome: (
    id: string,
    outcome: "won" | "lost",
    lossReason?: string,
    note?: string,
  ) =>
    request<{ status: string }>(`/inquiries/${id}/outcome`, {
      method: "POST",
      body: JSON.stringify({ outcome, loss_reason: lossReason, note }),
    }),
  requestClarification: (
    id: string,
    fields: FieldChoice[],
    questions: string[],
    note: string,
  ) =>
    request<{
      id: string;
      round: number;
      status: string;
      drafting: boolean;
      warning?: string;
    }>(`/inquiries/${id}/request-clarification`, {
      method: "POST",
      body: JSON.stringify({ fields, questions, note }),
    }),
  worklist: (signal?: AbortSignal) =>
    request<Worklist>("/followups/worklist", { signal }),
  followupDone: (id: string) =>
    request(`/followups/${id}/done`, { method: "POST" }),
  followupDismiss: (id: string) =>
    request(`/followups/${id}/dismiss`, { method: "POST" }),
  attachmentUrl: (inquiryId: string, index: number) =>
    `/inquiries/${inquiryId}/attachments/${index}`,
};

export function formatDate(iso: string | null | undefined) {
  return iso ? formatDay(iso) : "—";
}

export function euro(n: number | null | undefined) {
  return n == null ? "—" : formatMoney(n);
}

// compile-time guard: components typed against api.ts's ReviewBundle
// keep accepting the review page's bundle
export const asReviewBundle = (bundle: ReviewBundleX): ReviewBundle => bundle;
