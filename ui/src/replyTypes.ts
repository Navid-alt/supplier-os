// GET /inquiries/{id}/reply-proposal — classified customer replies to a
// SENT quote (LLM point #3). evidence_quote is null once the DSGVO
// retention scrub has blanked the underlying llm_call.

export interface ReplyProposalEntry {
  inbound_message_id: string;
  label: string;
  confidence: number;
  proposal: string | null;       // won | lost | unklar | null
  evidence_quote: string | null;
  redacted: boolean;
  at: string;
}

export interface ReplyProposalData {
  status: string;
  latest: ReplyProposalEntry | null;
  proposals: ReplyProposalEntry[];
}
