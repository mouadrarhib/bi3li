import { ApiContractError, isRecord, requestJson, requestNoContent, uploadMultipart } from "../../lib/api";

export const languages = { darija: "Arabic Darija", arabizi: "Arabizi", fr: "French" } as const;
export const kinds = { text: "Text", audio: "Audio", photo: "Photo", video: "Video", document: "PDF" } as const;
export const visibilities = { internal: "Internal", customer_facing: "Customer-facing" } as const;
export const automaticUses = {
  greeting: "Greeting", vehicle_photo: "Vehicle photo",
  presentation_audio: "Presentation audio", information: "Informational resource",
} as const;
export type AutomaticUse = keyof typeof automaticUses;
export type Language = keyof typeof languages;
export type Kind = keyof typeof kinds;
export type Visibility = keyof typeof visibilities;

type VehicleFields = { make: string; model: string };
export type Vehicle = VehicleFields & { id: string; archived: boolean; cover_id: string | null };
export type ResourceFields = { title: string; category: string; vehicle_model_id: string | null };
export type Resource = ResourceFields & { id: string; created_at: string; archived: boolean; favorite: boolean };
export type ItemFields = { title: string | null; language: Language | null; visibility: Visibility; position: number };
export type Item = ItemFields & {
  id: string; resource_id: string; kind: Kind; text: string | null;
  mime_type: string | null; filename: string | null; size_bytes: number | null;
  automatic_use?: AutomaticUse | null;
};
export type ResourceMedia = Item & { kind: Exclude<Kind, "text"> };
export type PickerItem = { resource: Resource; item: Item; last_sent_at: string | null };
export type PickerGroup = { resource: Resource; item_count: number; photo_count: number };
export type ItemFilters = Partial<Record<"kind" | "language" | "visibility", string>>;
export type SearchFilters = ItemFilters & {
  q?: string; category?: string; scope?: string; vehicle_model_id?: string;
  favorites_only?: string; archived?: string;
};
export type PickerFilters = SearchFilters & { conversation_id: string; recent_only?: string; resource_id?: string };
export type ApprovalChoice = { resource_id: string; kind: Kind; use: AutomaticUse };
export type ApprovalGroup = Omit<ApprovalChoice, "use"> & {
  title: string; item_count: number; uses: AutomaticUse[];
};

const vehiclesPath = "/api/v1/vehicle-models";
const resourcesPath = "/api/v1/resources";
export const pageSize = 24;

export function isId(value: unknown): value is string {
  return typeof value === "string" && /^[\da-f]{8}(?:-[\da-f]{4}){3}-[\da-f]{12}$/i.test(value);
}

function isNullableString(value: unknown): value is string | null {
  return value === null || typeof value === "string";
}

export function isOption<T extends string>(value: unknown, options: Record<T, string>): value is T {
  return typeof value === "string" && Object.hasOwn(options, value);
}

function vehicle(value: unknown): Vehicle {
  if (!isRecord(value) || !isId(value.id) || typeof value.make !== "string"
    || typeof value.model !== "string" || typeof value.archived !== "boolean"
    || (value.cover_id !== null && !isId(value.cover_id))) throw new ApiContractError();
  return { id: value.id, make: value.make, model: value.model, archived: value.archived, cover_id: value.cover_id };
}

function resource(value: unknown): Resource {
  if (!isRecord(value) || !isId(value.id) || typeof value.title !== "string"
    || typeof value.category !== "string" || typeof value.created_at !== "string"
    || typeof value.archived !== "boolean" || typeof value.favorite !== "boolean"
    || (value.vehicle_model_id !== null && !isId(value.vehicle_model_id))) throw new ApiContractError();
  return {
    id: value.id, title: value.title, category: value.category,
    vehicle_model_id: value.vehicle_model_id, created_at: value.created_at,
    archived: value.archived, favorite: value.favorite,
  };
}

