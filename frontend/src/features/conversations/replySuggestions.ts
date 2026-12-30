import { ApiContractError, isRecord, requestJson } from "../../lib/api";
import { isId, type ResourceMedia } from "../resources/api";
import { loadRecommendationItems, requireCurrentSource, type RecommendationSource } from "./recommendations";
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

export async function loadReplySuggestion(
  conversationId: string, source: RecommendationSource, signal: AbortSignal,
) {
  await requireCurrentSource(conversationId, source, signal);
  const { text, needsHelp, ids } = await requestJson(
    `/api/v1/conversations/${conversationId}/messages/${source.messageId}/reply-suggestion`,
    parseSuggestion, { method: "POST", signal },
  );
  const groups = await Promise.all(ids.map((id) => loadRecommendationItems(conversationId, id, 0, signal)));
  await requireCurrentSource(conversationId, source, signal);
  const available = groups.filter((items) => items.length > 0);
  return { text, needsHelp, groups: available, unavailable: available.length !== ids.length };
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
