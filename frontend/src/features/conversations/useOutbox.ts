import { createContext, useCallback, useEffect, useRef, useState } from "react";
import { ApiError } from "../../lib/api";
import type { ResourceMedia } from "../resources/api";
import {
  mediaPlaceholder, resourcePlaceholder, sendMedia, sendSavedMedia, sendText, type DeliveryUpdate, type Message,
} from "./api";
import type { MediaDraft } from "./media/formats";
import { latestStatus, messageKey } from "./presentation";

export type TextDraft = { text: string; sourceIds: string[] };
type Submission = { key: string; text: string; sourceIds?: string[]; media?: MediaDraft; resource?: ResourceMedia };
export type MediaSendResult = "accepted" | "failed" | "uncertain";
export type ResourceBatch = { items: readonly ResourceMedia[]; next: number; running: boolean };
type Outbox = {
  messages: Message[];
  sending?: boolean;
  uploadProgress?: number;
  unconfirmed?: Submission;
  error?: string;
  batch?: ResourceBatch;
};

export const OutboxContext = createContext<ReturnType<typeof useOutbox> | null>(null);

export function useOutbox(onError: (error: unknown) => void) {
  const [entries, setEntries] = useState<Record<string, Outbox>>({});
  const [sendRevisions, setSendRevisions] = useState<Record<string, number>>({});
  const active = useRef(new Map<string, AbortController>());
  const activeBatches = useRef(new Set<string>());
  useEffect(() => {
    const requests = active.current;
    const batches = activeBatches.current;
    return () => {
      batches.clear();
      requests.forEach((controller) => controller.abort());
      requests.clear();
    };
  }, []);

  function changed(id: string) {
    setSendRevisions((current) => ({ ...current, [id]: (current[id] ?? 0) + 1 }));
  }

  const update = useCallback((id: string, apply: (entry: Outbox) => Outbox) => {
    setEntries((current) => {
      const original = current[id] ?? { messages: [] };
      const entry = apply(original);
      return entry === original ? current : { ...current, [id]: entry };
    });
  }, []);

  const reconcile = useCallback((id: string, history: Message[]) => {
    update(id, (entry) => {
      if (!entry.messages.length) return entry;
      const canonical = new Map(history.map((message) => [messageKey(message), message]));
      const unconfirmed = entry.unconfirmed;
      const recovered = unconfirmed && canonical.has(`send:${unconfirmed.key}`);
      // Keep local overrides until history contains the message and has caught up
      // with delivery updates. While sending, submit still needs the local entry.
      const messages = entry.sending ? entry.messages : entry.messages.filter((message) => {
        const persisted = canonical.get(messageKey(message));
        return !persisted || latestStatus(persisted.status, message.status) !== persisted.status;
      });
      if (messages.length === entry.messages.length && !recovered) return entry;
      return {
        ...entry,
        messages,
        unconfirmed: recovered ? undefined : unconfirmed,
        error: recovered ? undefined : entry.error,
      };
    });
  }, [update]);

  function receive(updateEvent: DeliveryUpdate) {
    const { conversationId, messageId, idempotencyKey, status } = updateEvent;
    update(conversationId, (entry) => {
      const local = entry.messages.find(
        (message) => message.id === messageId || (idempotencyKey && message.idempotencyKey === idempotencyKey),
      );
      if (!local) return entry;
      const recovered = entry.unconfirmed?.key === idempotencyKey;
      return {
        ...entry,
        messages: entry.messages.map((message) => message === local
          ? { ...message, id: messageId, optimistic: false, status: latestStatus(message.status, status) } : message),
        unconfirmed: recovered ? undefined : entry.unconfirmed,
        error: recovered ? undefined : entry.error,
      };
    });
  }

  async function submit(
    id: string, request: Submission, rejected?: (draft: TextDraft) => void,
  ): Promise<MediaSendResult> {
    if (active.current.has(id)) return "failed";
    const controller = new AbortController();
    active.current.set(id, controller);
    const { media, resource } = request;
    const attachment = media ? mediaPlaceholder(request.key, media)
      : resource ? resourcePlaceholder(request.key, resource) : undefined;
    const optimistic: Message = {
      id: request.key, idempotencyKey: request.key, optimistic: true,
      direction: "outbound", type: attachment?.type ?? "text", text: request.text, timestamp: new Date().toISOString(),
      status: "pending", reply: null, replyId: null,
      attachments: attachment ? [attachment] : [],
    };
    update(id, (entry) => ({
      ...entry, sending: true, uploadProgress: media ? 0 : undefined, unconfirmed: undefined, error: undefined,
      messages: entry.messages.some((message) => message.idempotencyKey === request.key)
        ? entry.messages : [...entry.messages, optimistic],
    }));
    try {
      const message = media ? await sendMedia(
        id, request.key, media, request.text, controller.signal, (uploadProgress) => {
          if (!controller.signal.aborted) update(id, (entry) => ({ ...entry, uploadProgress }));
        },
      ) : resource ? await sendSavedMedia(id, request.key, resource, controller.signal)
        : await sendText(id, request.key, request.text, request.sourceIds ?? [], controller.signal);
      if (controller.signal.aborted) return "uncertain";
      update(id, (entry) => {
        const local = entry.messages.find((item) => item.idempotencyKey === request.key);
        const status = local ? latestStatus(message.status, local.status) : message.status;
        const attachments = local?.attachments.some((attachment) => attachment.id !== request.key)
          ? local.attachments : message.attachments;
        return {
          ...entry,
          sending: false, uploadProgress: undefined,
          messages: [
            ...entry.messages.filter((item) => item.idempotencyKey !== request.key),
            { ...message, attachments, status },
          ],
          error: status === "failed" ? "WhatsApp could not send this message." : undefined,
        };
      });
      changed(id);
      return message.status === "failed" ? "failed" : "accepted";
    } catch (error) {
      if (controller.signal.aborted) return "uncertain";
      onError(error);
      if (error instanceof ApiError && (error.status < 500 || (
        media?.voice && error.status === 503 && error.detail === "Voice processing is unavailable on the backend."
      ))) {
        if (!attachment) rejected?.({ text: request.text, sourceIds: request.sourceIds ?? [] });
        update(id, (entry) => ({
          ...entry,
          sending: false, uploadProgress: undefined,
          messages: entry.messages.filter((message) => message.idempotencyKey !== request.key || !message.optimistic),
          error: error.detail ?? (attachment ? "The attachment was rejected." : "The message was rejected."),
        }));
        return "failed";
      } else {
        update(id, (entry) => {
          const finished = { ...entry, sending: false, uploadProgress: undefined };
          return entry.messages.some((message) => message.idempotencyKey === request.key && !message.optimistic)
            ? finished : { ...finished, unconfirmed: request,
              error: "Delivery is unconfirmed. Check this send before trying again." };
        });
        changed(id);
        return "uncertain";
      }
    } finally {
      if (active.current.get(id) === controller) active.current.delete(id);
    }
  }

  function send(id: string, draft: TextDraft, rejected: (draft: TextDraft) => void) {
    if (entries[id]?.unconfirmed || active.current.has(id) || activeBatches.current.has(id)) return false;
    void submit(id, { key: crypto.randomUUID(), ...draft }, rejected);
    return true;
  }

  function checkSend(id: string, rejected: (draft: TextDraft) => void) {
    const request = entries[id]?.unconfirmed;
    if (request && !activeBatches.current.has(id)) void submit(id, request, rejected);
  }

  function sendAttachment(id: string, media: MediaDraft, caption: string) {
    if (entries[id]?.unconfirmed) return Promise.resolve<MediaSendResult>("uncertain");
    if (activeBatches.current.has(id)) return Promise.resolve<MediaSendResult>("failed");
    return submit(id, { key: crypto.randomUUID(), text: caption, media });
  }

  async function runResourceBatch(id: string, batch: ResourceBatch) {
    let next = batch.next;
    try {
      while (next < batch.items.length) {
        const progress = { ...batch, next, running: true };
        update(id, (entry) => ({ ...entry, batch: progress }));
        const result = await submit(id, { key: crypto.randomUUID(), text: "", resource: batch.items[progress.next] });
        if (!activeBatches.current.has(id)) return;
        if (result !== "failed") next += 1;
        if (result !== "accepted") break;
      }
    } finally {
      if (activeBatches.current.delete(id)) {
        update(id, (entry) => ({
          ...entry, batch: next < batch.items.length ? { ...batch, next, running: false } : undefined,
        }));
      }
    }
  }

  function sendResources(id: string, items: readonly ResourceMedia[]) {
    if (!items.length || entries[id]?.batch || entries[id]?.unconfirmed
      || active.current.has(id) || activeBatches.current.has(id)) return false;
    activeBatches.current.add(id);
    void runResourceBatch(id, { items, next: 0, running: true });
    return true;
  }

  function resumeResources(id: string) {
    const entry = entries[id];
    if (!entry?.batch || entry.unconfirmed || active.current.has(id) || activeBatches.current.has(id)) return;
    activeBatches.current.add(id);
    void runResourceBatch(id, entry.batch);
  }

  function discardResources(id: string) {
    if (!activeBatches.current.has(id)) update(id, (entry) => ({ ...entry, batch: undefined }));
  }

  return {
    entries, sendRevisions, send, sendAttachment, sendResources, resumeResources, discardResources,
    checkSend, reconcile, receive,
  };
}
