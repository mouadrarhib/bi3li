import { ApiContractError, requestJson } from "../../lib/api";
import { maskedAccountNumber } from "../../lib/whatsappAccount";
import { actionControls } from "../conversations/actionTarget";
import { isConversationId } from "../conversations/api";
import { count, date, list, nullableString, record, stages, string } from "./api";

export const periods = {
  today: "Aujourd’hui", yesterday: "Hier", last_7_days: "7 derniers jours",
  last_30_days: "30 derniers jours", custom: "Période personnalisée",
} as const;
export const activityMetrics = {
  new_customers: "Nouveaux clients", active_conversations: "Conversations actives",
} as const;
export const currentMetrics = {
  unread_messages: "Messages non lus", unread_conversations: "Conversations non lues",
  assistance_customers: "Clients en attente d’assistance", assistance_conversations: "Conversations avec assistance",
  pending_quotations: "Devis en attente",
} as const;
export const dimensions = {
  outcomes: { won: "Ventes enregistrées", lost: "Ventes perdues" },
  documents: { requested: "Documents à recevoir", received: "Documents à vérifier" },
  payment_methods: {
    cash: "Comptant", financing: "Financement", leasing: "Leasing", other: "Autre",
    mixed: "Mixte", unspecified: "Non renseigné",
  },
  sales_stages: {
    new: stages.new, qualified: stages.qualified, test_drive: stages.test_drive,
    proposal: stages.proposal, negotiation: stages.negotiation, unassigned: stages.unassigned,
  },
} as const;
export type Metric = keyof typeof activityMetrics | keyof typeof currentMetrics | keyof typeof dimensions | "vehicle_interests";

export function calendarDay(value: string) {
  return /^\d{4}-\d{2}-\d{2}$/.test(value) && Number.isFinite(Date.parse(value)) &&
    new Date(value).toISOString().slice(0, 10) === value;
}

function numbers<K extends string>(value: unknown, keys: Record<K, string>) {
  const data = record(value);
  return Object.fromEntries(Object.keys(keys).map((key) => [key, count(data[key])])) as Record<K, number>;
}

function summary(value: unknown) {
  const row = record(value);
  const window = record(row.window);
  const start = string(window.start_date), end = string(window.end_date);
  if (!calendarDay(start) || !calendarDay(end)) throw new ApiContractError();
  const activity = record(row.activity), current = record(row.current);
  return {
    start, end,
    activity: numbers(activity, activityMetrics),
    current: numbers(current, currentMetrics),
    outcomes: numbers(activity.outcomes, dimensions.outcomes),
    documents: numbers(current.documents, dimensions.documents),
    paymentMethods: numbers(current.payment_methods, dimensions.payment_methods),
    salesStages: numbers(current.sales_stages, dimensions.sales_stages),
    vehicles: list(current.vehicle_interests, (value) => {
      const item = record(value);
      return { bucket: string(item.bucket), label: nullableString(item.label), count: count(item.count) };
    }),
  };
}

function drilldownItem(value: unknown) {
  const row = record(value);
  const customer = record(row.customer);
  const account = row.account === null ? null : record(row.account);
  const conversation = nullableString(row.conversation_id);
  if (conversation && !isConversationId(conversation)) throw new ApiContractError();
  const control = actionControls.find((item) => item === row.control);
  const recordId = nullableString(row.record_id);
  if (row.control !== null && (!control || !recordId || !conversation)) throw new ApiContractError();
  const params = control && recordId ? `?${new URLSearchParams({ action: control, record: recordId })}` : "";
  return {
    id: string(row.id), path: conversation ? `/conversations/${conversation}${params}` : null,
    customer: nullableString(customer.profile_name)?.trim() || string(customer.phone_number),
    account: account && (maskedAccountNumber(string(account.phone_number)) ?? "Compte WhatsApp"),
    label: nullableString(row.label), date: row.recorded_at === null ? null : date(row.recorded_at),
    count: count(row.count),
  };
}

export function loadSummary(scope: string, signal: AbortSignal) {
  return requestJson(`/api/v1/commercial/summary?${scope}`, summary, { signal });
}

export function loadDrilldown(metric: Metric, scope: string, cursor: string | null, signal: AbortSignal) {
  const params = new URLSearchParams(scope);
  if (cursor) params.set("cursor", cursor);
  return requestJson(`/api/v1/commercial/summary/${metric}?${params}`, (value) => {
    const row = record(value);
    if (row.metric !== metric || row.bucket !== params.get("bucket")) throw new ApiContractError();
    return {
      items: list(row.items, drilldownItem), next: nullableString(row.next_cursor),
      context: { total: count(row.total) },
    };
  }, { signal });
}
