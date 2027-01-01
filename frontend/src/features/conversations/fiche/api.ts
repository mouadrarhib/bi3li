import { ApiContractError, isRecord, requestJson } from "../../../lib/api";
import { isConversationId } from "../api";

export type FieldValue = string | number | boolean | string[];
const statuses = [
  "explicit", "inferred", "question", "planned", "unknown", "disputed", "historical",
  "provider_metadata", "manual_override",
] as const;
export type Status = typeof statuses[number];
type Owner = { kind: "contact" | "conversation" | "opportunity" | "vehicle"; id: string; opportunity_id: string | null };

export type Evidence = {
  message_id: string; part: "text" | "voice_transcript"; revision: number;
  excerpt: string; timestamp: string; speaker: "customer" | "salesperson";
  mode: "explicit" | "inferred" | "question" | "planned";
};
type Value = { value: FieldValue | null; currency: "MAD" | null };
export type Observation = Value & { field: string; status: Status; evidence: Evidence | null };
export type FicheField = Observation & {
  id: string; owner: Owner; editable: boolean; locked: boolean;
  intelligence: Observation | null; recorded_at: string | null;
  conflicting_observation_ids: string[]; budget_range_conflict: boolean;
  verification_reference: string | null;
};
export type FicheEvent = {
  id: string; owner: Owner; kind: string; content: string | null; action: string | null;
  allowed: boolean | null; suggested_at: string | null; appointment_at: string | null; evidence: Evidence;
};
export type Change = {
  id: string; owner: Owner; action: string; status: Status; evidence: Evidence | null;
  recorded_at: string | null; reason: string | null; verification_reference: string | null;
  fact: (Value & { field: string }) | null; previous: Value | null; result: Value | null;
};
type Quotation = {
  id: string; owner: Owner; status: "open" | "withdrawn" | "fulfilled"; historical: boolean;
  request: FicheEvent; outcome: FicheEvent | null;
};
export type Vehicle = {
  id: string; evidence: Evidence; fields: FicheField[]; financing: FicheField[]; follow_up_fields: FicheField[];
};
export type Opportunity = Vehicle & { vehicles: Vehicle[] };
export const taskActions = ["callback", "await_information", "quotation", "follow_up"] as const;
export const taskStatuses = ["pending", "scheduled", "completed", "cancelled"] as const;
export const documentStatuses = ["requested", "received", "verified"] as const;
export const recommendationKinds = [
  "callback", "quotation", "review_questions", "verify_document", "confirm_model", "clarify_information", "review_progress",
] as const;
type SalesDetails = { title: string; opportunity_id: string | null; notes: string | null };
export type Task = SalesDetails & {
  kind: "task"; action: typeof taskActions[number]; status: typeof taskStatuses[number]; due_at: string | null;
};
export type Document = SalesDetails & { kind: "document"; status: typeof documentStatuses[number] };
export type SalesEntry = Task | Document;
export type SalesRecord = { id: string; entry: SalesEntry; history: { entry: SalesEntry; recorded_at: string }[] };
type SummaryGroup = { id: string; fields: string[] };
export type SalesAssistance = {
  summary: {
    identity: string[]; projects: (SummaryGroup & { vehicles: SummaryGroup[]; signals: string[] })[];
    historical_vehicle_count: number; disputed_count: number;
  };
  missing: { field: string; opportunity_id: string; vehicle_id: string | null; status: "unknown" | "disputed" }[];
  reported_missing_event_ids: string[]; unanswered_event_ids: string[]; records: SalesRecord[];
  callback_permission: boolean | null;
  recommendation: { kind: typeof recommendationKinds[number]; opportunity_id: string | null; field: string | null } | null;
};
export type Fiche = {
  conversation_id: string; revision: number; contact: { fields: FicheField[] }; profile: FicheField[];
  opportunities: Opportunity[]; qualification: FicheEvent[]; sales_progress: FicheEvent[];
  quotations: Quotation[]; follow_up: FicheEvent[]; follow_up_fields: FicheField[];
  unanswered_questions: FicheEvent[]; other_events: FicheEvent[]; history: Change[];
  sales?: SalesAssistance | null;
  extraction_outcome?: "succeeded" | "partial_success" | "failed" | null;
};
export type History = { revision: number; current: FicheField; history: Change[] };
export type Edit = { expected_revision: number; reason?: string } & (
  { action: "set"; value: FieldValue; verification_reference?: string } | { action: "clear" | "unlock" }
  | { action: "accept_city" | "reject_city"; proposal_id: string }
);

