import { useEffect, useEffectEvent, useState } from "react";
import { getMe } from "../auth/api/authApi";
import { ApiError, isRecord } from "../../lib/api";
import { deliveryStatuses, isConversationId, type DeliveryUpdate } from "./api";
import { labelInvalidation } from "./labelRealtime";

const eventTypes = new Set([
  "message.received", "message.sent", "message.status_updated",
  "conversation.created", "conversation.updated", "conversation.read",
  "transcription.completed", "transcription.failed",
  "reply_preparation.updated", "fiche.updated",
  "assistance.updated",
]);

export type RealtimeChanges = {
  conversations: ReadonlySet<string>;
  transcriptions: ReadonlySet<string>;
  preparations: ReadonlySet<string>;
  fiches: ReadonlySet<string>;
  assistance: ReadonlySet<string>;
  labelCatalog: boolean;
  labelSummaries: boolean;
  notifications: boolean;
};

export function useRealtimeConnection(
  onSync: (changes: RealtimeChanges | null) => void,
  onExpired: () => void,
  onDelivery: (update: DeliveryUpdate) => void,
  onInbound: (conversationId: string) => void,
) {
  const [connected, setConnected] = useState(false);
  const sync = useEffectEvent(onSync);
  const expired = useEffectEvent(onExpired);
  const delivery = useEffectEvent(onDelivery);
  const inbound = useEffectEvent(onInbound);

  useEffect(() => {
    const controller = new AbortController();
    const url = new URL("/api/v1/ws", window.location.href);
    url.protocol = url.protocol === "https:" ? "wss:" : "ws:";
    const seen = new Set<string>();
    let socket: WebSocket | undefined;
    let reconnectTimer: number | undefined;
    let syncTimer: number | undefined;
    let failures = 0;
    let openedAt: number | undefined;
    let probed = false;
    const emptyChanges = () => ({
      conversations: new Set<string>(), transcriptions: new Set<string>(), preparations: new Set<string>(),
      fiches: new Set<string>(), assistance: new Set<string>(),
      labelCatalog: false, labelSummaries: false, notifications: false,
    });
    let changed = emptyChanges();

    function connect() {
      if (controller.signal.aborted) return;
      openedAt = undefined;
      socket = new WebSocket(url);
      socket.onopen = () => {
        openedAt = Date.now();
        probed = false;
        setConnected(true);
        window.clearTimeout(syncTimer);
        syncTimer = undefined;
        changed = emptyChanges();
        sync(null);
      };
      socket.onmessage = ({ data }: MessageEvent<unknown>) => {
        if (typeof data !== "string") return;
        let frame: unknown;
        try { frame = JSON.parse(data); } catch { return; }
        if (!isRecord(frame) || typeof frame.type !== "string"
          || typeof frame.event_id !== "string" || typeof frame.timestamp !== "string"
          || !isRecord(frame.data)) return;
        const labelChange = labelInvalidation(frame.type, frame.data);
        const notificationChange = frame.type === "notifications.updated";
        const conversationId = typeof frame.data.conversation_id === "string"
          && isConversationId(frame.data.conversation_id) ? frame.data.conversation_id : undefined;
        if (!notificationChange && !labelChange && (!eventTypes.has(frame.type) || !conversationId)) return;

        const isTranscription = frame.type === "transcription.completed" || frame.type === "transcription.failed";
        let eventKey = frame.event_id;
        if (isTranscription) {
          const { message_id, attachment_id, transcription_id } = frame.data;
          if (typeof message_id !== "string" || !isConversationId(message_id)
            || typeof attachment_id !== "string" || !isConversationId(attachment_id)
            || typeof transcription_id !== "string" || !isConversationId(transcription_id)) return;
          // PostgreSQL notifications can relay the same final state with a new event ID.
          eventKey = `${frame.type}:${transcription_id}`;
        }
        if (frame.type === "fiche.updated" || frame.type === "assistance.updated") {
          const revision = frame.data.revision;
          if (typeof revision !== "number" || !Number.isSafeInteger(revision) || revision < 1) return;
          eventKey = `${frame.type}:${frame.data.conversation_id}:${revision}`;
        }
        if (seen.has(eventKey)) return;
        seen.add(eventKey);
        if (seen.size > 256) {
          const oldest = seen.values().next().value;
          if (oldest !== undefined) seen.delete(oldest);
        }
        if (notificationChange) {
          changed.notifications = true;
        } else if (labelChange) {
          changed.labelCatalog = true;
          if (labelChange === "summaries") changed.labelSummaries = true;
        } else if (conversationId) {
          if (frame.type === "conversation.created") changed.labelCatalog = true;
          if (frame.type === "message.received") inbound(conversationId);
          if (frame.type === "reply_preparation.updated") changed.preparations.add(conversationId);
          else if (frame.type === "fiche.updated") changed.fiches.add(conversationId);
          else if (frame.type === "assistance.updated") {
            changed.labelCatalog = true;
            changed.assistance.add(conversationId);
          }
          else (isTranscription ? changed.transcriptions : changed.conversations).add(conversationId);
          if (frame.type === "message.sent" || frame.type === "message.status_updated") {
            const { message_id, idempotency_key, status } = frame.data;
            const validStatus = deliveryStatuses.find((value) => value === status);
            if (typeof message_id === "string" && isConversationId(message_id) && validStatus) {
              delivery({
                conversationId, messageId: message_id, status: validStatus,
                idempotencyKey: typeof idempotency_key === "string" ? idempotency_key : null,
              });
            }
          }
        }
        if (syncTimer === undefined) {
          syncTimer = window.setTimeout(() => {
            syncTimer = undefined;
            const batch = changed;
            changed = emptyChanges();
            sync(batch);
          }, 125);
        }
      };
      socket.onclose = () => {
        if (controller.signal.aborted) return;
        setConnected(false);
        if (!probed) {
          probed = true;
          // Browsers don't expose the HTTP status of rejected WebSocket handshakes.
          void getMe(controller.signal).catch((error: unknown) => {
            if (controller.signal.aborted || socket?.readyState === WebSocket.OPEN) return;
            if (error instanceof ApiError && error.status === 401) {
              controller.abort();
              window.clearTimeout(reconnectTimer);
              socket?.close();
              expired();
            } else {
              // Retry a failed probe after reconnect backoff. A successful
              // probe must not repeatedly extend the idle session.
              probed = false;
            }
          });
        }
        if (openedAt !== undefined && Date.now() - openedAt > 10_000) failures = 0;
        const delay = Math.min(30_000, 600 * 2 ** Math.min(failures++, 6)) * (.85 + Math.random() * .15);
        reconnectTimer = window.setTimeout(connect, delay);
      };
    }

    connect();
    return () => {
      controller.abort();
      window.clearTimeout(reconnectTimer);
      window.clearTimeout(syncTimer);
      if (socket) {
        socket.onopen = socket.onmessage = socket.onclose = null;
        socket.close();
      }
    };
  }, []);

  return connected;
}
