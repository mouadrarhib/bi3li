import { useCallback, useEffect, useRef, useState } from "react";
import { ApiError } from "../../lib/api";
import { mediaPlaceholder, sendMedia, sendText, type DeliveryUpdate, type Message } from "./api";
import type { MediaDraft } from "./media/formats";
import { latestStatus, messageKey } from "./presentation";

type Submission = { key: string; text: string; media?: MediaDraft };
export type MediaSendResult = "accepted" | "failed" | "uncertain";
type Outbox = {
  messages: Message[];
  sending?: boolean;
  uploadProgress?: number;
  unconfirmed?: Submission;
  error?: string;
};

export function useOutbox(onError: (error: unknown) => void, changed: (id: string) => void) {
  const [entries, setEntries] = useState<Record<string, Outbox>>({});
  const active = useRef(new Map<string, AbortController>());
  useEffect(() => {
    const requests = active.current;
    return () => {
      requests.forEach((controller) => controller.abort());
      requests.clear();
    };
  }, []);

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
    id: string, request: Submission, rejected?: (text: string) => void,
  ): Promise<MediaSendResult> {
    if (active.current.has(id)) return "failed";
    const controller = new AbortController();
    active.current.set(id, controller);
    const { media } = request;
    const optimistic: Message = {
      id: request.key, idempotencyKey: request.key, optimistic: true,
      direction: "outbound", type: media?.kind ?? "text", text: request.text, timestamp: new Date().toISOString(),
      status: "pending", reply: null, replyId: null,
      attachments: media ? [mediaPlaceholder(request.key, media)] : [],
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
      ) : await sendText(id, request.key, request.text, controller.signal);
      if (controller.signal.aborted) return "uncertain";
      update(id, (entry) => {
        const local = entry.messages.find((item) => item.idempotencyKey === request.key);
        const status = local ? latestStatus(message.status, local.status) : message.status;
        const attachments = local?.attachments.some((attachment) => attachment.id !== request.key)
          ? local.attachments : message.attachments;
        return {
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
        if (!media) rejected?.(request.text);
        update(id, (entry) => ({
          messages: entry.messages.filter((message) => message.idempotencyKey !== request.key || !message.optimistic),
          error: error.detail ?? (media ? "The attachment was rejected." : "The message was rejected."),
        }));
        return "failed";
      } else {
        update(id, (entry) => entry.messages.some(
          (message) => message.idempotencyKey === request.key && !message.optimistic,
        ) ? { messages: entry.messages } : {
          messages: entry.messages, unconfirmed: request,
          error: "Delivery is unconfirmed. Check this send before trying again.",
        });
        changed(id);
        return "uncertain";
      }
    } finally {
      if (active.current.get(id) === controller) active.current.delete(id);
    }
  }

  function send(id: string, text: string, rejected: (text: string) => void) {
    if (entries[id]?.unconfirmed || active.current.has(id)) return false;
    void submit(id, { key: crypto.randomUUID(), text }, rejected);
    return true;
  }

  function checkSend(id: string, rejected: (text: string) => void) {
    const request = entries[id]?.unconfirmed;
    if (request) void submit(id, request, rejected);
  }

  function sendAttachment(id: string, media: MediaDraft, caption: string) {
    if (entries[id]?.unconfirmed) return Promise.resolve<MediaSendResult>("uncertain");
    return submit(id, { key: crypto.randomUUID(), text: caption, media });
  }

  return { entries, send, sendAttachment, checkSend, reconcile, receive };
}