const string = (value: unknown): value is string => typeof value === "string";
const boolean = (value: unknown): value is boolean => typeof value === "boolean";
const integer = (value: unknown): value is number => typeof value === "number" && Number.isSafeInteger(value);
const count = (value: unknown): value is number => integer(value) && value >= 0;
const date = (value: unknown): value is string => string(value) && Number.isFinite(Date.parse(value));
const nullable = (value: unknown, validate: (entry: unknown) => boolean) => value === null || validate(value);
const all = (value: unknown, validate: (entry: unknown) => boolean) => Array.isArray(value) && value.every(validate);
const status = (value: unknown) => statuses.some((item) => item === value);

function owner(value: unknown): value is Owner {
  return isRecord(value) && ["contact", "conversation", "opportunity", "vehicle"].some((item) => item === value.kind)
    && string(value.id) && nullable(value.opportunity_id, string);
}

function evidence(value: unknown): value is Evidence {
  return isRecord(value) && string(value.message_id) && isConversationId(value.message_id)
    && (value.part === "text" || value.part === "voice_transcript") && count(value.revision)
    && string(value.excerpt) && date(value.timestamp)
    && (value.speaker === "customer" || value.speaker === "salesperson")
    && ["explicit", "inferred", "question", "planned"].some((mode) => mode === value.mode);
}

function factValue(value: unknown): value is Value {
  return isRecord(value) && (value.currency === null || value.currency === "MAD")
    && nullable(value.value, (item) => string(item) || integer(item) || boolean(item) || all(item, string));
}

function observation(value: unknown): value is Observation {
  return isRecord(value) && string(value.field) && status(value.status)
    && nullable(value.evidence, evidence) && factValue(value);
}

function field(value: unknown): value is FicheField {
  return isRecord(value) && string(value.id) && owner(value.owner)
    && boolean(value.editable) && boolean(value.locked) && nullable(value.intelligence, observation)
    && nullable(value.recorded_at, date) && all(value.conflicting_observation_ids, string)
    && boolean(value.budget_range_conflict) && nullable(value.verification_reference, string) && observation(value);
}

function event(value: unknown): value is FicheEvent {
  return isRecord(value) && string(value.id) && owner(value.owner) && string(value.kind)
    && nullable(value.content, string) && nullable(value.action, string) && nullable(value.allowed, boolean)
    && nullable(value.suggested_at, date) && nullable(value.appointment_at, date) && evidence(value.evidence);
}

function change(value: unknown): value is Change {
  return isRecord(value) && string(value.id) && owner(value.owner) && string(value.action) && status(value.status)
    && nullable(value.evidence, evidence) && nullable(value.recorded_at, date)
    && nullable(value.reason, string) && nullable(value.verification_reference, string)
    && nullable(value.fact, (item) => isRecord(item) && string(item.field) && factValue(item))
    && nullable(value.previous, factValue) && nullable(value.result, factValue);
}

function vehicle(value: unknown): value is Vehicle {
  return isRecord(value) && string(value.id) && evidence(value.evidence) && all(value.fields, field)
    && all(value.financing, field) && all(value.follow_up_fields, field);
}

function quotation(value: unknown): value is Quotation {
  return isRecord(value) && string(value.id) && owner(value.owner) && boolean(value.historical)
    && (value.status === "open" || value.status === "withdrawn" || value.status === "fulfilled")
    && event(value.request) && nullable(value.outcome, event);
}

