import { ApiContractError, isRecord, requestJson, requestNoContent } from "../../lib/api";

type CheckState = "ok" | "warning" | "critical" | "unavailable" | "disabled";
export type Disposition = "provider_checked" | "unresolved_do_not_resend";
type Send = {
  message_id: string;
  conversation_id: string;
  created_at: string;
  status: "pending" | "sent";
  disposition: Disposition | null;
};
type Check = { name: string; state: CheckState; detail: string };
export type OperationsStatus = {
  checks: Check[];
  sends: Send[];
  has_more_sends: boolean;
  recovery_hold: boolean;
  unknown_unreviewed: number;
};

const endpoint = "/api/v1/operations";

function decode(value: unknown): OperationsStatus {
  if (!isRecord(value) || !Array.isArray(value.checks) || !Array.isArray(value.sends)
    || typeof value.has_more_sends !== "boolean" || typeof value.recovery_hold !== "boolean"
    || typeof value.unknown_unreviewed !== "number") throw new ApiContractError();
  const checks = value.checks.map((item: unknown): Check => {
    if (!isRecord(item) || typeof item.name !== "string" || typeof item.detail !== "string"
      || (item.state !== "ok" && item.state !== "warning" && item.state !== "unavailable"
      && item.state !== "disabled" && item.state !== "critical")) throw new ApiContractError();
    return { name: item.name, state: item.state, detail: item.detail };
  });
  const sends = value.sends.map((item: unknown): Send => {
    if (!isRecord(item) || typeof item.message_id !== "string" || typeof item.conversation_id !== "string"
      || typeof item.created_at !== "string" || !Number.isFinite(Date.parse(item.created_at))
      || (item.status !== "pending" && item.status !== "sent")
      || (item.disposition !== null && item.disposition !== "provider_checked"
      && item.disposition !== "unresolved_do_not_resend")) throw new ApiContractError();
    return {
      message_id: item.message_id, conversation_id: item.conversation_id,
      created_at: item.created_at, status: item.status, disposition: item.disposition,
    };
  });
  return {
    checks, sends, recovery_hold: value.recovery_hold,
    unknown_unreviewed: value.unknown_unreviewed, has_more_sends: value.has_more_sends,
  };
}

export function readOperations(page: number, signal: AbortSignal) {
  return requestJson(`${endpoint}?page=${page}`, decode, { signal });
}

export function reviewSend(id: string, disposition: Disposition) {
  return requestNoContent(`${endpoint}/sends/${encodeURIComponent(id)}/review`, { disposition }, undefined, "PUT");
}

export function approveRecovery() {
  return requestNoContent(`${endpoint}/recovery/approve`, { confirmation: "RECONCILED" });
}
