/* global self, caches, fetch, URL, AbortController */

const cacheName = "bi3li-public-icons-v1";
const publicIcons = new Set([
  "/pwa/apple-touch-icon.png", "/pwa/icon-192.png",
  "/pwa/icon-512.png", "/pwa/icon-maskable-512.png",
]);
const notices = {
  incoming_message: "Nouveau message WhatsApp",
  assistance: "Assistance humaine requise",
  callback_due: "Rappel téléphonique à échéance",
  overdue_action: "Action commerciale en retard",
};
const uuid = /^[\da-f]{8}-[\da-f]{4}-[\da-f]{4}-[\da-f]{4}-[\da-f]{12}$/i;

self.addEventListener("install", (event) => event.waitUntil(self.skipWaiting()));
self.addEventListener("activate", (event) => event.waitUntil((async () => {
  for (const key of await caches.keys()) {
    if (key.startsWith("bi3li-public-icons-") && key !== cacheName) await caches.delete(key);
  }
  await self.clients.claim();
})()));

self.addEventListener("fetch", (event) => {
  const url = new URL(event.request.url);
  if (event.request.method !== "GET" || event.request.destination !== "image"
      || url.origin !== self.location.origin || url.search || !publicIcons.has(url.pathname)) return;
  event.respondWith((async () => {
    const cache = await caches.open(cacheName).catch(() => undefined);
    const cached = await cache?.match(url.href).catch(() => undefined);
    if (cached) return cached;
    const response = await fetch(url.href, { credentials: "omit", redirect: "error" });
    if (response.ok && /^image\/png(?:;|$)/i.test(response.headers.get("Content-Type") ?? "")
        && !/\b(?:no-store|private)\b/i.test(response.headers.get("Cache-Control") ?? "")) {
      await cache?.put(url.href, response.clone()).catch(() => undefined);
    }
    return response;
  })());
});

async function lookup(id) {
  if (typeof id !== "string" || !uuid.test(id)) return;
  const device = await self.registration.pushManager.getSubscription();
  if (!device) return;
  const controller = new AbortController();
  const timer = self.setTimeout(() => controller.abort(), 5000);
  try {
    const response = await fetch("/api/v1/notifications/push/target", {
      method: "POST", credentials: "same-origin", redirect: "error", cache: "no-store",
      signal: controller.signal,
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ id, endpoint: device.endpoint }),
    });
    if (!response.ok) return;
    const target = await response.json();
    if (target && Object.hasOwn(notices, target.kind) && typeof target.conversation_id === "string"
        && uuid.test(target.conversation_id)) return target;
  } finally {
    self.clearTimeout(timer);
  }
}

async function displayPush(event) {
  let id;
  try { id = event.data?.json()?.id; } catch { return; }
  const target = await lookup(id).catch(() => undefined);
  if (!target) return;
  await self.registration.showNotification("Bi3Li", {
    body: notices[target.kind],
    icon: "/pwa/icon-192.png",
    lang: "fr",
    tag: `bi3li-push-${id}`,
    data: { id },
  });
}

self.addEventListener("push", (event) => event.waitUntil(displayPush(event)));

self.addEventListener("notificationclick", (event) => {
  event.notification.close();
  event.waitUntil((async () => {
    const target = await lookup(event.notification.data?.id).catch(() => undefined);
    const url = new URL("/conversations", self.location.origin);
    if (target) {
      url.pathname += `/${target.conversation_id}`;
      if (target.kind !== "incoming_message" && typeof target.record_id === "string"
          && target.record_id.length > 0 && target.record_id.length <= 80) {
        url.searchParams.set("action", target.kind === "assistance" ? "assistance" : "fiche_sales_record");
        url.searchParams.set("record", target.record_id);
      }
    }
    const clients = await self.clients.matchAll({ type: "window" });
    const workspace = clients.find((client) => new URL(client.url).origin === url.origin);
    if (workspace) {
      try {
        await workspace.focus();
        if (target) workspace.postMessage({ type: "bi3li.push.open", path: url.pathname + url.search });
        return;
      } catch { /* The client may have closed while the lookup was running. */ }
    }
    await self.clients.openWindow(url.href);
  })());
});
