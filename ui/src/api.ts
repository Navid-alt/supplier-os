// Thin API client. Cookies ride along automatically (same origin via the
// vite proxy in dev, same server in prod). A 401 anywhere sends the user
// to the login screen.
import type { BaselineData, KpiData, KpiSnapshotRow } from "./kpiTypes";
import { t } from "./i18n";
import type { ReplyProposalData } from "./replyTypes";

export class ApiError extends Error {
  status: number;
  constructor(status: number, message: string) {
    super(message);
    this.status = status;
  }
}

export async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const headers = new Headers(init?.headers);
  if (!(init?.body instanceof FormData) && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }
  const response = await fetch(path, {
    ...init,
    headers,
  });
  if (response.status === 401 && !path.startsWith("/auth")) {
    window.location.href = "/login";
    throw new ApiError(401, t("app.loginRequired"));
  }
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    // detail may be an OBJECT (the package_ready gate answers
    // {error, gaps}) — stringify it readably, never "[object Object]"
    const detail = data.detail;
    let message: string;
    if (detail == null) {
      message = response.statusText;
    } else if (typeof detail === "string") {
      message = detail;
    } else if (Array.isArray(detail)) {
      const parts = detail
        .map((item) => {
          if (typeof item === "string") return item;
          if (item && typeof item === "object" && "msg" in item) {
            const loc = Array.isArray(item.loc)
              ? item.loc.filter((part: unknown) => part !== "body").join(".")
              : "";
            return loc ? `${loc}: ${String(item.msg)}` : String(item.msg);
          }
          return JSON.stringify(item);
        })
        .filter(Boolean);
      message = parts.length ? parts.join(" · ") : response.statusText;
    } else if (detail.error) {
      message =
        detail.error +
        (Array.isArray(detail.gaps) && detail.gaps.length
          ? ` — ${detail.gaps.slice(0, 3).join(" · ")}`
          : "");
    } else {
      message = JSON.stringify(detail);
    }
    throw new ApiError(response.status, message);
  }
  return data as T;
}

export const api = {
  me: () => request<{ email: string | null }>("/auth/me"),
  requestLink: (email: string) =>
    request<{ status: string }>("/auth/request-link", {
      method: "POST",
      body: JSON.stringify({ email }),
    }),
  logout: () => request("/auth/logout", { method: "POST" }),
  inquiries: (signal?: AbortSignal) =>
    request<InquiryRow[]>("/inquiries", { signal }),
  review: (id: string, signal?: AbortSignal) =>
    request<ReviewBundle>(`/inquiries/${id}/review`, { signal }),
  editSpec: (positionId: string, field: string, value: string | null) =>
    request(`/positions/${positionId}/specs`, {
      method: "PATCH",
      body: JSON.stringify({ field, value }),
    }),
  chooseMatch: (positionId: string, candidateId: string) =>
    request(`/positions/${positionId}/choose-match`, {
      method: "POST",
      body: JSON.stringify({ candidate_id: candidateId }),
    }),
  overrideLine: (lineId: string, field: string, value: number) =>
    request(`/quote-lines/${lineId}`, {
      method: "PATCH",
      body: JSON.stringify({ field, value }),
    }),
  approve: (id: string) =>
    request<{ status: string }>(`/inquiries/${id}/approve`, { method: "POST" }),
  reject: (id: string, reason: string) =>
    request(`/inquiries/${id}/reject`, {
      method: "POST",
      body: JSON.stringify({ reason }),
    }),
  outcome: (id: string, outcome: "won" | "lost") =>
    request(`/inquiries/${id}/outcome`, {
      method: "POST",
      body: JSON.stringify({ outcome }),
    }),
  editClarification: (id: string, draft: string) =>
    request(`/clarifications/${id}`, {
      method: "PATCH",
      body: JSON.stringify({ draft }),
    }),
  approveClarification: (id: string) =>
    request(`/clarifications/${id}/approve`, { method: "POST" }),
  approveFollowup: (id: string) =>
    request(`/followups/${id}/approve`, { method: "POST" }),
  editFollowup: (id: string, draft: string) =>
    request(`/followups/${id}`, {
      method: "PATCH",
      body: JSON.stringify({ draft }),
    }),
  kpis: (period?: string) =>
    request<KpiData>(
      `/kpis/metrics${period ? `?period=${encodeURIComponent(period)}` : ""}`),
  kpiBaseline: () => request<BaselineData>("/kpis/baseline"),
  setKpiBaseline: (value_hours: string, measured_on: string, note: string) =>
    request<BaselineData>("/kpis/baseline", {
      method: "POST",
      body: JSON.stringify({ value_hours, measured_on, note }),
    }),
  kpiSnapshots: (signal?: AbortSignal) =>
    request<KpiSnapshotRow[]>("/kpis/snapshots", { signal }),
  replyProposal: (id: string) =>
    request<ReplyProposalData>(`/inquiries/${id}/reply-proposal`),
  procedures: (status?: string) =>
    request<ProcedureRow[]>(
      `/tenders/procedures${status ? `?status=${status}` : ""}`),
  procedure: (id: string, signal?: AbortSignal) =>
    request<ProcedureDetail>(`/tenders/procedures/${id}`, { signal }),
  decideProcedure: (id: string, decision: string, note?: string) =>
    request<{ id: string; status: string }>(
      `/tenders/procedures/${id}/decide`, {
        method: "POST",
        body: JSON.stringify({ decision, note }),
      }),
};

