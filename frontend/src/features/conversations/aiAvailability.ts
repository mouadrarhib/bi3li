import { ApiContractError, isRecord, requestJson } from "../../lib/api";

export const AI_UNAVAILABLE = "L’assistance IA est temporairement indisponible.";

export function getAIAvailability(signal: AbortSignal): Promise<boolean> {
  return requestJson("/api/v1/ai/availability", (value) => {
    if (!isRecord(value) || typeof value.available !== "boolean") throw new ApiContractError();
    return value.available;
  }, { signal });
}
