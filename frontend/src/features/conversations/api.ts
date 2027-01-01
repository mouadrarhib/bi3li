import { ApiContractError, isRecord, requestJson, requestNoContent, uploadMultipart } from "../../lib/api";
import type { ResourceMedia } from "../resources/api";
import type { MediaDraft } from "./media/formats";

const root = "/api/v1/conversations" as const;
export const deliveryStatuses = ["pending", "sent", "delivered", "read", "failed"] as const;
export type DeliveryStatus = typeof deliveryStatuses[number];

export type Page<T> = { items: T[]; next: string | null };
export type Account = {
  id: string; phone: string; name: string | null; active: boolean; provider: "meta" | "gowa" | null;
};
export const labelColors = ["slate", "red", "orange", "amber", "green", "teal", "blue"] as const;
export const assistanceLabelId = "system:human_assistance";
type LabelColor = typeof labelColors[number];
export type Label = { id: string; name: string; color: LabelColor; kind: "custom" | "system" };
export type CatalogLabel = Label & { customerCount: number };
export type LabelFields = Pick<Label, "name" | "color">;
export type Assistance = {
  status: "active" | "resolved"; revision: number; openedAt: string;
  triggers: { messageId: string; reason: string; triggeredAt: string; revision: number }[];
};
type Preview = { id: string; direction: "inbound" | "outbound"; type: string; text: string | null };
export type Conversation = {
  id: string; status: string; readVersion: number; unread: number; activity: string | null;
  contact: { id?: string; name: string | null; phone: string }; account: Account; latest: Preview | null;
  labels: Label[];
  assistance: Assistance | null;
};
export type Message = {
  id: string; direction: Preview["direction"]; type: string; text: string | null; timestamp: string;
  idempotencyKey: string | null; optimistic?: boolean;
  status: string; reply: Preview | null; replyId: string | null;
  attachments: Attachment[];
};
export type Attachment = {
  id: string; type: string; name: string | null; bytes: number | null;
  availability: "available" | "pending" | "unavailable"; mime: string | null;
  transcription: AttachmentTranscription | null;
};
export type AttachmentTranscription = {
  status: "pending" | "processing" | "completed" | "failed";
  text: string | null;
  language: string | null;
};
export type DeliveryUpdate = {
  conversationId: string; messageId: string; idempotencyKey: string | null; status: DeliveryStatus;
};
export type Filters = { search: string; account: string; unread: "" | "true" | "false"; label?: string };

function record(value: unknown) {
  if (!isRecord(value)) throw new ApiContractError();
  return value;
}

function string(value: unknown): string {
  if (typeof value !== "string") throw new ApiContractError();
  return value;
}

function optionalString(value: unknown): string | null {
  return value === null ? null : string(value);
}

function timestamp(value: unknown): string {
  const parsed = string(value);
  if (!Number.isFinite(Date.parse(parsed))) throw new ApiContractError();
  return parsed;
}

function bool(value: unknown): boolean {
  if (typeof value !== "boolean") throw new ApiContractError();
  return value;
}

function count(value: unknown): number {
  if (typeof value !== "number" || !Number.isSafeInteger(value) || value < 0) {
    throw new ApiContractError();
  }
  return value;
}

function array<T>(value: unknown, parse: (item: unknown) => T): T[] {
  if (!Array.isArray(value)) throw new ApiContractError();
  return value.map(parse);
}

export function isConversationId(value: string): boolean {
  return /^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/i.test(value);
}

export function isLabelId(value: string): boolean {
  return value === assistanceLabelId || isConversationId(value);
}

function label(value: unknown): Label {
  const data = record(value);
  const id = string(data.id);
  const color = labelColors.find((color) => color === data.color);
  const kind = data.kind;
  if (!color || (kind !== "custom" && kind !== "system")
    || (kind === "custom" ? !isConversationId(id) : id !== assistanceLabelId)) {
    throw new ApiContractError();
  }
  return { id, name: string(data.name), color, kind };
}

function assistance(value: unknown): Assistance {
  const data = record(value);
  const { status } = data;
  const revision = count(data.revision);
  if (!revision || (status !== "active" && status !== "resolved")) throw new ApiContractError();
  return {
    status, revision, openedAt: timestamp(data.opened_at),
    triggers: array(data.triggers, (entry) => {
      const trigger = record(entry);
      const messageId = string(trigger.message_id);
      if (!isConversationId(messageId)) throw new ApiContractError();
      return { messageId, reason: string(trigger.reason), triggeredAt: timestamp(trigger.created_at),
        revision: count(trigger.revision) };
    }),
  };
}