function item(value: unknown): Item {
  if (!isRecord(value) || !isId(value.id) || !isId(value.resource_id) || !isOption(value.kind, kinds)
    || !isNullableString(value.title) || !isNullableString(value.text)
    || (value.language !== null && !isOption(value.language, languages))
    || !isOption(value.visibility, visibilities) || typeof value.position !== "number"
    || !Number.isInteger(value.position) || value.position < 0
    || !isNullableString(value.mime_type) || !isNullableString(value.filename)
    || (value.automatic_use != null && !isOption(value.automatic_use, automaticUses))
    || (value.size_bytes !== null && typeof value.size_bytes !== "number")) throw new ApiContractError();
  return {
    id: value.id, resource_id: value.resource_id, kind: value.kind, title: value.title,
    text: value.text, language: value.language, visibility: value.visibility, position: value.position,
    mime_type: value.mime_type, filename: value.filename, size_bytes: value.size_bytes,
    ...(isOption(value.automatic_use, automaticUses) ? { automatic_use: value.automatic_use } : {}),
  };
}

export function isResourceMedia(value: Item): value is ResourceMedia {
  return value.kind !== "text";
}

function list<T>(decode: (value: unknown) => T) {
  return (value: unknown) => {
    if (!Array.isArray(value)) throw new ApiContractError();
    return value.map(decode);
  };
}

function page(offset: number, filters: SearchFilters) {
  const query = new URLSearchParams({ limit: String(pageSize + 1), offset: String(offset) });
  for (const [key, value] of Object.entries(filters)) if (value) query.set(key, value);
  return query.toString();
}

export async function loadVehicles(signal: AbortSignal) {
  const vehicles: Vehicle[] = [];
  for (let offset = 0; ; offset += 100) {
    const result = await requestJson(`${vehiclesPath}?limit=100&offset=${offset}`, list(vehicle), { signal });
    vehicles.push(...result);
    if (result.length < 100) return vehicles;
  }
}

export function saveVehicle(id: string | undefined, body: VehicleFields, signal: AbortSignal) {
  return id ? updateVehicle(id, body, signal)
    : requestJson(vehiclesPath, vehicle, { method: "POST", body, signal });
}

export function updateVehicle(id: string, body: Partial<VehicleFields & { archived: boolean }>, signal: AbortSignal) {
  return requestJson(`${vehiclesPath}/${id}`, vehicle, { method: "PATCH", body, signal });
}

export function uploadCover(id: string, file: File, signal: AbortSignal, progress: (value: number) => void) {
  const body = new FormData();
  body.append("file", file);
  return uploadMultipart(`${vehiclesPath}/${id}/cover`, body, undefined, signal, progress, vehicle);
}

export function removeCover(id: string, signal: AbortSignal) {
  return requestJson(`${vehiclesPath}/${id}/cover`, vehicle, { method: "DELETE", signal });
}

export function coverUrl(model: Vehicle) {
  return `${vehiclesPath}/${model.id}/cover?v=${model.cover_id}`;
}

export function loadResources(filters: SearchFilters, offset: number, signal: AbortSignal) {
  return requestJson(`${resourcesPath}?${page(offset, filters)}`, list(resource), { signal });
}

export function loadPickerItems(filters: PickerFilters, offset: number, signal: AbortSignal) {
  return requestJson(`${resourcesPath}/picker?${page(offset, filters)}`, list((value): PickerItem => {
    if (!isRecord(value) || !isNullableString(value.last_sent_at)) throw new ApiContractError();
    const picked = { resource: resource(value.resource), item: item(value.item), last_sent_at: value.last_sent_at };
    if (picked.item.resource_id !== picked.resource.id || picked.item.visibility !== "customer_facing") {
      throw new ApiContractError();
    }
    return picked;
  }), { signal });
}

export function loadPickerGroups(filters: PickerFilters, offset: number, signal: AbortSignal) {
  return requestJson(`${resourcesPath}/picker/groups?${page(offset, filters)}`, list((value): PickerGroup => {
    if (!isRecord(value) || typeof value.item_count !== "number" || typeof value.photo_count !== "number"
      || !Number.isSafeInteger(value.item_count) || !Number.isSafeInteger(value.photo_count)
      || value.item_count < 1 || value.photo_count < 0 || value.photo_count > value.item_count) {
      throw new ApiContractError();
    }
    return { resource: resource(value.resource), item_count: value.item_count, photo_count: value.photo_count };
  }), { signal });
}

function pickerVehicle(value: unknown) {
  if (!isRecord(value) || (value.vehicle_model_id !== null && !isId(value.vehicle_model_id))) {
    throw new ApiContractError();
  }
  return value.vehicle_model_id;
}

