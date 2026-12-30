import { ApiContractError, isRecord, requestJson, requestNoContent } from "../../lib/api";
import { isId, loadPickerItems, type PickerItem } from "../resources/api";
import { getConversation, type Message } from "./api";

const intents = ["resource_request", "vehicle_comparison", "ambiguous", "human_assistance", "other"] as const;

export class NewCustomerMessage extends Error {}

export type RecommendationSource = { messageId: string; readVersion: number; generation?: string };

export function latestRecommendationMessage(messages: readonly Message[]) {
  let message: Message | undefined;
  for (let index = messages.length - 1; index >= 0; index -= 1) {
    if (messages[index].direction === "inbound") {
      message = messages[index];
      break;
    }
  }
  if (!message || !isId(message.id)) return;
  if (message.type !== "audio") return message.text?.trim() ? { id: message.id, text: message.text } : undefined;
  const transcript = message.attachments.find((item) => item.transcription?.status === "completed")?.transcription;
  if (transcript?.text?.trim()) return { id: message.id, text: transcript.text };
}

function parseRecommendation(value: unknown, headers: Headers) {
  if (!isRecord(value) || Object.keys(value).length !== 4 ||
    !intents.some((intent) => intent === value.intent) ||
    (value.vehicle_id !== null && !isId(value.vehicle_id)) ||
    !Array.isArray(value.recommended_resource_ids) || value.recommended_resource_ids.length > 5 ||
    typeof value.human_assistance_required !== "boolean") throw new ApiContractError();
  const ids = value.recommended_resource_ids as unknown[];
  if (!ids.every(isId) || new Set(ids).size !== ids.length) throw new ApiContractError();
  const trackingId = headers.get("X-Recommendation-Id");
  return { ids, needsHelp: value.human_assistance_required, reviewId: isId(trackingId) ? trackingId : undefined };
}

export async function requireCurrentSource(conversationId: string, source: RecommendationSource, signal: AbortSignal) {
  const details = await getConversation(conversationId, signal);
  if (details.readVersion !== source.readVersion) throw new NewCustomerMessage();
}

export async function loadRecommendationItems(
  conversationId: string, resourceId: string, offset: number, signal: AbortSignal,
): Promise<PickerItem[]> {
  const items = await loadPickerItems({ conversation_id: conversationId, resource_id: resourceId }, offset, signal);
  if (items.some(({ resource }) => resource.id !== resourceId || resource.archived)) throw new ApiContractError();
  return items;
}

export async function loadRecommendations(conversationId: string, source: RecommendationSource, signal: AbortSignal) {
  await requireCurrentSource(conversationId, source, signal);
  const { ids, needsHelp, reviewId } = await requestJson(
    `/api/v1/conversations/${conversationId}/messages/${source.messageId}/resource-recommendations`,
    parseRecommendation, { method: "POST", signal },
  );
  const groups = await Promise.all(ids.map((id) => loadRecommendationItems(conversationId, id, 0, signal)));
  await requireCurrentSource(conversationId, source, signal);
  return { groups: groups.filter((items) => items.length > 0), needsHelp, reviewId };
}

export async function recordRecommendationFeedback(reviewId: string, resourceIds: readonly string[]) {
  const path = `/api/v1/conversations/recommendation-feedback/${reviewId}` as const;
  const selected = [...new Set(resourceIds)];
  if (!selected.length) return requestNoContent(path, { action: "dismiss" });
  for (let offset = 0; offset < selected.length; offset += 50) {
    await requestNoContent(path, { action: "select", selected_resource_ids: selected.slice(offset, offset + 50) });
  }
}
