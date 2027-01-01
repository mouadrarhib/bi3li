import { ApiContractError, isRecord, requestJson, requestNoContent } from "../../lib/api";

const path = "/api/v1/administration/ai";

function record(value: unknown) {
  if (!isRecord(value)) throw new ApiContractError();
  return value;
}

function integer(value: unknown) {
  if (typeof value !== "number" || !Number.isSafeInteger(value) || value < 0) throw new ApiContractError();
  return value;
}

function text(value: unknown) {
  if (typeof value !== "string") throw new ApiContractError();
  return value;
}

function flag(value: unknown) {
  if (typeof value !== "boolean") throw new ApiContractError();
  return value;
}

function array<T>(value: unknown, decode: (item: unknown) => T): T[] {
  if (!Array.isArray(value)) throw new ApiContractError();
  return value.map(decode);
}

const nullableInteger = (value: unknown) => value === null ? null : integer(value);

function budget(value: unknown) {
  const data = record(value);
  if (data.alert !== null && data.alert !== 70 && data.alert !== 90 && data.alert !== 100) {
    throw new ApiContractError();
  }
  return {
    limit: nullableInteger(data.limit), booked: integer(data.booked),
    remaining: nullableInteger(data.remaining), alert: data.alert,
  };
}

function usage(value: unknown) {
  const data = record(value);
  return {
    estimated: integer(data.estimated), booked: integer(data.planned_or_booked),
    attempts: integer(data.attempts), unknown: integer(data.unknown_usage),
    incomplete: integer(data.incomplete_cost), input: integer(data.prompt_tokens),
    output: integer(data.completion_tokens),
  };
}

function bucket(value: unknown) {
  return { label: text(record(value).label), ...usage(value) };
}

function decode(value: unknown) {
  const data = record(value);
  const price = data.price === null ? null : record(data.price);
  return {
    enabled: flag(data.enabled), providerEnabled: flag(data.provider_enabled),
    model: data.provider_model === null ? null : text(data.provider_model),
    price: price === null ? null : {
      id: integer(price.id), cached: integer(price.cached_input),
      uncached: integer(price.uncached_input), output: integer(price.output),
      createdAt: text(price.created_at),
    },
    total: usage(data.total), dailyBudget: budget(data.daily_budget), monthlyBudget: budget(data.monthly_budget),
    accounts: array(data.accounts, (value) => {
      const user = record(value);
      return {
        id: text(user.id), name: text(user.name), email: text(user.email), paused: flag(user.paused),
        daily: budget(user.daily), monthly: budget(user.monthly), estimated: integer(user.estimated),
      };
    }),
    features: array(data.features, bucket), daily: array(data.daily, bucket), monthly: array(data.monthly, bucket),
    outcomes: Object.entries(record(data.outcomes)).map(([name, count]) => ({ name, count: integer(count) })),
    extractionIncidents: array(data.extraction_incidents ?? [], (value) => {
      const incident = record(value);
      return {
        occurredAt: text(incident.occurred_at), conversationId: text(incident.conversation_id),
        messageId: text(incident.message_id), outcome: text(incident.outcome),
        issueCodes: array(incident.issue_codes, text),
      };
    }),
    latency: nullableInteger(data.mean_latency_ms),
  };
}

export type Snapshot = ReturnType<typeof decode>;
export type Budget = ReturnType<typeof budget>;
export type Bucket = ReturnType<typeof bucket>;
export type Limits = { daily_limit: number | null; monthly_limit: number | null };

export const getAdministration = (signal: AbortSignal) => requestJson(path, decode, { signal });
export const saveGlobal = (body: Limits & { enabled: boolean }) =>
  requestNoContent(`${path}/policy`, body, undefined, "PUT");
export const saveAccount = (id: string, body: Limits & { paused: boolean }) =>
  requestNoContent(`${path}/accounts/${encodeURIComponent(id)}`, body, undefined, "PUT");
export const publishPrice = (body: { model: string; cached_input: number; uncached_input: number; output: number }) =>
  requestJson(`${path}/prices`, (value) => integer(record(value).id), { method: "POST", body });