function preview(value: unknown): Preview {
  const data = record(value);
  const direction = data.direction;
  if (direction !== "inbound" && direction !== "outbound") throw new ApiContractError();
  return { id: string(data.id), direction, type: string(data.message_type), text: optionalString(data.preview) };
}

function conversation(value: unknown): Conversation {
  const data = record(value);
  const id = string(data.id);
  if (!isConversationId(id)) throw new ApiContractError();
  const contact = record(data.contact);
  return {
    id, status: string(data.status), readVersion: count(data.read_version),
    unread: count(data.unread_count), activity: data.last_message_at === null ? null : timestamp(data.last_message_at),
    latest: data.last_message === null ? null : preview(data.last_message),
    contact: {
      id: typeof contact.id === "string" && isConversationId(contact.id) ? contact.id : undefined,
      name: optionalString(contact.profile_name), phone: string(contact.phone_number),
    },
    account: account(data.whatsapp_account),
    labels: data.labels === undefined ? [] : array(data.labels, label),
    assistance: data.assistance == null ? null : assistance(data.assistance),
  };
}

function account(value: unknown): Account {
  const data = record(value);
  return {
    id: string(data.id), name: optionalString(data.display_name),
    phone: string(data.phone_number), active: bool(data.is_active),
    provider: data.provider === "meta" || data.provider === "gowa" ? data.provider : null,
  };
}

function transcription(value: unknown): AttachmentTranscription | null {
  if (value === null || value === undefined) return null;
  const data = record(value);
  const { status } = data;
  if (status !== "pending" && status !== "processing" && status !== "completed" && status !== "failed") {
    throw new ApiContractError();
  }
  return {
    status,
    text: optionalString(data.transcription_text),
    language: optionalString(data.detected_language),
  };
}

function message(value: unknown): Message {
  const data = record(value);
  return {
    ...preview({ ...data, preview: data.content }),
    idempotencyKey: optionalString(data.idempotency_key),
    timestamp: timestamp(data.message_timestamp), status: string(data.status),
    reply: data.reply_to === null ? null : preview(data.reply_to), replyId: optionalString(data.reply_to_id),
    attachments: array(data.attachments, (entry) => {
      const attachment = record(entry);
      const id = string(attachment.id);
      const state = attachment.availability;
      if (!isConversationId(id) || (state !== undefined && state !== "pending"
        && state !== "available" && state !== "unavailable")) throw new ApiContractError();
      return {
        id, type: string(attachment.media_type), name: optionalString(attachment.filename),
        mime: optionalString(attachment.mime_type), bytes: attachment.file_size === null ? null : count(attachment.file_size),
        availability: state ?? "unavailable",
        transcription: transcription(attachment.transcription),
      };
    }),
  };
}

function page<T>(value: unknown, parse: (item: unknown) => T): Page<T> {
  const data = record(value);
  const next = optionalString(data.next_cursor);
  if (bool(data.has_more) !== Boolean(next)) throw new ApiContractError();
  return { items: array(data.items, parse), next };
}

export function listConversations(filters: Filters, cursor: string | null, signal: AbortSignal) {
  const params = new URLSearchParams();
  if (filters.search) params.set("search", filters.search);
  if (filters.account) params.set("account_id", filters.account);
  if (filters.unread) params.set("unread", filters.unread);
  if (filters.label) params.set("label_id", filters.label);
  if (cursor) params.set("cursor", cursor);
  return requestJson(`${root}?${params}`, (value) => page(value, conversation), { signal });
}

export function listAccounts(signal: AbortSignal) {
  return requestJson("/api/v1/whatsapp/accounts", (value) => array(value, account), { signal });
}

export function listLabels(accountId: string, signal: AbortSignal) {
  const query = accountId ? `?${new URLSearchParams({ account_id: accountId })}` : "";
  return requestJson(`/api/v1/labels${query}`, (value) => array(value, (entry): CatalogLabel => ({
    ...label(entry), customerCount: count(record(entry).customer_count),
  })), { signal });
}

export function createLabel(fields: LabelFields, signal: AbortSignal) {
  return requestJson("/api/v1/labels", label, { method: "POST", body: fields, signal });
}

