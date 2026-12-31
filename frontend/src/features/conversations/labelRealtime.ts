import { isConversationId } from "./api";

export function labelInvalidation(type: string, data: Record<string, unknown>) {
  if (typeof data.label_id !== "string" || !isConversationId(data.label_id)) return null;
  if (type === "label.created") return "catalog";
  if (type === "label.updated" || type === "label.deleted") return "summaries";
  if (type === "contact.labels_updated"
    && typeof data.contact_id === "string" && isConversationId(data.contact_id)) return "summaries";
  return null;
}
