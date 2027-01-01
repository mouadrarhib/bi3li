import { ApiContractError, isRecord, requestJson, requestNoContent } from "../../lib/api";

const path = "/api/v1/account/automatic-sending";

export function loadProductionSending(signal: AbortSignal) {
  return requestJson(`${path}/production`, (value) => {
    if (!isRecord(value) || !Array.isArray(value.accounts) || typeof value.recovery_hold !== "boolean"
      || (value.ai_blocker !== null && typeof value.ai_blocker !== "string")) {
      throw new ApiContractError();
    }
    const accounts = value.accounts.map((account: unknown) => {
      if (!isRecord(account) || typeof account.id !== "string" || typeof account.phone_number !== "string"
        || typeof account.binding_verified !== "boolean" || typeof account.outbound_enabled !== "boolean"
        || typeof account.production_configured !== "boolean" || typeof account.authorized !== "boolean") {
        throw new ApiContractError();
      }
      return {
        id: account.id, phone: account.phone_number, bindingVerified: account.binding_verified,
        outboundEnabled: account.outbound_enabled, configured: account.production_configured,
        authorized: account.authorized,
      };
    });
    return { accounts, aiBlocker: value.ai_blocker, recoveryHold: value.recovery_hold };
  }, { signal });
}

export function setProductionSending(accountId: string, enabled: boolean, signal: AbortSignal) {
  return requestNoContent(`${path}/production/${encodeURIComponent(accountId)}`, {
    enabled, confirm: enabled,
  }, signal, "PATCH");
}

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

export function loadAutomaticSendingTargets(signal: AbortSignal) {
  return requestJson(`${path}/targets`, (value) => {
    if (!isRecord(value) || typeof value.meta !== "boolean" || !Array.isArray(value.gowa)
      || (value.active_account_id !== null && typeof value.active_account_id !== "string")) {
      throw new ApiContractError();
    }
    const gowa = value.gowa.map((target: unknown) => {
      if (!isRecord(target) || typeof target.id !== "string" || typeof target.label !== "string") {
        throw new ApiContractError();
      }
      return { id: target.id, phone: typeof target.phone_number === "string" ? target.phone_number : null };
    });
    return {
      meta: value.meta, active: value.active_account_id, gowa,
      metaPhone: typeof value.meta_phone_number === "string" ? value.meta_phone_number : null,
    };
  }, { signal });
}

function targetQuery(accountId?: string) {
  return accountId ? `?${new URLSearchParams({ account_id: accountId })}` : "?meta=true";
}

export function loadAutomaticSending(signal: AbortSignal, accountId?: string) {
  return requestJson(`${path}${targetQuery(accountId)}`, decode, { signal });
}

export function setAutomaticSending(enabled: boolean, signal: AbortSignal, accountId?: string) {
  return requestJson(`${path}${targetQuery(accountId)}`, decode, { method: "PATCH", body: { enabled }, signal });
}

export function stopAutomaticSending(signal: AbortSignal) {
  return requestJson(`${path}/stop`, decode, { method: "POST", signal });
}