function salesEntry(value: unknown): value is SalesEntry {
  if (!isRecord(value) || !string(value.title) || !nullable(value.notes, string)
      || !nullable(value.opportunity_id, string)) return false;
  if (value.kind === "document") return documentStatuses.some((status) => status === value.status);
  return value.kind === "task" && taskActions.some((action) => action === value.action)
    && taskStatuses.some((status) => status === value.status) && nullable(value.due_at, date);
}

function summaryGroup(value: unknown): value is SummaryGroup {
  return isRecord(value) && string(value.id) && all(value.fields, string);
}

function sales(value: unknown): value is SalesAssistance {
  if (!isRecord(value) || !isRecord(value.summary)) return false;
  const { summary } = value;
  return all(summary.identity, string) && count(summary.historical_vehicle_count) && count(summary.disputed_count)
    && all(summary.projects, (item) => isRecord(item) && all(item.vehicles, summaryGroup)
      && all(item.signals, string) && summaryGroup(item))
    && all(value.missing, (item) => isRecord(item) && string(item.field) && string(item.opportunity_id)
      && nullable(item.vehicle_id, string) && (item.status === "unknown" || item.status === "disputed"))
    && all(value.reported_missing_event_ids, string) && all(value.unanswered_event_ids, string)
    && nullable(value.callback_permission, boolean)
    && all(value.records, (item) => isRecord(item) && string(item.id) && isConversationId(item.id)
      && salesEntry(item.entry) && all(item.history, (change) => isRecord(change)
        && salesEntry(change.entry) && date(change.recorded_at)))
    && nullable(value.recommendation, (item) => isRecord(item)
      && recommendationKinds.some((kind) => kind === item.kind)
      && nullable(item.opportunity_id, string) && nullable(item.field, string));
}

function isFiche(value: unknown): value is Fiche {
  return isRecord(value) && string(value.conversation_id) && count(value.revision)
    && isRecord(value.contact) && all(value.contact.fields, field) && all(value.profile, field)
    && all(value.opportunities, (item) => isRecord(item) && all(item.vehicles, vehicle) && vehicle(item))
    && all(value.qualification, event) && all(value.sales_progress, event) && all(value.quotations, quotation)
    && all(value.follow_up, event) && all(value.follow_up_fields, field) && all(value.unanswered_questions, event)
    && all(value.other_events, event) && all(value.history, change)
    && (value.extraction_outcome == null || value.extraction_outcome === "succeeded"
      || value.extraction_outcome === "partial_success" || value.extraction_outcome === "failed")
    && (value.sales === undefined || nullable(value.sales, sales));
}

const path = (id: string) => `/api/v1/conversations/${encodeURIComponent(id)}/fiche` as const;

export function getFiche(id: string, signal: AbortSignal) {
  return requestJson(path(id), (value) => {
    if (!isFiche(value) || value.conversation_id !== id) throw new ApiContractError();
    return value;
  }, { signal });
}

function decodeHistory(value: unknown, fieldId: string): History {
  if (!isRecord(value) || !count(value.revision) || !field(value.current) ||
      value.current.id !== fieldId || !Array.isArray(value.history) || !value.history.every(change)) {
    throw new ApiContractError();
  }
  return { revision: value.revision, current: value.current, history: value.history };
}

export function getFieldHistory(id: string, fieldId: string, signal: AbortSignal) {
  return requestJson(`${path(id)}/fields/${encodeURIComponent(fieldId)}/history`,
    (value) => decodeHistory(value, fieldId), { signal });
}

export function editField(id: string, fieldId: string, edit: Edit, signal: AbortSignal) {
  return requestJson(`${path(id)}/fields/${encodeURIComponent(fieldId)}`,
    (value) => decodeHistory(value, fieldId), { method: "PATCH", body: edit, signal });
}

export function saveSalesEntry(
  conversationId: string, revision: number, entry: SalesEntry, id: string | null, signal: AbortSignal,
) {
  return requestJson(`${path(conversationId)}/sales`, (value) => {
    if (!isRecord(value) || !count(value.revision) || !string(value.id) || !isConversationId(value.id)
        || (id !== null && value.id !== id)) throw new ApiContractError();
    return value.revision;
  }, { method: "POST", body: { expected_revision: revision, entry, id }, signal });
}
