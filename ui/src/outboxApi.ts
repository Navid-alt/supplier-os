// Postausgang (mail sink): what the box wrote instead of sending. Read
// only — the files live in the sink directory, nothing here can send.
import { request } from "./api";

export interface OutboxRow {
  name: string;
  time: string;
  kind: string;
  to: string;
  subject: string;
  inquiry_id: string | null;
  message_id: string;
  size: number;
}

export interface OutboxList {
  active: boolean;
  items: OutboxRow[];
}

export interface OutboxAttachment {
  index: number;
  name: string;
  mime: string;
  size: number;
}

export interface OutboxMail extends OutboxRow {
  from: string;
  date: string;
  in_reply_to: string | null;
  text: string;
  attachments: OutboxAttachment[];
}

export interface OpsMode {
  shadow_mode: boolean;
  mail_sink: boolean;
}

const enc = encodeURIComponent;

export const outboxApi = {
  list: (signal?: AbortSignal) => request<OutboxList>("/ops/outbox", { signal }),
  view: (name: string, signal?: AbortSignal) =>
    request<OutboxMail>(`/ops/outbox/${enc(name)}/view`, { signal }),
  emlUrl: (name: string) => `/ops/outbox/${enc(name)}`,
  attachmentUrl: (name: string, index: number) =>
    `/ops/outbox/${enc(name)}/attachments/${index}`,
  mode: () => request<OpsMode>("/ops/mode"),
};
