import { ApiContractError, isRecord, requestJson, requestNoContent } from "../../lib/api";
import { isConversationId } from "../conversations/api";
import { readActionTarget } from "../conversations/actionTarget";

let registration: Promise<ServiceWorkerRegistration> | undefined;

export function registerBi3LiWorker() {
  if (!window.isSecureContext || !("serviceWorker" in navigator)) return;
  registration ??= navigator.serviceWorker.register("/sw.js", { scope: "/", updateViaCache: "none" })
    .catch((error: unknown) => {
      registration = undefined;
      throw error;
    });
  return registration;
}

export function pushSupported() {
  if ("standalone" in navigator && navigator.standalone === false) return false;
  return window.isSecureContext && "serviceWorker" in navigator && "PushManager" in window
    && "Notification" in window;
}

export async function loadDevice(signal: AbortSignal) {
  await registerBi3LiWorker();
  let timer: number | undefined;
  const worker = await Promise.race([
    navigator.serviceWorker.ready,
    new Promise<never>((_, reject) => {
      timer = window.setTimeout(() => reject(new Error("Service worker did not activate")), 5000);
    }),
  ]).finally(() => window.clearTimeout(timer));
  signal.throwIfAborted();
  const subscription = await worker.pushManager.getSubscription();
  const status = await requestJson("/api/v1/notifications/push/status", (value) => {
    if (!isRecord(value) || typeof value.enabled !== "boolean"
      || !(value.public_key === null || (typeof value.public_key === "string"
        && /^[A-Za-z0-9_-]{87}$/.test(value.public_key)))
      || typeof value.session_id !== "string" || !isConversationId(value.session_id)
      || typeof value.user_id !== "string" || !isConversationId(value.user_id)) throw new ApiContractError();
    return { enabled: value.enabled, key: value.public_key, sessionId: value.session_id, userId: value.user_id };
  }, { method: "POST", body: { endpoint: subscription?.endpoint ?? null }, signal });
  return { ...status, worker, subscription };
}

export function saveDevice(subscription: PushSubscription, sessionId: string) {
  const { endpoint, expirationTime, keys } = subscription.toJSON();
  return requestNoContent("/api/v1/notifications/push/subscription", {
    endpoint, expiration_time: expirationTime ?? null, p256dh: keys?.p256dh,
    auth: keys?.auth, session_id: sessionId,
  }, undefined, "PUT");
}

export function revokeDevice(endpoint: string, sessionId: string) {
  return requestNoContent("/api/v1/notifications/push/subscription", {
    endpoint, session_id: sessionId,
  }, undefined, "DELETE");
}

export async function clearDeviceNotifications(worker: ServiceWorkerRegistration) {
  for (const notification of await worker.getNotifications()) {
    if (notification.tag.startsWith("bi3li-push-")) notification.close();
  }
}

export async function clearSignedOutDevice() {
  if (!pushSupported()) return;
  const worker = await navigator.serviceWorker.getRegistration("/");
  if (!worker) return;
  const subscription = await worker.pushManager.getSubscription();
  await Promise.all([subscription?.unsubscribe(), clearDeviceNotifications(worker)]);
}

export function pushNavigation(data: unknown) {
  if (!isRecord(data) || data.type !== "bi3li.push.open" || typeof data.path !== "string"
    || !/^\/conversations\/[\da-f-]+(?:\?|$)/i.test(data.path)) return;
  const url = new URL(data.path, window.location.origin);
  const id = url.pathname.slice("/conversations/".length);
  if (!isConversationId(id)) return;
  const action = readActionTarget(url.search);
  if (url.search && (!action || !["assistance", "fiche_sales_record"].includes(action.control))) return;
  return url.pathname + url.search;
}
