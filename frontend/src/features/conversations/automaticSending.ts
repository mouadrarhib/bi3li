import { ApiContractError, isRecord, requestJson } from "../../lib/api";

const path = "/api/v1/account/automatic-sending";

function decode(value: unknown) {
  if (!isRecord(value) || typeof value.enabled !== "boolean"
    || typeof value.test_recipient_configured !== "boolean" || !Array.isArray(value.activity)) {
    throw new ApiContractError();
  }
  return {
    enabled: value.enabled,
    configured: value.test_recipient_configured,
    activity: value.activity.map((entry: unknown) => {
      if (!isRecord(entry) || typeof entry.id !== "string" || typeof entry.outcome !== "string"
        || typeof entry.created_at !== "string" || !Number.isFinite(Date.parse(entry.created_at))
        || (entry.conversation_id !== null && typeof entry.conversation_id !== "string")
        || (entry.delivery_status !== null && typeof entry.delivery_status !== "string")) {
        throw new ApiContractError();
      }
      return {
        id: entry.id, outcome: entry.outcome, createdAt: entry.created_at,
        conversationId: entry.conversation_id, deliveryStatus: entry.delivery_status,
      };
    }),
  };
}

export function loadAutomaticSending(signal: AbortSignal) {
  return requestJson(path, decode, { signal });
}

export function setAutomaticSending(enabled: boolean, signal: AbortSignal) {
  return requestJson(path, decode, { method: "PATCH", body: { enabled }, signal });
}

export function stopAutomaticSending(signal: AbortSignal) {
  return requestJson(`${path}/stop`, decode, { method: "POST", signal });
}
