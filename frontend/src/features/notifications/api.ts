import { ApiContractError, isRecord, requestJson, requestNoContent } from "../../lib/api";
import { isConversationId } from "../conversations/api";

export const notificationLabels = {
  assistance: "Assistance humaine",
  callback_due: "Rappel téléphonique à échéance",
  follow_up_due: "Relance à échéance",
  overdue_action: "Action commerciale en retard",
  document_verification: "Document à vérifier",
} as const;

function record(value: unknown) {
  if (!isRecord(value)) throw new ApiContractError();
  return value;
}

function string(value: unknown) {
  if (typeof value !== "string") throw new ApiContractError();
  return value;
}

function nullableString(value: unknown) {
  return value === null ? null : string(value);
}

function date(value: unknown) {
  const timestamp = string(value);
  if (!Number.isFinite(Date.parse(timestamp))) throw new ApiContractError();
  return timestamp;
}

function unread(value: unknown) {
  const count = record(value).unread;
  if (typeof count !== "number" || !Number.isSafeInteger(count) || count < 0) throw new ApiContractError();
  return count;
}

function notification(value: unknown) {
  const row = record(value);
  const id = string(row.id), conversation = string(row.conversation_id);
  const kind = string(row.kind);
  const control = row.control, state = row.state, callStatus = row.call_status;
  if (!isConversationId(id) || !isConversationId(conversation) || !Object.hasOwn(notificationLabels, kind)
      || (control !== "assistance" && control !== "fiche_sales_record")
      || (state !== "active" && state !== "checking" && state !== "inactive")
      || (callStatus !== null && callStatus !== "allowed" && callStatus !== "refused" && callStatus !== "unknown")) {
    throw new ApiContractError();
  }
  if (row.read_at !== null) date(row.read_at);
  return {
    id, kind: kind as keyof typeof notificationLabels, conversation,
    recordId: string(row.record_id), control, state,
    callStatus: callStatus as "allowed" | "refused" | "unknown" | null,
    title: nullableString(row.title), customer: string(row.customer), account: string(row.account),
    publishedAt: date(row.published_at),
    dueAt: row.due_at === null ? null : date(row.due_at), read: row.read_at !== null,
  };
}

export type NotificationItem = ReturnType<typeof notification>;

export function loadUnread(signal: AbortSignal) {
  return requestJson("/api/v1/notifications/unread", unread, { signal });
}

export function loadNotifications(unreadOnly: boolean, cursor: string | null, signal: AbortSignal) {
  const query = new URLSearchParams({ unread_only: String(unreadOnly) });
  if (cursor) query.set("cursor", cursor);
  return requestJson(`/api/v1/notifications?${query}`, (value) => {
    const row = record(value);
    if (!Array.isArray(row.items)) throw new ApiContractError();
    return { items: row.items.map(notification), next: nullableString(row.next_cursor), context: { unread: unread(row) } };
  }, { signal });
}

export function markNotification(id: string, read: boolean, signal: AbortSignal) {
  return requestNoContent(`/api/v1/notifications/${id}`, { read }, signal, "PATCH");
}

export function markAllNotifications(signal: AbortSignal) {
  return requestNoContent("/api/v1/notifications/read-all", undefined, signal);
}