export interface ProcedureRow {
  id: string;
  procedure_key: string;
  title: string | null;
  buyer_name: string | null;
  buyer_country: string | null;
  status: string;
  deadline: string | null;
  verdict: string | null;
  verdict_reasons: string | null;
  assessed_at: string | null;
  // read-time deadline state (computed server-side against NOW)
  deadline_kind?: string | null;
  deadline_latest?: string | null;
  deadline_anomaly?: string | null;
  days_left?: number | null;
  deadline_passed?: boolean;
  all_deadlines_passed?: boolean;
  verdict_stale?: boolean;
  reminders?: TenderReminder[];
}

export interface TenderReminder {
  kind: string;
  text: string;
  due: string | null;
  created_at: string | null;
}

export interface CriterionRow {
  id: string;
  family: string;
  code: string | null;
  binds: string;
  source_tier: string;
  extraction: string;
  curable: boolean | null;
  confidence: number | null;
  quote: string | null;
  description: string | null;
}

export interface NachweisEntry {
  family: string;
  quote: string;
  reasons: string;
  // backed by fictional demo evidence: DEMO-Nachweis, nicht einreichen
  demo?: boolean;
}

export interface ProcedureDetail extends ProcedureRow {
  criteria: CriterionRow[];
  nachweis_check: {
    counts: Record<string, number>;
    sections: Record<string, NachweisEntry[]>;
    abgleich: string;
    rechtslage?: { regime: string; text: string } | null;
    demo_evidence?: number;
  } | null;
}

export interface InquiryRow {
  id: string;
  status: string;
  sender_email: string | null;
  subject: string | null;
  product_family: string | null;
  created_at: string;
  badges: {
    duplicate_suspect: boolean;
    alerts: number;
    unpriced: number;
    // a message after extraction, only while the release is still ahead
    stale_messages: boolean;
    // the customer (or a bounce) wrote after the quote was sent
    reply_after_send: boolean;
  };
  quote_total: number | null;
}

export interface Candidate {
  id: string;
  article_no: string;
  name: string;
  rank: number;
  score: number;
  layer: string;
  reasoning: string;
  chosen: boolean;
}

export interface AppliedRules {
  rules?: {
    rule?: string;
    type?: string;
    pct?: number;
    scope?: string;
    scope_value?: string | null;
    version?: number;
    note?: string;
  }[];
  replaced?: {
    rule?: string;
    type?: string;
    pct?: number;
    scope?: string;
    scope_value?: string | null;
  }[];
  override?: { discount_pct?: number; unit_price?: number };
  alerts?: { kind?: string; note?: string; [key: string]: unknown }[];
  match?: { layer?: string; chosen?: boolean; reasoning?: string };
  cost?: { price?: number; source?: string };
  margin?: { pct?: number; floor_pct?: number; source?: string };
  [key: string]: unknown;
}

export interface PositionView {
  id: string;
  line_no: number;
  quantity: number | null;
  unit: string | null;
  family: string | null;
  free_text: string | null;
  specs: Record<string, unknown>;
  // per spec: the text that normalizes back to exactly the stored value
  // (the edit field starts from it; submitting it unchanged confirms)
  spec_text?: Record<string, string>;
  confidence: Record<string, number>;
  // fields read below the confidence threshold (null = no confidence)
  uncertain?: Record<string, number | null>;
  candidates: Candidate[];
  // why a position has no quote line (quantity/list price missing)
  pricing_alerts?: { kind?: string; [key: string]: unknown }[];
  line: {
    id: string;
    unit_price: number;
    discount_pct: number;
    line_total: number;
    applied_rules: AppliedRules;
  } | null;
}

export interface DeliveryAddress {
  text: string;
  zusatz: string | null;
  strasse: string | null;
  plz: string | null;
  ort: string | null;
  land: string | null;
  parsed: boolean;
  confidence: number | null;
  unsicher: boolean;
}

export interface ReviewBundle {
  inquiry: {
    id: string;
    status: string;
    sender_email: string | null;
    product_family: string | null;
    created_at: string;
    delivery_address?: DeliveryAddress | null;
  };
  messages: {
    subject: string | null;
    body: string | null;
    received_at: string | null;
    attachments: { name: string; status: string; parser: string | null }[];
  }[];
  positions: PositionView[];
  quote: {
    id: string;
    version: number;
    status: string;
    total_net: number | null;
  } | null;
  clarifications: {
    id: string;
    round: number;
    status: string;
    missing_fields: unknown[];
    draft: string | null;
  }[];
  events: {
    from: string | null;
    to: string;
    actor: string;
    at: string;
    detail: Record<string, unknown> | null;
  }[];
  corrections: {
    entity: string;
    field: string;
    // display form (German; pairs and sets no longer a Python repr)
    old: string | null;
    new: string | null;
    // the reviewer re-submitted the stored value: a confirmation
    confirmed: boolean;
    actor: string;
    at: string;
  }[];
  followups: {
    id: string;
    touch_no: number;
    due_at: string;
    status: string;
    draft: string | null;
    outcome: string | null;
    sent_at: string | null;
  }[];
  // messages after the last extraction, counted only before approval
  stale_messages: number;
  // replies to the SENT quote that no reply proposal covers
  unclassified_replies: number;
}
