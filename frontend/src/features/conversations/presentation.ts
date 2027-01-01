import type { Account, Attachment, Conversation, DeliveryUpdate, Message } from "./api";
import { ApiError } from "../../lib/api";
import { maskedAccountNumber } from "../../lib/whatsappAccount";

const time = new Intl.DateTimeFormat(undefined, { hour: "numeric", minute: "2-digit" });
const date = new Intl.DateTimeFormat(undefined, { month: "short", day: "numeric" });
const day = new Intl.DateTimeFormat(undefined, { dateStyle: "medium" });
const full = new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "short" });

export function formatTime(value: string) { return time.format(new Date(value)); }
export function formatDay(value: string) { return day.format(new Date(value)); }
export function fullTime(value: string) { return full.format(new Date(value)); }
export function activityLabel(value: string) {
  const stamp = new Date(value);
  return stamp.toDateString() === new Date().toDateString() ? time.format(stamp) : date.format(stamp);
}

export function contactName(item: Conversation) {
  return item.contact.name?.trim() || item.contact.phone;
}

export function accountName(account: Account) {
  if (!account.active) return "WhatsApp account not connected";
  return maskedAccountNumber(account.phone) ?? "WhatsApp number unavailable";
}

export function errorText(error: unknown, fallback: string) {
  if (error instanceof ApiError && error.status === 404) return "This conversation is no longer available.";
  if (error instanceof TypeError) return "Couldn’t connect to Bi3Li. Check your connection and try again.";
  return fallback;
}

const deliveryOrder = ["pending", "sent", "failed", "delivered", "read"];

export function latestStatus(current: string, incoming: string) {
  return deliveryOrder.indexOf(incoming) > deliveryOrder.indexOf(current) ? incoming : current;
}

export function messageKey(message: Message) {
  return message.idempotencyKey ? `send:${message.idempotencyKey}` : message.id;
}

export function continuesMessage(previous: Message, message: Message) {
  return previous.direction === message.direction
    && Date.parse(message.timestamp) - Date.parse(previous.timestamp) < 300_000
    && formatDay(previous.timestamp) === formatDay(message.timestamp);
}

export type PhotoMessage = Message & { attachments: [Attachment] };
type TimelineRow = { message: Message; photos?: PhotoMessage[] };

function isStandalonePhoto(message: Message): message is PhotoMessage {
  return !message.text && !message.replyId
    && message.attachments.length === 1 && message.attachments[0].type === "image";
}

export function groupTimelinePhotos(messages: readonly Message[]) {
  const rows: TimelineRow[] = [];
  const albumStarts = new Map<string, string>();
  let photos: PhotoMessage[] = [];

  function flushPhotos() {
    if (photos.length >= 4) {
      const message = photos[0];
      rows.push({ message, photos });
      for (const photo of photos) albumStarts.set(messageKey(photo), messageKey(message));
    } else {
      for (const message of photos) rows.push({ message });
    }
    photos = [];
  }

  for (const message of messages) {
    const previous = photos.at(-1);
    if (isStandalonePhoto(message)) {
      if (previous && !continuesMessage(previous, message)) flushPhotos();
      photos.push(message);
    } else {
      if (previous) flushPhotos();
      rows.push({ message });
    }
  }
  flushPhotos();
  return { rows, albumStarts };
}

function sameAttachment(a: Attachment, b: Attachment) {
  return a === b || (a.id === b.id && a.type === b.type && a.name === b.name
    && a.bytes === b.bytes && a.mime === b.mime && a.availability === b.availability
    && a.transcription?.status === b.transcription?.status && a.transcription?.text === b.transcription?.text
    && a.transcription?.language === b.transcription?.language);
}

export function sameMessage(a: Message, b: Message) {
  return a === b || (a.id === b.id && a.direction === b.direction && a.type === b.type
    && a.text === b.text && a.timestamp === b.timestamp && a.status === b.status
    && a.idempotencyKey === b.idempotencyKey && a.replyId === b.replyId
    && a.reply?.id === b.reply?.id && a.reply?.text === b.reply?.text && a.reply?.type === b.reply?.type
    && a.attachments.length === b.attachments.length
    && a.attachments.every((attachment, index) => sameAttachment(attachment, b.attachments[index])));
}

export function mergedMessages(history: Message[], local: Message[], updates: DeliveryUpdate[]) {
  const byKey = new Map<string, Message>();
  const localById = new Map<string, Message>();
  for (const message of local) {
    byKey.set(messageKey(message), message);
    localById.set(message.id, message);
  }
  for (const message of history) {
    const key = messageKey(message);
    const sent = byKey.get(key) ?? localById.get(message.id);
    if (sent) byKey.delete(messageKey(sent));
    byKey.set(key, sent ? { ...message, status: latestStatus(message.status, sent.status) } : message);
  }
  const statuses = new Map(updates.map((update) => [update.messageId, update.status]));
  return Array.from(byKey.values(), (message) => {
    const status = statuses.get(message.id);
    return status ? { ...message, status: latestStatus(message.status, status) } : message;
  }).sort((a, b) => {
    // The API serializes UTC timestamps with up to six fractional digits.
    const instant = Date.parse(a.timestamp) - Date.parse(b.timestamp);
    if (instant) return instant;
    const fraction = (value: string) => Number((value.match(/\.(\d+)/)?.[1] ?? "").padEnd(6, "0"));
    return fraction(a.timestamp) - fraction(b.timestamp) || a.id.localeCompare(b.id);
  });
}