export function loadPickerVehicle(conversationId: string, signal: AbortSignal) {
  return requestJson(`${resourcesPath}/picker/${conversationId}/vehicle`, pickerVehicle, { signal });
}

export function savePickerVehicle(conversationId: string, vehicleModelId: string | null, signal: AbortSignal) {
  return requestJson(`${resourcesPath}/picker/${conversationId}/vehicle`, pickerVehicle, {
    method: "PATCH", body: { vehicle_model_id: vehicleModelId }, signal,
  });
}

export function loadResource(id: string, signal: AbortSignal) {
  return requestJson(`${resourcesPath}/${id}`, resource, { signal });
}

export function saveResource(id: string | undefined, body: ResourceFields, signal: AbortSignal) {
  return id ? requestJson(`${resourcesPath}/${id}`, resource, { method: "PATCH", body, signal })
    : requestJson(resourcesPath, resource, { method: "POST", body, signal });
}

export function updateResourceFlags(id: string, body: Partial<Pick<Resource, "archived" | "favorite">>, signal: AbortSignal) {
  return requestJson(`${resourcesPath}/${id}`, resource, { method: "PATCH", body, signal });
}

export function deleteResource(id: string, signal: AbortSignal) {
  return requestNoContent(`${resourcesPath}/${id}`, undefined, signal, "DELETE");
}

export function loadItems(id: string, filters: ItemFilters, offset: number, signal: AbortSignal) {
  return requestJson(`${resourcesPath}/${id}/items?${page(offset, filters)}`, list(item), { signal });
}

export function saveText(id: string, body: ItemFields & { text: string }, signal: AbortSignal) {
  return requestJson(`${resourcesPath}/${id}/items`, item, { method: "POST", body, signal });
}

function approvalCount(value: unknown) {
  if (!isRecord(value) || typeof value.approved_count !== "number"
    || !Number.isSafeInteger(value.approved_count) || value.approved_count < 0) {
    throw new ApiContractError();
  }
  return value.approved_count;
}

export function approveVehiclePhotos(id: string, signal: AbortSignal) {
  return requestJson(`${resourcesPath}/${id}/items/approve-photos`, approvalCount, { method: "POST", signal });
}

function approvalGroup(value: unknown): ApprovalGroup {
  if (!isRecord(value) || !isId(value.resource_id) || !isOption(value.kind, kinds)
    || typeof value.title !== "string" || typeof value.item_count !== "number"
    || !Number.isSafeInteger(value.item_count) || value.item_count < 1
    || !Array.isArray(value.uses) || !value.uses.length
    || !value.uses.every((use) => isOption(use, automaticUses))) throw new ApiContractError();
  return {
    resource_id: value.resource_id, kind: value.kind, title: value.title,
    item_count: value.item_count, uses: value.uses,
  };
}

export function loadApprovalGroups(signal: AbortSignal) {
  return requestJson(`${resourcesPath}/automatic-approval`, list(approvalGroup), { signal });
}

export function approveLibraryItems(choices: ApprovalChoice[], signal: AbortSignal) {
  return requestJson(`${resourcesPath}/automatic-approval`, approvalCount, {
    method: "POST", body: { choices }, signal,
  });
}

export function updateItem(id: string, itemId: string, body: Partial<ItemFields> & {
  text?: string; automatic_use?: AutomaticUse | null;
}, signal: AbortSignal) {
  return requestJson(`${resourcesPath}/${id}/items/${itemId}`, item, { method: "PATCH", body, signal });
}

export function uploadItem(
  id: string, file: File, fields: ItemFields, signal: AbortSignal, progress: (value: number) => void,
) {
  const body = new FormData();
  body.append("file", file);
  for (const [key, value] of Object.entries(fields)) {
    if (value !== null) body.append(key, String(value));
  }
  return uploadMultipart(`${resourcesPath}/${id}/items/upload`, body, undefined, signal, progress, item);
}

export function deleteItem(id: string, itemId: string, signal: AbortSignal) {
  return requestNoContent(`${resourcesPath}/${id}/items/${itemId}`, undefined, signal, "DELETE");
}

export function itemUrl(content: Item, download = false) {
  return `${resourcesPath}/${content.resource_id}/items/${content.id}/preview${download ? "?download=true" : ""}`;
}

export function thumbnailUrl(content: Item) {
  return `${resourcesPath}/${content.resource_id}/items/${content.id}/thumbnail`;
}
