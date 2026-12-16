// API calls of the Nachweis library (E2) and the answer drafts (E3) —
// kept beside api.ts so the shared client stays small.
import { request } from "./api";

export type EvidenceStatus =
  | "abgelaufen"
  | "läuft bald ab"
  | "noch nicht gültig"
  | "gültig"
  | "ersetzt";

export interface EvidenceRow {
  id: string;
  kind: string;
  title: string;
  issuer: string | null;
  valid_from: string | null;
  valid_until: string | null;
  issued_at: string | null;
  status: EvidenceStatus;
  status_detail: string;
  replaces: string | null;
  replaced_by: string | null;
  file_name: string | null;
  file_present: boolean | null;
  has_contact: boolean;
  // fictional demo evidence (scripts.demo tender): never hand it in
  demo?: boolean;
  attributes: Record<string, unknown>;
  created_at: string | null;
}

export interface EvidenceOverview {
  stand: string;
  soon_days: number;
  counts: Record<EvidenceStatus, number>;
  items: EvidenceRow[];
}

export interface AnswerDraft {
  datei: string;
  frage: string;
  fakten: string[];
  betreff: string;
  status: string;
  erstellt: string;
  akteur: string;
  hinweise: string[];
  text: string | null;
}

export const evidenceApi = {
  library: (includeReplaced: boolean, signal?: AbortSignal) =>
    request<EvidenceOverview>(
      `/evidence?include_replaced=${includeReplaced ? "true" : "false"}`,
      { signal },
    ),
  answers: (procedureId: string) =>
    request<AnswerDraft[]>(`/tenders/procedures/${procedureId}/answers`),
  draftAnswer: (procedureId: string, frage: string, fakten: string[]) =>
    request<AnswerDraft>(`/tenders/procedures/${procedureId}/answers`, {
      method: "POST",
      body: JSON.stringify({ frage, fakten }),
    }),
};
