import { ApiContractError, isRecord, requestJson } from "../../lib/api";
import { maskedAccountNumber } from "../../lib/whatsappAccount";
import { actionControls } from "../conversations/actionTarget";
import { isConversationId } from "../conversations/api";

export const priorities = {
  overdue: "En retard", today: "Aujourd’hui", undated: "Sans échéance", upcoming: "À venir",
} as const;
export const stages = {
  new: "Nouveau", qualified: "Qualifié", test_drive: "Essai", proposal: "Proposition",
  negotiation: "Négociation", won: "Gagné", lost: "Perdu", unassigned: "Non renseigné",
} as const;
export const actionTypes = {
  assistance: "Assistance humaine", callback: "Rappel téléphonique", follow_up: "Suivi commercial",
  await_information: "Information demandée", quotation_request: "Demande de devis",
  quotation: "Préparation de devis", document_receipt: "Document à recevoir",
  document_verification: "Document à vérifier",
} as const;
export const priorityKeys = Object.keys(priorities) as (keyof typeof priorities)[];

export function record(value: unknown) {
  if (!isRecord(value)) throw new ApiContractError();
  return value;
}

export function string(value: unknown) {
  if (typeof value !== "string") throw new ApiContractError();
  return value;
}

export function nullableString(value: unknown) {
  return value === null ? null : string(value);
}

export function list<T>(value: unknown, decode: (row: unknown) => T) {
  if (!Array.isArray(value)) throw new ApiContractError();
  return value.map(decode);
}

export function date(value: unknown) {
  const text = string(value);
  if (!Number.isFinite(Date.parse(text))) throw new ApiContractError();
  return text;
}

export function count(value: unknown) {
  if (typeof value !== "number" || !Number.isSafeInteger(value) || value < 0) throw new ApiContractError();
  return value;
}

function key<T extends object>(value: unknown, labels: T) {
  const name = string(value);
  if (!Object.hasOwn(labels, name)) throw new ApiContractError();
  return name as keyof T;
}

function action(value: unknown) {
  const row = record(value);
  const id = string(row.conversation_id);
  const customer = record(row.customer);
  const account = record(row.account);
  const nav = record(row.navigation);
  const control = actionControls.find((value) => value === nav.control);
  if (!control || !isConversationId(id) || nav.path !== `/conversations/${id}`) throw new ApiContractError();
  const project = row.project === null ? null : record(row.project);
  const permission = row.callback_permission === null ? null : record(row.callback_permission);
  const blocked = permission?.reason;
  if (permission && (typeof permission.blocked !== "boolean" ||
    (permission.blocked ? blocked !== "permission_missing" && blocked !== "permission_refused" : blocked !== null))) {
    throw new ApiContractError();
  }
  return {
    id: string(row.id), conversationId: id,
    customer: nullableString(customer.profile_name)?.trim() || string(customer.phone_number),
    account: maskedAccountNumber(string(account.phone_number)) ?? "Compte WhatsApp",
    type: key(row.action_type, actionTypes), priority: key(row.priority, priorities),
    title: nullableString(row.title), due: row.due_at === null ? null : date(row.due_at),
    reasons: list(row.assistance_reasons, string),
    blocked: blocked === "permission_refused" || blocked === "permission_missing" ? blocked : null,
    project: project && {
      stage: project.sales_stage === null ? null : key(project.sales_stage, stages),
      vehicles: list(project.vehicles, (value) => {
        const vehicle = record(value);
        return { id: string(vehicle.id), model: nullableString(vehicle.model) };
      }),
    },
    vehicleId: nullableString(row.vehicle_id), control, recordId: string(nav.record_id),
  };
}

export type CommercialAction = ReturnType<typeof action>;

function page(value: unknown) {
  const row = record(value);
  const counts = record(row.counts);
  const byPriority = record(counts.by_priority);
  return {
    items: list(row.items, action), next: nullableString(row.next_cursor),
    context: {
      asOf: date(row.as_of), total: count(counts.total),
      byPriority: {
        overdue: count(byPriority.overdue), today: count(byPriority.today),
        undated: count(byPriority.undated), upcoming: count(byPriority.upcoming),
      },
    },
  };
}

export type QueueCounts = ReturnType<typeof page>["context"];

export function loadActions(scope: string, cursor: string | null, signal: AbortSignal) {
  const params = new URLSearchParams(scope);
  if (cursor) params.set("cursor", cursor);
  return requestJson(`/api/v1/commercial/actions?${params}`, page, { signal });
}
