import { ApiContractError, isRecord, requestJson } from "../../lib/api";
import { isId, type ResourceMedia } from "../resources/api";
import { loadRecommendationItems, NewCustomerMessage, requireCurrentSource, type RecommendationSource } from "./recommendations";
import type { MediaSendResult, TextDraft } from "./useOutbox";

const replyLimit = 4096;
export const attachmentLimit = 10;

export function canSendReplyText(text: string) {
  return Boolean(text.trim()) && !text.includes("\0") && Array.from(text).length <= replyLimit;
}

function parseSuggestion(value: unknown) {
  if (!isRecord(value) || Object.keys(value).length !== 3 ||
    (value.suggested_reply !== null &&
      (typeof value.suggested_reply !== "string" || !canSendReplyText(value.suggested_reply))) ||
    typeof value.human_assistance_required !== "boolean" ||
    !Array.isArray(value.supporting_resource_ids) || value.supporting_resource_ids.length > 5) {
    throw new ApiContractError();
  }
  const ids: unknown[] = value.supporting_resource_ids;
  if (!ids.every(isId) || new Set(ids).size !== ids.length) throw new ApiContractError();
  return { text: value.suggested_reply, needsHelp: value.human_assistance_required, ids };
}

const preparationStates = ["idle", "queued", "waiting_transcription", "processing", "ready", "failed"] as const;

export function getPreparedReply(conversationId: string, signal: AbortSignal) {
  return requestJson(`/api/v1/conversations/${conversationId}/prepared-reply`, (value) => {
    if (!isRecord(value)) throw new ApiContractError();
    const status = preparationStates.find((entry) => entry === value.status);
    if (!status) throw new ApiContractError();
    if (status === "idle") return { status };
    const { generation, read_version: version, message_id: id } = value;
    if (typeof generation !== "string" || !/^[1-9]\d*$/.test(generation)
      || typeof version !== "number" || !Number.isSafeInteger(version) || version < 0
      || (id !== null && !isId(id))) throw new ApiContractError();
    const suggestion = status === "ready" ? parseSuggestion(value.suggestion) : undefined;
    if (suggestion?.text && !id) throw new ApiContractError();
    return { status, suggestion, source: id ? { messageId: id, readVersion: version, generation } : undefined };
  }, { signal });
}

export type PreparedReply = Awaited<ReturnType<typeof getPreparedReply>>;

export async function requirePreparedSource(
  conversationId: string, source: RecommendationSource, signal: AbortSignal,
) {
  const current = await getPreparedReply(conversationId, signal);
  if (current.status !== "ready" || current.source?.generation !== source.generation
    || current.source?.readVersion !== source.readVersion
    || current.source?.messageId !== source.messageId) throw new NewCustomerMessage();
}

export async function loadReplyResources(
  conversationId: string, suggestion: ReturnType<typeof parseSuggestion>, signal: AbortSignal,
) {
  const { text, needsHelp, ids } = suggestion;
  const groups = await Promise.all(ids.map((id) => loadRecommendationItems(conversationId, id, 0, signal)));
  const available = groups.filter((items) => items.length > 0);
  return { text, needsHelp, groups: available, unavailable: available.length !== ids.length };
}

export async function loadReplySuggestion(
  conversationId: string, source: RecommendationSource, signal: AbortSignal,
) {
  await requireCurrentSource(conversationId, source, signal);
  const suggestion = await requestJson(
    `/api/v1/conversations/${conversationId}/messages/${source.messageId}/reply-suggestion`,
    parseSuggestion, { method: "POST", signal },
  );
  const result = await loadReplyResources(conversationId, suggestion, signal);
  await requireCurrentSource(conversationId, source, signal);
  return result;
}

type ApprovedStep = { resource: ResourceMedia } | { draft: TextDraft };

export async function dispatchApprovedReply(
  draft: TextDraft, attachments: readonly ResourceMedia[],
  checkCurrent: () => Promise<void>,
  sendStep: (step: ApprovedStep, index: number) => Promise<MediaSendResult>,
) {
  for (const [index, resource] of attachments.entries()) {
    await checkCurrent();
    if (await sendStep({ resource }, index) !== "accepted") return "attachment-stopped";
  }
  await checkCurrent();
  return await sendStep({ draft }, attachments.length);
}
