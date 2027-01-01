import { ApiContractError, isRecord, requestJson } from "../../lib/api";

export type BatchMode = "draft" | "send";
const path = "/api/v1/account/reply-batches";

function conversation(value: unknown) {
  if (!isRecord(value) || typeof value.conversation_id !== "string" || typeof value.name !== "string"
    || typeof value.provider !== "string" || typeof value.status !== "string"
    || (value.reason !== null && typeof value.reason !== "string")) throw new ApiContractError();
  return { id: value.conversation_id, name: value.name, provider: value.provider,
    status: value.status, reason: value.reason };
}

function decode(value: unknown) {
  if (!isRecord(value) || typeof value.id !== "string" || (value.mode !== "draft" && value.mode !== "send")
    || typeof value.status !== "string" || typeof value.estimated_cost !== "number"
    || typeof value.truncated !== "boolean" || (value.reason !== null && typeof value.reason !== "string")
    || (value.next_cursor != null && typeof value.next_cursor !== "string")
    || !Array.isArray(value.conversations)) throw new ApiContractError();
  const mode: BatchMode = value.mode;
  return { id: value.id, mode, status: value.status, estimatedCost: value.estimated_cost,
    nextCursor: typeof value.next_cursor === "string" ? value.next_cursor : null,
    reason: value.reason, conversations: value.conversations.map(conversation) };
}

export type Batch = ReturnType<typeof decode>;

export function loadLatestBatch(signal: AbortSignal) {
  return requestJson(`${path}/latest`, (value) => value === null ? null : decode(value), { signal });
}

export function previewBatch(mode: BatchMode, signal: AbortSignal, cursor?: string) {
  return requestJson(`${path}/preview`, decode, { method: "POST", body: { mode, cursor }, signal });
}

export function approveBatch(batch: Batch, signal: AbortSignal) {
  return requestJson(`${path}/${batch.id}/approve`, decode, {
    method: "POST", body: { mode: batch.mode, authorized: true }, signal,
  });
}

export function cancelBatch(batch: Batch, signal: AbortSignal) {
  return requestJson(`${path}/${batch.id}/cancel`, decode, { method: "POST", signal });
}