export function updateLabel(id: string, fields: Partial<LabelFields>, signal: AbortSignal) {
  if (!isConversationId(id)) throw new ApiContractError();
  return requestJson(`/api/v1/labels/${id}`, label, { method: "PATCH", body: fields, signal });
}

export function deleteLabel(id: string, signal: AbortSignal) {
  if (!isConversationId(id)) throw new ApiContractError();
  return requestNoContent(`/api/v1/labels/${id}`, undefined, signal, "DELETE");
}

export function setContactLabel(contactId: string, labelId: string, assigned: boolean, signal: AbortSignal) {
  if (!isConversationId(contactId) || !isConversationId(labelId)) throw new ApiContractError();
  return requestNoContent(
    `/api/v1/contacts/${contactId}/labels/${labelId}`, undefined, signal, assigned ? "PUT" : "DELETE",
  );
}

export function resolveAssistance(id: string, revision: number, signal: AbortSignal) {
  return requestJson(`${root}/${id}/assistance/resolve`, assistance, {
    method: "POST", body: { revision }, signal,
  });
}

export function getConversation(id: string, signal: AbortSignal) {
  return requestJson(`${root}/${id}`, conversation, { signal });
}

export function listMessages(id: string, cursor: string | null, signal: AbortSignal) {
  const query = cursor ? `?${new URLSearchParams({ cursor })}` : "";
  return requestJson(`${root}/${id}/messages${query}`, (value) => page(value, message), { signal });
}

export function markRead(id: string, version: number, signal: AbortSignal) {
  return requestNoContent(`${root}/${id}/read`, { read_version: version }, signal);
}

export function sendText(
  id: string, key: string, text: string, resourceItemIds: string[], signal: AbortSignal, expectedReadVersion?: number,
): Promise<Message> {
  return requestJson(`${root}/${id}/messages`, outgoingResponse(id, key, "text", text, []),
    { method: "POST", body: { content: text, resource_item_ids: resourceItemIds, expected_read_version: expectedReadVersion },
      idempotencyKey: key, acceptedStatus: 502, signal });
}

export function attachmentUrl(id: string, download = false): string {
  return `${root}/attachments/${id}/content${download ? "?download=true" : ""}`;
}

export function mediaPlaceholder(key: string, { file, kind }: MediaDraft): Attachment {
  return {
    id: key, type: kind, name: file.name, bytes: file.size, mime: file.type,
    availability: "pending", transcription: null,
  };
}

export function resourcePlaceholder(key: string, item: ResourceMedia): Attachment {
  return {
    id: key, type: item.kind === "photo" ? "image" : item.kind,
    name: item.filename, bytes: item.size_bytes, mime: item.mime_type,
    availability: "pending", transcription: null,
  };
}

export function sendSavedMedia(
  id: string, key: string, item: ResourceMedia, signal: AbortSignal, expectedReadVersion?: number,
): Promise<Message> {
  const attachment = resourcePlaceholder(key, item);
  return requestJson(`${root}/${id}/messages/resource`, outgoingResponse(id, key, attachment.type, "", [attachment]),
    { method: "POST", body: { item_id: item.id, expected_read_version: expectedReadVersion },
      idempotencyKey: key, acceptedStatus: 502, signal });
}

export function sendMedia(
  id: string, key: string, media: MediaDraft, caption: string, signal: AbortSignal,
  onProgress: (progress: number) => void,
) {
  const body = new FormData();
  body.append("file", media.file);
  if (caption) body.append("caption", caption);
  if (media.voice) body.append("voice", "true");
  return uploadMultipart(`${root}/${id}/messages/media`, body, key, signal, onProgress,
    outgoingResponse(id, key, media.kind, caption, [mediaPlaceholder(key, media)]));
}

function outgoingResponse(id: string, key: string, type: string, text: string, attachments: Attachment[]) {
  return (value: unknown): Message => {
    const data = record(value);
    const status = string(data.status);
    if (data.conversation_id !== id || data.idempotency_key !== key
      || !deliveryStatuses.some((item) => item === status)) {
      throw new ApiContractError();
    }
    return {
      id: string(data.id), idempotencyKey: key, timestamp: timestamp(data.message_timestamp), status,
      direction: "outbound", type, text, reply: null, replyId: null, attachments,
    };
  };
}
