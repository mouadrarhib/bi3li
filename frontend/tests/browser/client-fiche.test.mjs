import assert from "node:assert/strict";
import { Buffer } from "node:buffer";
import { mkdir } from "node:fs/promises";
import { join } from "node:path";
import { env } from "node:process";
import { after, before, test } from "node:test";
import { URL } from "node:url";
import { chromium } from "playwright-core";
import { preview } from "vite";

const id = (n) => `00000000-0000-0000-0000-${String(n).padStart(12, "0")}`;
const first = id(101), second = id(102), sourceId = id(103), accountId = id(104);
const at = "2026-01-07T12:00:00Z";
const account = { id: accountId, phone_number: "+12025550100", display_name: "Ventes", is_active: true };
const queueModel = id(301), queueLabel = id(302), queueTask = id(303);
const source = { message_id: sourceId, part: "text", revision: 1, excerpt: "J’habite à Rabat.", timestamp: at, speaker: "customer", mode: "explicit" };

test("Notifications update live and preserve a draft and Client Fiche edit", async (t) => {
  const { page, dialog, notify, reconnect, records, sends, messageReads } =
    await inbox(t, { width: 390, notifications: true });
  const bell = page.getByRole("button", { name: "Notifications", exact: true });
  const center = page.getByRole("dialog", { name: "Notifications", exact: true });
  const draft = page.getByRole("textbox", { name: "Message", exact: true });
  const count = (text) => center.getByText(text, { exact: true }).waitFor();
  await draft.fill("Mon brouillon reste disponible.");
  await bell.click();
  await center.getByText("Rappel bloqué · Autorisation refusée").waitFor();
  await count("1 non lue");
  await center.getByRole("button", { name: "Marquer lue", exact: true }).click();
  await count("0 non lues");
  await center.getByRole("button", { name: "Non lues", exact: true }).click();
  await center.getByText("Aucune notification non lue.").waitFor();
  await center.getByRole("button", { name: "Toutes", exact: true }).click();
  await center.getByRole("button", { name: "Marquer non lue", exact: true }).click();
  await count("1 non lue");
  await center.getByRole("button", { name: "Tout marquer comme lu" }).click();
  await count("0 non lues");
  assert.equal(records.get(first).sales.records[0].entry.status, "scheduled");
  notify(1);
  await count("1 non lue");
  await center.getByRole("link", { name: /Rappel de financement/ }).click();
  await dialog.locator("[data-action-target]").getByRole("button", { name: "Modifier : Rappel de financement" }).click();
  const edit = dialog.getByRole("form", { name: "Modifier une action" });
  const notes = edit.getByRole("textbox", { name: /Notes/ });
  await notes.fill("Édition locale");
  const readsBeforeNotification = messageReads.length;
  const refresh = page.waitForResponse((response) => response.url().endsWith("/api/v1/notifications/unread"));
  notify(2);
  await refresh;
  assert.equal(await notes.inputValue(), "Édition locale");
  assert.equal(messageReads.length, readsBeforeNotification);
  await edit.getByRole("button", { name: "Fermer l’édition" }).click();
  await dialog.getByRole("button", { name: "Fermer le dossier" }).click();
  assert.equal(await draft.inputValue(), "Mon brouillon reste disponible.");
  await page.getByRole("button", { name: "Retour aux notifications" }).click();
  await count("2 non lues");
  reconnect();
  notify(3, false);
  await count("3 non lues");
  await center.getByRole("button", { name: "Fermer les notifications" }).click();
  assert.equal(await draft.inputValue(), "Mon brouillon reste disponible.");
  assert.deepEqual(sends, []);
});

test("The installable worker caches only public icons and opens an authorized push target", async (t) => {
  const { page } = await inbox(t, { width: 390, notifications: true });
  const context = page.context();
  const endpoint = "https://web.push.apple.com/synthetic";
  const delivery = id(770);
  let permitted = true;
  let lookups = 0;
  await context.route("**/api/v1/notifications/push/target", async (route) => {
    assert.deepEqual(route.request().postDataJSON(), { id: delivery, endpoint });
    assert.equal(route.request().headers()["origin"], origin);
    lookups++;
    await route.fulfill(permitted ? {
      json: { kind: "callback_due", conversation_id: first, record_id: id(799) },
    } : { status: 404, json: { detail: "Notification unavailable" } });
  });
  const manifest = await (await context.request.get(`${origin}/manifest.webmanifest`)).json();
  assert.equal(manifest.display, "standalone");
  assert.equal(manifest.start_url, "/conversations");
  assert.equal(manifest.scope, "/");
  for (const { src, sizes } of manifest.icons) {
    const image = await (await context.request.get(`${origin}${src}`)).body();
    const [width, height] = sizes.split("x").map(Number);
    assert.equal(image.readUInt32BE(16), width);
    assert.equal(image.readUInt32BE(20), height);
  }
  await page.waitForFunction(() => !!globalThis.navigator.serviceWorker.controller);
  const worker = context.serviceWorkers()[0];
  await worker.evaluate((url) => {
    globalThis.registration.pushManager.getSubscription = async () => ({ endpoint: url });
    // Simulate the OS tray while keeping worker push/lookup/click handlers real.
    const tray = new Map();
    globalThis.registration.showNotification = async (title, options) => {
      tray.set(options.tag, { title, ...options, close: () => tray.delete(options.tag) });
    };
    globalThis.registration.getNotifications = async () => [...tray.values()];
  }, endpoint);
  await page.evaluate(async () => {
    const image = new globalThis.Image();
    image.src = "/pwa/icon-192.png";
    await image.decode();
    await globalThis.fetch("/api/v1/notifications");
  });
  const cached = await worker.evaluate(async () => {
    const cache = await globalThis.caches.open("bi3li-public-icons-v1");
    return (await cache.keys()).map((request) => new URL(request.url).pathname);
  });
  assert.deepEqual(cached, ["/pwa/icon-192.png"]);

  const push = () => worker.evaluate((identifier) => new Promise((resolve, reject) => {
    const event = new globalThis.Event("push");
    Object.assign(event, {
      data: { json: () => ({ id: identifier }) },
      waitUntil: (work) => work.then(resolve, reject),
    });
    globalThis.dispatchEvent(event);
  }), delivery);
  await push();
  await push();
  const shown = await worker.evaluate(async () => (await globalThis.registration.getNotifications())
    .map(({ title, body, tag }) => ({ title, body, tag })));
  assert.deepEqual(shown, [{
    title: "Bi3Li", body: "Rappel téléphonique à échéance", tag: `bi3li-push-${delivery}`,
  }]);
  await worker.evaluate(async () => {
    const [client] = await globalThis.clients.matchAll({ type: "window" });
    // Only the OS can grant focus activation. Keep the real client postMessage.
    Object.getPrototypeOf(client).focus = async () => client;
    const [notification] = await globalThis.registration.getNotifications();
    await new Promise((resolve, reject) => {
      const event = new globalThis.Event("notificationclick");
      Object.assign(event, { notification, waitUntil: (work) => work.then(resolve, reject) });
      globalThis.dispatchEvent(event);
    });
  });
  await page.waitForURL(`**/conversations/${first}?action=fiche_sales_record&record=${id(799)}`);
  await page.getByRole("dialog", { name: "Dossier de conversation" }).waitFor();
  permitted = false;
  await push();
  assert.equal(await worker.evaluate(async () => (await globalThis.registration.getNotifications()).length), 0);
  assert.equal(lookups, 4);
});

test("Mobile notification permission and the device preference change only after an explicit tap", async (t) => {
  const { page, pushState } = await inbox(t, { width: 390, mobilePush: true });
  const bell = page.getByRole("button", { name: "Notifications", exact: true });
  await bell.click();
  const settings = page.getByRole("region", { name: "Notifications sur cet appareil" });
  const enable = settings.getByRole("button", { name: "Activer", exact: true });
  await enable.waitFor();
  assert.deepEqual(pushState.writes, []);
  assert.equal(await page.evaluate(() => globalThis.pushPermissionRequests), 0);
  await enable.click();
  await settings.getByText("Activées pour cette session.").waitFor();
  assert.deepEqual(pushState.writes, ["PUT"]);
  assert.equal(await page.evaluate(() => globalThis.pushPermissionRequests), 1);
  await settings.getByRole("button", { name: "Désactiver", exact: true }).click();
  await enable.waitFor();
  assert.deepEqual(pushState.writes, ["PUT", "DELETE"]);
});

for (const width of [360, 390, 430, 768, 1440]) {
  test(`Inbox and Resources fit ${width}px with reachable navigation`, async (t) => {
    const { page } = await inbox(t, { width });
    await page.goto(`${origin}/conversations`);
    const nav = page.getByRole("navigation", { name: "Workspace" });
    await nav.getByRole("link", { name: "Inbox" }).waitFor();
    assert.equal(await page.locator("html").evaluate((root) => root.scrollWidth), width);
    for (const control of await nav.getByRole("link").all()) {
      const box = await control.boundingBox();
      assert.ok(box && box.width >= 44 && box.height >= 44);
    }
    await nav.getByRole("link", { name: "Resources" }).click();
    const search = page.getByRole("searchbox", { name: "Search resources" });
    await search.waitFor();
    await search.fill("Documentation");
    if (width === 390) {
      await page.setViewportSize({ width, height: 500 });
      await page.locator("html[data-workspace-keyboard]").waitFor({ state: "attached" });
      assert.ok(await nav.isHidden());
      assert.ok(await search.isVisible());
      await search.blur();
      await page.setViewportSize({ width, height: 820 });
    }
    assert.equal(await page.locator("html").evaluate((root) => root.scrollWidth), width);
    await nav.getByRole("link", { name: "Inbox" }).click();
    await page.waitForURL("**/conversations");
  });
}

for (const width of [360, 390, 430, 768, 1440]) {
  for (const theme of ["light", "dark"]) {
    test(`Notifications fit ${width}px in ${theme} mode`, async (t) => {
      const { page } = await inbox(t, { width, theme, notifications: true });
      const bell = page.getByRole("button", { name: "Notifications", exact: true });
      const target = await bell.boundingBox();
      assert.ok(target && target.height >= 44 && target.width >= 44);
      await bell.click();
      const center = page.getByRole("dialog", { name: "Notifications", exact: true });
      await center.getByText("Rappel de financement", { exact: true }).waitFor();
      const layout = await center.evaluate((element) => ({
        width: globalThis.document.documentElement.scrollWidth,
        left: element.getBoundingClientRect().left, right: element.getBoundingClientRect().right,
        dialogWidth: element.scrollWidth, dialogClientWidth: element.clientWidth,
      }));
      assert.equal(layout.width, width);
      assert.ok(layout.left >= 0 && layout.right <= width);
      assert.equal(layout.dialogWidth, layout.dialogClientWidth);
      const screenshotDir = env.BI3LI_NOTIFICATION_SCREENSHOTS;
      if (screenshotDir && (width === 390 || width === 1440)) {
        await mkdir(screenshotDir, { recursive: true });
        await page.evaluate(() => globalThis.document.fonts.ready);
        await page.screenshot({ path: join(screenshotDir, `notifications-${width}-${theme}.png`) });
      }
    });
  }
}

test("Pilotage keeps exact counts, restores its position, and reuses the existing resolution controls", async (t) => {
  const { page, dialog, queueQueries, setExternalAction, event, reconnect, failQueue } =
    await inbox(t, { pilotage: true, width: 390 });
  const heading = page.getByRole("heading", { name: /File d’actions/ });
  const more = page.getByRole("button", { name: "Afficher plus d’actions" });
  const back = page.getByRole("link", { name: "Retour au pilotage" });
  const waitCount = (total) => page.getByRole("heading", { name: `File d’actions ${total} actions` }).waitFor();
  await waitCount(9);
  await page.getByRole("button", { name: "Filtres", exact: true }).click();
  const accountFilter = page.getByLabel("Compte WhatsApp");
  assert.equal(await accountFilter.getByRole("option").first().textContent(), "Tous les comptes");
  await accountFilter.selectOption({ label: "+1 ••• ••• 0100" });
  await page.getByLabel("Étiquette").selectOption(queueLabel);
  await page.getByRole("combobox", { name: "Modèle", exact: true }).selectOption(queueModel);
  await page.getByLabel("Étape de vente").selectOption("proposal");
  await page.getByLabel("Type d’action").selectOption("callback");
  await page.getByRole("heading", { name: "File d’actions 1 action" }).waitFor();
  assert.deepEqual(queueQueries.at(-1), {
    account_id: accountId, label_id: queueLabel, model_id: queueModel,
    sales_stage: "proposal", action_type: "callback",
  });
  await page.getByText("Rappel bloqué · Autorisation refusée").waitFor();
  await page.getByLabel("Type d’action").selectOption("");
  await waitCount(9);
  const filterURL = page.url();
  await more.click();
  const task = page.getByRole("link", { name: /Confirmer la disponibilité/ });
  await task.scrollIntoViewIfNeeded();
  assert.equal(await heading.innerText(), "File d’actions 9 actions");
  assert.equal(queueQueries.at(-1).cursor, "next");
  const scroll = page.locator(".commercial-main");
  const top = await scroll.evaluate((element) => element.scrollTop);
  assert.ok(top > 0);
  await task.click();
  assert.equal(new URL(page.url()).pathname, `/conversations/${first}`);
  const editor = dialog.getByRole("button", { name: "Modifier : Confirmer la disponibilité" });
  await editor.waitFor();
  assert.equal(await editor.evaluate((element) => element.closest("li").hasAttribute("data-action-target")), true);
  await editor.click();
  const form = dialog.getByRole("form", { name: "Modifier une action" });
  await form.getByLabel("Statut").selectOption("completed");
  await form.getByRole("button", { name: "Enregistrer" }).click();
  await dialog.getByText("Terminé · Suivi commercial", { exact: false }).waitFor();
  await dialog.getByRole("button", { name: "Fermer le dossier" }).click();
  await back.click();
  await waitCount(8);
  assert.equal(page.url(), filterURL);
  assert.ok(Math.abs(await scroll.evaluate((element) => element.scrollTop) - top) < 100);
  await page.getByRole("link", { name: /Demande pour trois véhicules/ }).click();
  await dialog.locator("[data-action-target] details[open] > summary").waitFor();
  await dialog.getByRole("button", { name: "Fermer le dossier" }).click();
  await back.click();
  await waitCount(8);
  await page.getByRole("link", { name: /Financement demandé/ }).click();
  const assistance = page.getByRole("dialog", { name: "Assistance humaine" });
  await assistance.getByRole("button", { name: "Résoudre l’assistance" }).click();
  await assistance.getByText("Assistance résolue").waitFor();
  await assistance.getByRole("button", { name: "Fermer", exact: true }).click();
  await back.click();
  await waitCount(7);
  setExternalAction(false);
  event();
  await waitCount(6);
  await page.getByRole("link", { name: "Pilotage", exact: true }).click();
  assert.equal(new URL(page.url()).search, "");
  failQueue(true);
  await page.reload();
  await page.getByRole("alert").getByText("Impossible de charger les actions.").waitFor();
  assert.equal(await page.getByLabel("Nombre indisponible").count(), 4);
  failQueue(false);
  await page.getByRole("button", { name: "Réessayer", exact: true }).click();
  await waitCount(6);
  const beforeReconnect = queueQueries.length;
  const reload = page.waitForResponse((response) => response.url().includes("/api/v1/commercial/actions"));
  reconnect();
  setExternalAction(true);
  await reload;
  await waitCount(7);
  await page.locator(".commercial-sync").waitFor({ state: "hidden" });
  assert.ok(queueQueries.length > beforeReconnect);
  await page.goto(`${origin}/conversations/${first}?action=assistance&record=999`);
  await assistance.getByText(/Cette demande d’assistance n’est plus disponible/).waitFor();
  assert.equal(await assistance.getByRole("button", { name: "Résoudre l’assistance" }).count(), 0);
});

test("Activité commerciale filters the period, opens paginated records, and keeps the operational queue", async (t) => {
  const { page, dialog, summaryQueries, failSummary } = await inbox(t, { width: 390, pilotage: true });
  await page.getByRole("heading", { name: "File d’actions 9 actions" }).waitFor();
  assert.equal(summaryQueries.length, 0);
  await page.getByRole("link", { name: "Activité commerciale", exact: true }).click();
  await page.getByRole("button", { name: "Nouveaux clients 2" }).waitFor();
  await page.getByLabel("Période d’activité").selectOption("custom");
  await page.getByRole("button", { name: "Messages non lus 4" }).waitFor();
  await page.getByLabel("Du", { exact: true }).fill("2025-02-01");
  await page.getByLabel("Au", { exact: true }).fill("2025-02-02");
  await page.getByRole("button", { name: "Appliquer" }).click();
  await page.getByRole("button", { name: "Nouveaux clients 0" }).waitFor();
  await page.getByRole("button", { name: "Filtres", exact: true }).click();
  await page.getByLabel("Compte WhatsApp").selectOption(accountId);
  await page.getByRole("button", { name: "Messages non lus 4" }).waitFor();
  assert.deepEqual(summaryQueries.at(-1), {
    account_id: accountId, period: "custom", start_date: "2025-02-01", end_date: "2025-02-02",
  });
  await page.getByRole("button", { name: "Proposition 2" }).click();
  const details = page.getByRole("dialog", { name: "Proposition" });
  await details.getByText("2 au total").waitFor();
  await details.getByRole("button", { name: "Afficher plus de résultats" }).click();
  await details.getByRole("link", { name: /Amine/ }).waitFor();
  await details.getByRole("link", { name: /Sara/ }).click();
  assert.match(page.url(), /[?&]action=fiche_project&/);
  await dialog.locator("[data-action-target]").getByRole("heading", { name: "Projet d’achat 1" }).waitFor();
  await dialog.getByRole("button", { name: "Fermer le dossier" }).click();
  await page.getByRole("link", { name: "Retour au pilotage" }).click();
  await details.getByText("2 au total").waitFor();
  assert.equal(new URL(page.url()).searchParams.get("start_date"), "2025-02-01");
  await details.getByRole("button", { name: "Fermer le détail" }).click();
  await page.getByRole("link", { name: "À traiter", exact: true }).click();
  await page.getByRole("heading", { name: "File d’actions 9 actions" }).waitFor();
  failSummary(true);
  await page.getByRole("link", { name: "Activité commerciale", exact: true }).click();
  await page.getByText("Activité commerciale indisponible.").waitFor();
  assert.ok(await page.getByLabel("Nombre indisponible").count() > 0);
  failSummary(false);
  await page.getByRole("button", { name: "Réessayer" }).click();
  await page.getByRole("button", { name: "Proposition 2" }).waitFor();
});

for (const width of [360, 390, 430, 768, 1440]) {
  for (const theme of ["light", "dark"]) {
    test(`Pilotage fits ${width}px in ${theme} mode`, async (t) => {
      const { page } = await inbox(t, { width, theme, pilotage: true });
      await page.getByRole("heading", { name: "File d’actions 9 actions" }).waitFor();
      const layout = await page.evaluate(() => ({
        width: globalThis.document.documentElement.scrollWidth,
        queueWidth: globalThis.document.querySelector(".commercial-main").scrollWidth,
        queueClientWidth: globalThis.document.querySelector(".commercial-main").clientWidth,
        nav: [...globalThis.document.querySelectorAll(".workspace-nav a")].map((link) => ({
          width: link.getBoundingClientRect().width, height: link.getBoundingClientRect().height,
        })),
      }));
      assert.equal(layout.width, width);
      assert.equal(layout.queueWidth, layout.queueClientWidth);
      assert.equal(layout.nav.length, 4);
      assert.ok(layout.nav.every((target) => target.width >= 44 && target.height >= 44));
      const screenshotDir = env.BI3LI_COMMERCIAL_SCREENSHOTS;
      if (screenshotDir && (width === 390 || width === 1440)) {
        await mkdir(screenshotDir, { recursive: true });
        await page.evaluate(() => globalThis.document.fonts.ready);
        await page.screenshot({ path: join(screenshotDir, `pilotage-${width}-${theme}.png`) });
      }
      if (width < 768) {
        await page.getByRole("button", { name: "Filtres", exact: true }).click();
        const expanded = await page.locator(".commercial-main").evaluate((main) => [main.scrollWidth, main.clientWidth]);
        assert.equal(expanded[0], expanded[1]);
      }
      await page.getByRole("link", { name: "Activité commerciale", exact: true }).click();
      await page.getByRole("button", { name: "Proposition 2" }).waitFor();
      const reportingLayout = await page.locator(".commercial-main").evaluate((main) => ({
        width: main.scrollWidth, client: main.clientWidth,
        buttons: [...main.querySelectorAll(".activity-indicators button")].map((button) => button.getBoundingClientRect().height),
      }));
      assert.equal(reportingLayout.width, reportingLayout.client);
      assert.ok(reportingLayout.buttons.every((height) => height >= 44));
      if (screenshotDir && (width === 390 || width === 1440)) {
        await page.locator(".commercial-main").evaluate((main) => main.scrollTo(0, 0));
        await page.screenshot({ path: join(screenshotDir, `pilotage-activity-${width}-${theme}.png`) });
      }
    });
  }
}
function addSales(record) {
  record.sales = {
    summary: {
      identity: record.profile.filter((field) => ["first_name", "last_name"].includes(field.field)).map((field) => field.id),
      projects: record.opportunities.map((project) => ({
        id: project.id, fields: project.fields.map((field) => field.id), signals: [],
        vehicles: project.vehicles.slice(0, 2).map((vehicle) => ({
          id: vehicle.id, fields: vehicle.fields.filter((field) => field.value !== null).map((field) => field.id),
        })),
      })),
      historical_vehicle_count: 1, disputed_count: 1,
    },
    missing: [{ field: "payment_method", opportunity_id: record.opportunities[0].id, vehicle_id: null, status: "unknown" }],
    reported_missing_event_ids: [], unanswered_event_ids: record.unanswered_questions.map((item) => item.id),
    records: [], callback_permission: true,
    recommendation: { kind: "callback", opportunity_id: null, field: null },
  };
}
const resource = { id: id(110), title: "Documentation Trafic", category: "Brochure", vehicle_model_id: null, created_at: at, archived: false, favorite: false };
const photo = {
  id: id(111), resource_id: resource.id, kind: "photo", title: "Photo Trafic", position: 0, mime_type: "image/png",
  filename: "trafic.png", size_bytes: 68, language: null, text: null, visibility: "customer_facing",
};
const png = Buffer.from("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jf2sAAAAASUVORK5CYII=", "base64");
const owner = (kind, key, parent = null) => ({ kind, id: key, opportunity_id: parent });
const field = (target, name, value, extra = {}) => ({
  id: `${target.kind}:${target.id}:${name}`, owner: target, field: name, value,
  currency: null, status: value === null ? "unknown" : "explicit", evidence: null, editable: target.kind !== "contact",
  locked: false, intelligence: null, recorded_at: null, conflicting_observation_ids: [],
  budget_range_conflict: false, verification_reference: null, ...extra,
});
const event = (target, kind, number, extra = {}) => ({
  id: id(number), owner: target, kind, content: null, action: null, allowed: null,
  suggested_at: null, appointment_at: null, evidence: source, ...extra,
});

function fixture(conversation, sara = true) {
  const customer = owner("conversation", conversation);
  const whatsapp = owner("contact", id(sara ? 112 : 113));
  const plan = owner("opportunity", id(114));
  const alternative = owner("opportunity", id(115));
  const vehicle = (number, model, use, quantity, deposit, historical = false) => {
    const target = owner("vehicle", id(number), plan.id);
    return {
      id: target.id, evidence: source,
      fields: [
        field(target, "model", model, { status: historical ? "historical" : "explicit" }),
        field(target, "quantity", quantity), field(target, "intended_usage", use),
        field(target, "desired_options", number === 116 ? ["Climatisation", "Caméra de recul"] : []),
      ],
      financing: [field(target, "down_payment", deposit, { currency: "MAD" })],
      follow_up_fields: [],
    };
  };
  const profile = sara ? [
    field(customer, "first_name", "Sara"), field(customer, "last_name", "El Mansouri"),
    field(customer, "city", "Rabat", { evidence: source, conflicting_observation_ids: [id(120)], status: "disputed" }),
    field(customer, "profession", "Responsable logistique"),
    field(customer, "bank_relationship", "Banque Sillage"),
  ] : [field(customer, "first_name", "Amine"), field(customer, "city", null)];
  return {
    conversation_id: conversation, revision: sara ? 5 : 0,
    contact: { fields: [
      field(whatsapp, "profile_name", sara ? "Sara E." : "Amine", { status: "provider_metadata" }),
      field(whatsapp, "phone_number", "+12025550101", { status: "provider_metadata" }),
    ] },
    profile,
    opportunities: sara ? [
      {
        id: plan.id, evidence: source, fields: [
          field(plan, "quantity", 3), field(plan, "intended_usage", "Renouvellement de flotte"),
          field(plan, "purchase_timeline", "2026-02-18"), field(plan, "sales_stage", "proposal"),
          field(plan, "financing_eligibility", "needs_review"),
        ],
        financing: [field(plan, "payment_method", "financing"), field(plan, "budget_max", 350000, { currency: "MAD" })],
        follow_up_fields: [field(plan, "next_action", "Rappeler pour le devis")],
        vehicles: [vehicle(116, "Renault Trafic", "Transport d’équipe", 2, "25000.00"),
          vehicle(117, "Renault Express", "Livraison", 1, "15000.00"),
          vehicle(118, "Renault Master", "Livraison", null, null, true)],
      },
      { id: alternative.id, evidence: source, fields: [field(alternative, "intended_usage", "Véhicule de service")],
        financing: [field(alternative, "payment_method", "cash")], vehicles: [], follow_up_fields: [] },
    ] : [],
    qualification: sara ? [event(plan, "within_30_days", 130)] : [],
    sales_progress: sara ? [event(plan, "agreed_appointment", 131, { appointment_at: "2026-02-18T14:00:00Z" })] : [],
    quotations: sara ? [{ id: id(132), owner: plan, status: "open", request: event(plan, "quotation_request", 133),
      outcome: null, historical: false }] : [],
    follow_up: sara ? [event(plan, "call_requested", 134),
      event(plan, "missing_information", 135, { content: "Justificatif de revenus" })] : [],
    follow_up_fields: [],
    unanswered_questions: sara ? [event(plan, "unanswered_question", 136, { content: "Quel est le délai de livraison ?" })] : [],
    other_events: [], history: [],
  };
}

let browser, server, origin;
before(async () => {
  server = await preview({ configFile: false, preview: { host: "127.0.0.1", port: 0 } });
  origin = `http://127.0.0.1:${server.httpServer.address().port}`;
  browser = await chromium.launch();
});
after(async () => {
  await browser?.close();
  await server?.close();
});

async function inbox(t, { width = 1440, theme = "light", fail = false, delayFirst = false, pilotage = false,
  notifications = false, mobilePush = false } = {}) {
  const page = await browser.newPage({
    viewport: { width, height: width < 768 ? 820 : 900 }, hasTouch: width < 768, colorScheme: theme,
    reducedMotion: "reduce",
  });
  t.after(() => page.close());
  page.setDefaultTimeout(6000);
  const pushState = { enabled: false, writes: [] };
  if (mobilePush) {
    await page.addInitScript(() => {
      let subscription;
      let permission = "default";
      Object.defineProperty(globalThis.Notification, "permission", { get: () => permission });
      globalThis.pushPermissionRequests = 0;
      globalThis.PushManager.prototype.getSubscription = async () => subscription ?? null;
      globalThis.PushManager.prototype.subscribe = async (options) => {
        globalThis.pushPermissionRequests++;
        permission = "granted";
        subscription = {
          endpoint: "https://web.push.apple.com/synthetic",
          options: { applicationServerKey: options.applicationServerKey.buffer },
          toJSON: () => ({
            endpoint: "https://web.push.apple.com/synthetic", keys: { p256dh: "key", auth: "secret" },
          }),
          unsubscribe: async () => { subscription = undefined; return true; },
        };
        return subscription;
      };
    });
  }
  const records = new Map([[first, fixture(first)], [second, fixture(second, false)]]);
  let socket, connections = 0;
  const sends = [], forbidden = [], reads = [], chatReads = [], messageReads = [], updates = [], search = [];
  let assistance = null;
  let failQueue = false;
  let summaryUnavailable = false;
  let externalAction = true;
  const queueQueries = [];
  const summaryQueries = [];
  const notices = [];
  let notificationEventId = 850;
  if (notifications) {
    const fiche = records.get(first);
    addSales(fiche);
    const entry = { kind: "task", action: "callback", title: "Rappel de financement",
      opportunity_id: id(114), notes: null, status: "scheduled", due_at: at };
    fiche.sales.records.push({ id: queueTask, entry, history: [{ entry, recorded_at: at }] });
    notices.push({
      id: id(800), kind: "callback_due", customer: "Sara El Mansouri", account: "Ventes",
      title: entry.title, conversation_id: first, control: "fiche_sales_record", record_id: queueTask,
      published_at: at, due_at: at, read_at: null, state: "active", call_status: "refused",
    });
  }
  const signalNotifications = () => socket.send(JSON.stringify({
    type: "notifications.updated", data: {}, timestamp: at, event_id: id(notificationEventId++),
  }));
  if (pilotage) {
    const fiche = records.get(first);
    addSales(fiche);
    const entry = { kind: "task", action: "follow_up", title: "Confirmer la disponibilité",
      opportunity_id: id(114), notes: null, status: "pending", due_at: null };
    fiche.sales.records.push({ id: queueTask, entry, history: [{ entry, recorded_at: at }] });
    assistance = { status: "active", revision: 1, opened_at: at,
      triggers: [{ message_id: sourceId, reason: "financing_requested", revision: 1, created_at: at }] };
  }
  let release;
  const hold = new Promise((resolve) => { release = resolve; });
  t.after(release);
  await page.routeWebSocket("**/api/v1/ws", (route) => { socket = route; connections++; });
  await page.route("**/*", async (route) => {
    const req = route.request();
    const url = new URL(req.url());
    if (url.origin !== origin) return route.abort();
    const path = url.pathname;
    if (!path.startsWith("/api/v1/")) return route.continue();
    const json = (value, status = 200) => route.fulfill({ json: value, status });
    const list = (items, next_cursor = null) => json({ items, next_cursor, has_more: Boolean(next_cursor) });
    const details = (conversation) => ({
      id: conversation, status: "open", read_version: 3, unread_count: 0, last_message: null,
      last_message_at: at, whatsapp_account: account,
      contact: { profile_name: conversation === first ? "Sara E." : "Amine", phone_number: "+12025550101" },
      assistance: conversation === first ? assistance : null,
    });
    const message = (message_id, content) => ({ id: message_id, direction: "inbound", message_type: "text", content,
      attachments: [], status: "received", idempotency_key: null, message_timestamp: at, reply_to: null, reply_to_id: null });
    if (path === "/api/v1/auth/me") return json({ id: id(100), email: "ventes@example.test", full_name: "Conseiller Bi3Li" });
    if (path === "/api/v1/notifications/push/status") return json({
      enabled: pushState.enabled, public_key: mobilePush ? "A".repeat(87) : null,
      session_id: id(800), user_id: id(100),
    });
    if (mobilePush && path === "/api/v1/notifications/push/subscription") {
      assert.equal(req.postDataJSON().session_id, id(800));
      pushState.writes.push(req.method());
      pushState.enabled = req.method() === "PUT";
      return route.fulfill({ status: 204 });
    }
    if (path === "/api/v1/notifications/unread") return json({ unread: notices.filter((row) => !row.read_at).length });
    if (path === "/api/v1/notifications") {
      const unread = notices.filter((row) => !row.read_at);
      return json({ unread: unread.length, next_cursor: null,
        items: (url.searchParams.get("unread_only") === "true" ? unread : notices).slice().reverse() });
    }
    if (path === "/api/v1/notifications/read-all" && req.method() === "POST") {
      notices.forEach((row) => { row.read_at = at; });
      signalNotifications();
      return route.fulfill({ status: 204 });
    }
    const notification = notices.find((row) => path === `/api/v1/notifications/${row.id}`);
    if (notification && req.method() === "PATCH") {
      notification.read_at = req.postDataJSON().read ? at : null;
      signalNotifications();
      return route.fulfill({ status: 204 });
    }
    if (path === "/api/v1/whatsapp/accounts") return json([account]);
    if (path === "/api/v1/labels") return json([{
      id: "system:human_assistance", name: "Assistance humaine", color: "amber", kind: "system",
      customer_count: assistance?.status === "active" ? 1 : 0,
    }, ...(pilotage ? [{ id: queueLabel, name: "Flotte", kind: "custom", color: "teal", customer_count: 1 }] : [])]);
    if (path === "/api/v1/account/automatic-sending") return json({ enabled: false, test_recipient_configured: false, activity: [] });
    if (path === "/api/v1/conversations") return list([details(first), details(second)]);
    if (path === "/api/v1/resources") return json([resource]);
    if (path === "/api/v1/vehicle-models") return json(pilotage
      ? [{ id: queueModel, make: "Renault", model: "Trafic", archived: false, cover_id: null }] : []);
    if (path === "/api/v1/commercial/summary" && pilotage) {
      if (summaryUnavailable) return json({}, 503);
      const filters = Object.fromEntries(url.searchParams);
      summaryQueries.push(filters);
      const custom = filters.period === "custom";
      return json({ as_of: at, window: {
        start_date: custom ? filters.start_date : "2026-01-01", end_date: custom ? filters.end_date : "2026-01-07",
      }, activity: {
        new_customers: custom ? 0 : 2, active_conversations: custom ? 0 : 2,
        outcomes: { won: custom ? 0 : 1, lost: 0 },
      }, current: {
        unread_messages: 4, unread_conversations: 2, assistance_customers: 1, assistance_conversations: 1,
        pending_quotations: 1, documents: { requested: 1, received: 0 },
        payment_methods: { cash: 1, financing: 0, leasing: 0, other: 0, mixed: 0, unspecified: 1 },
        sales_stages: { new: 0, qualified: 0, test_drive: 0, proposal: 2, negotiation: 0, unassigned: 0 },
        vehicle_interests: [
          { bucket: `model:${queueModel}`, count: 1, label: "Renault Trafic" },
          { bucket: "unknown", count: 1, label: null },
        ],
      } });
    }
    if (path === "/api/v1/commercial/summary/sales_stages" && pilotage) {
      const cursor = url.searchParams.get("cursor");
      return json({ metric: "sales_stages", bucket: url.searchParams.get("bucket"), total: 2,
        next_cursor: cursor ? null : "detail-next", items: [{
          id: cursor ? "row-b" : "row-a", customer: { profile_name: cursor ? "Amine" : "Sara E." },
          account, label: null, recorded_at: null, count: 1,
          conversation_id: first, control: "fiche_project", record_id: id(114),
        }] });
    }
    if (path === "/api/v1/commercial/actions" && pilotage) {
      if (failQueue) return json({}, 503);
      const params = url.searchParams;
      queueQueries.push(Object.fromEntries(params));
      const project = { id: id(114), sales_stage: "proposal",
        vehicles: [{ id: id(116), model: "Renault Trafic", model_id: queueModel }] };
      const make = (number, action_type, priority, title, overrides = {}) => ({
        id: `action:${number}`, customer: { id: id(112), profile_name: "Sara El Mansouri", phone_number: "+12025550101" },
        account, conversation_id: first, action_type, priority, title, project, vehicle_id: null,
        due_at: priority === "undated" ? null : priority === "overdue" ? "2026-01-06T17:00:00Z"
          : priority === "today" ? "2026-01-07T14:00:00Z" : "2026-01-12T09:30:00Z",
        assistance_reasons: [], callback_permission: null,
        navigation: { path: `/conversations/${first}`, control: "fiche_sales_record", record_id: id(number) },
        ...overrides,
      });
      const rows = [
        make(310, "callback", "overdue", "Rappeler au sujet du financement", {
          callback_permission: { status: "refused", blocked: true, reason: "permission_refused" },
        }),
        make(311, "quotation", "today", "Préparer le devis flotte"),
        ...(assistance.status === "active" ? [make(312, "assistance", "undated", null, {
          project: null, assistance_reasons: ["financing_requested"],
          navigation: { path: `/conversations/${first}`, control: "assistance", record_id: "1" },
        })] : []),
        make(132, "quotation_request", "undated", "Demande pour trois véhicules", {
          navigation: { path: `/conversations/${first}`, control: "fiche_quotation", record_id: id(132) },
        }),
        ...(records.get(first).sales.records[0].entry.status === "pending"
          ? [make(303, "follow_up", "undated", "Confirmer la disponibilité")] : []),
        make(313, "await_information", "undated", "Confirmer le montant de l’apport"),
        make(314, "document_receipt", "undated", "Justificatif de revenus"),
        ...(externalAction ? [make(315, "document_verification", "undated", "Contrôler le dossier de financement")] : []),
        make(316, "follow_up", "upcoming", "Faire le point sur la livraison"),
      ].filter((action) => !params.has("action_type") || action.action_type === params.get("action_type"));
      const cursor = params.get("cursor");
      return json({
        as_of: at, timezone: "Africa/Casablanca", items: cursor ? rows.slice(4) : rows.slice(0, 4),
        next_cursor: !cursor && rows.length > 4 ? "next" : null,
        counts: { total: rows.length, by_priority: Object.fromEntries(
          ["overdue", "today", "undated", "upcoming"].map((priority) => [priority, rows.filter((item) => item.priority === priority).length]),
        ) },
      });
    }
    if (path.endsWith("/picker/groups")) {
      search.push(url.searchParams.get("q"));
      return json([{ resource, item_count: 1, photo_count: 1 }]);
    }
    if (path === "/api/v1/resources/picker") return json([{ resource, item: photo, last_sent_at: null }]);
    if (path.endsWith("/vehicle") && path.includes("/picker/")) return json({ vehicle_model_id: null });
    if (path.includes(photo.id) && /preview|thumbnail/.test(path)) return route.fulfill({ contentType: "image/png", body: png });
    const match = path.match(/^\/api\/v1\/conversations\/([^/]+)(.*)$/);
    const [, conversation, suffix] = match ?? [];
    if (records.has(conversation)) {
      const record = records.get(conversation);
      if (suffix === "/prepared-reply") return json({ status: "idle" });
      if (pilotage && suffix === "/assistance/resolve" && req.method() === "POST") {
        assert.equal(req.postDataJSON().revision, assistance.revision);
        assistance = { ...assistance, status: "resolved", revision: assistance.revision + 1 };
        return json(assistance);
      }
      if (suffix === "") { chatReads.push(conversation); return json(details(conversation)); }
      if (suffix === "/messages" && req.method() === "GET") {
        messageReads.push(conversation);
        if (url.searchParams.get("cursor")) return list([message(sourceId, "J’habite à Rabat.")]);
        return list([message(id(138), "Bonjour, je souhaite un devis.")], conversation === first ? "older" : null);
      }
      if (suffix === "/messages/resource" && req.method() === "POST") {
        sends.push(req.postDataJSON());
        return json({ id: id(139), conversation_id: conversation, whatsapp_message_id: "mock",
          idempotency_key: req.headers()["idempotency-key"], message_timestamp: at, status: "sent" }, 201);
      }
      if (suffix === "/fiche") {
        reads.push(conversation);
        if (fail) { fail = false; return json({ detail: "Unavailable" }, 503); }
        if (delayFirst && conversation === first) await hold;
        return json(record);
      }
      if (suffix === "/fiche/sales" && record.sales) {
        assert.equal(req.method(), "POST");
        const body = req.postDataJSON();
        if (body.expected_revision !== record.revision) return json({ detail: "Stale" }, 409);
        const existing = record.sales.records.find((item) => item.id === body.id);
        const history = [...existing?.history ?? [], { entry: body.entry, recorded_at: at }];
        const saved = { id: existing?.id ?? id(190 + record.revision), entry: body.entry, history };
        record.sales.records = [...record.sales.records.filter((item) => item.id !== saved.id), saved];
        record.revision++;
        return json({ id: saved.id, revision: record.revision });
      }
      const edit = suffix.match(/^\/fiche\/fields\/([^/]+)(\/history)?$/);
      if (edit) {
        const scoped = record.opportunities.flatMap((project) => [
          ...project.fields, ...project.financing, ...project.follow_up_fields,
          ...project.vehicles.flatMap((vehicle) => [...vehicle.fields, ...vehicle.financing, ...vehicle.follow_up_fields]),
        ]);
        const current = [...record.profile, ...scoped].find((item) => item.id === decodeURIComponent(edit[1]));
        assert.ok(current);
        const changes = [{
          id: id(120), owner: current.owner, action: "correct_fact", status: "disputed", recorded_at: null,
          fact: { field: "city", value: "Salé", currency: null }, result: null, previous: null,
          evidence: { ...source, excerpt: "Je suis à Salé." }, reason: null, verification_reference: null,
        }];
        if (!edit[2]) {
          assert.equal(req.method(), "PATCH");
          const body = req.postDataJSON();
          updates.push(body);
          if (body.expected_revision !== record.revision) return json({ detail: "Stale" }, 409);
          record.revision++;
          current.locked = body.action !== "unlock";
          current.status = current.locked ? "manual_override" : "explicit";
          current.value = body.action === "unlock" ? "Rabat" : body.action === "clear" ? null : body.value;
        }
        return json({ revision: record.revision, current, history: changes });
      }
    }
    if (path.includes("analy") || path.endsWith("/reply-suggestion") || path.endsWith("/resource-recommendations")) {
      forbidden.push(path);
    }
    return json({ detail: "Not mocked" }, 404);
  });
  const open = () => page.getByRole("button", { name: "Ouvrir la fiche client" }).click();
  await page.goto(`${origin}${pilotage ? "/pilotage" : `/conversations/${first}`}`);
  const dialog = page.getByRole("dialog", { name: "Dossier de conversation" });
  return {
    page, dialog, open, records, sends, forbidden, reads, chatReads, messageReads, updates, search, release, pushState,
    queueQueries, summaryQueries,
    failQueue(value) { failQueue = value; },
    failSummary(value) { summaryUnavailable = value; },
    setExternalAction(active) { externalAction = active; records.get(first).revision++; },
    event(conversation = first) {
      socket.send(JSON.stringify({
        type: "fiche.updated", event_id: id(150 + records.get(conversation).revision),
        timestamp: at, data: { conversation_id: conversation, revision: records.get(conversation).revision },
      }));
    },
    assist() {
      assistance = {
        status: "active", revision: 1, opened_at: at,
        triggers: [{ message_id: sourceId, reason: "callback_requested", revision: 1, created_at: at }],
      };
      socket.send(JSON.stringify({
        type: "assistance.updated", event_id: id(170), timestamp: at,
        data: { conversation_id: first, revision: 1 },
      }));
    },
    reconnect() { socket.close(); },
    notify(index, send = true) {
      notices.push({
        id: id(800 + index), title: `Document de suivi ${index}`, kind: "document_verification",
        conversation_id: second, customer: "Amine", account: "Ventes", control: "fiche_sales_record",
        record_id: id(820 + index), published_at: at, due_at: null, read_at: null, state: "active", call_status: null,
      });
      if (send) signalNotifications();
    },
    connections: () => connections,
  };
}

const section = (dialog, title) => dialog.locator(".fiche-section").filter({
  has: dialog.page().getByRole("heading", { name: title, exact: true }),
});

for (const width of [360, 390, 430, 768, 1440]) {
  for (const theme of ["light", "dark"]) {
    test(`fiche fits ${width}px in ${theme} theme and preserves the conversation draft`, async (t) => {
      const { page, dialog, open, forbidden, records } = await inbox(t, { width, theme });
      addSales(records.get(first));
      const failed = theme === "light";
      records.get(first).extraction_outcome = failed ? "failed" : "partial_success";
      const draft = page.locator("#inbox-draft");
      await draft.fill("Je prépare votre devis.");
      const before = await page.locator(".inbox-chat").boundingBox();
      await open();
      await dialog.getByRole("heading", { name: "Sara El Mansouri" }).waitFor();
      await dialog.getByRole("tab", { name: "Ressources" }).click();
      await dialog.getByRole("textbox", { name: "Search resources" }).or(dialog.getByRole("searchbox")).waitFor();
      await dialog.getByRole("tab", { name: "Fiche client" }).click();
      await dialog.getByText(failed ? /L’analyse IA n’a pas abouti/ : /L’analyse IA est partielle/).waitFor();
      await section(dialog, "Résumé client").locator("summary").first().click();
      await section(dialog, "Actions et relances").locator("summary").first().click();
      await dialog.getByRole("button", { name: "Ajouter une action" }).click();
      await dialog.getByRole("textbox", { name: "Intitulé de l’action" }).waitFor();
      const box = await dialog.boundingBox();
      assert.ok(box && box.x >= 0 && box.x + box.width <= width);
      assert.equal(await dialog.evaluate((el) => el.scrollWidth <= el.clientWidth), true);
      assert.equal(await dialog.getByRole("tabpanel", { name: "Fiche client" }).evaluate((el) => el.scrollWidth <= el.clientWidth), true);
      if (width < 768) assert.equal(box.height, 820);
      assert.equal((await page.locator(".inbox-chat").boundingBox()).width, before.width);
      const screenshotDir = env.BI3LI_FICHE_SCREENSHOTS;
      if (screenshotDir && [390, 1440].includes(width)) {
        if (theme === "dark") {
          await dialog.locator("summary").filter({ hasText: /^Informations personnelles$/ }).click();
          if (width === 1440) {
            await dialog.locator("summary").filter({ hasText: /^Véhicules et besoins$/ }).click();
            await dialog.locator("summary").filter({ hasText: /^Financement$/ }).click();
          }
        }
        await mkdir(screenshotDir, { recursive: true });
        await page.screenshot({ path: join(screenshotDir, `fiche-${width}-${theme}.png`), animations: "disabled" });
      }
      await dialog.getByRole("button", { name: "Fermer le dossier" }).click();
      assert.equal(await draft.inputValue(), "Je prépare votre devis.");
      assert.deepEqual(forbidden, []);
    });
  }
}

test("manages a scheduled callback and verifies a received document without sending", async (t) => {
  const { dialog, open, records, sends, forbidden } = await inbox(t, { width: 390, theme: "dark" });
  addSales(records.get(first));
  await open();
  await section(dialog, "Résumé client").locator("summary").first().click();
  await dialog.getByText("Planifier le rappel demandé", { exact: true }).waitFor();
  await dialog.getByText("Informations à préciser", { exact: true }).waitFor();
  await dialog.getByText("Questions du client sans réponse", { exact: true }).waitFor();
  await section(dialog, "Actions et relances").locator("summary").first().click();
  await dialog.getByRole("button", { name: "Ajouter une action" }).click();
  const task = dialog.getByRole("form", { name: "Modifier une action" });
  await task.getByRole("textbox", { name: "Intitulé de l’action" }).fill("Rappel dossier");
  await task.getByLabel("Type d’action").selectOption("callback");
  await task.getByLabel("Statut").selectOption("scheduled");
  await task.getByLabel("Échéance").fill("2031-01-23T10:00");
  await task.getByRole("button", { name: "Enregistrer" }).click();
  const editTask = dialog.getByRole("button", { name: "Modifier : Rappel dossier" });
  await editTask.click();
  await task.getByLabel("Statut").selectOption("completed");
  await task.getByRole("button", { name: "Enregistrer" }).click();
  await dialog.getByText("Terminé · Rappel téléphonique").waitFor();

  await dialog.getByRole("button", { name: "Ajouter un document" }).click();
  const document = dialog.getByRole("form", { name: "Modifier un document" });
  await document.getByLabel("Nom du document").fill("Pièce professionnelle");
  await document.getByRole("button", { name: "Enregistrer" }).click();
  const editDocument = dialog.getByRole("button", { name: "Modifier : Pièce professionnelle" });
  await editDocument.click();
  assert.equal(await document.getByRole("option", { name: "Vérifié" }).count(), 0);
  await document.getByLabel("Statut").selectOption("received");
  await document.getByRole("button", { name: "Enregistrer" }).click();
  await dialog.getByText("Reçu", { exact: true }).waitFor();
  await editDocument.click();
  await document.getByLabel("Statut").selectOption("verified");
  await document.getByRole("button", { name: "Enregistrer" }).click();
  await dialog.getByText("Vérifié", { exact: true }).waitFor();
  assert.deepEqual(records.get(first).sales.records.map(({ history }) => history.map(({ entry }) => entry.status)), [
    ["scheduled", "completed"], ["requested", "received", "verified"],
  ]);
  assert.deepEqual(sends, []);
  assert.deepEqual(forbidden, []);
});

test("resource search, preview and attachment selection survive fiche tab switches", async (t) => {
  const { page, dialog, search, sends, forbidden } = await inbox(t);
  await page.getByRole("button", { name: "Resources", exact: true }).click();
  const query = dialog.getByRole("searchbox");
  await query.fill("Trafic");
  await dialog.getByRole("button", { name: "Search", exact: true }).click();
  await dialog.getByRole("button", { name: /^Documentation Trafic/ }).click();
  await dialog.getByRole("button", { name: "Preview photo" }).click();
  await dialog.getByRole("img", { name: "Photo Trafic" }).waitFor();
  await dialog.getByRole("button", { name: "Select Photo Trafic" }).click();
  await dialog.getByRole("tab", { name: "Fiche client" }).click();
  await dialog.getByRole("heading", { name: "Sara El Mansouri" }).waitFor();
  await dialog.getByRole("tab", { name: "Ressources" }).click();
  await dialog.getByText("1 selected", { exact: true }).waitFor();
  assert.equal(await query.inputValue(), "Trafic");
  assert.ok(search.includes("Trafic"));
  await dialog.getByRole("img", { name: "Photo Trafic" }).waitFor();
  await dialog.getByRole("button", { name: "Send attachment", exact: true }).click();
  await dialog.waitFor({ state: "hidden" });
  assert.equal(sends.length, 1); // Mocked by the browser route; no network send.
  assert.deepEqual(forbidden, []);
});

test("keeps an inline edit during live refresh, exposes financing owners and navigates to older evidence", async (t) => {
  const { page, dialog, open, event, records, updates, reads, chatReads, forbidden } = await inbox(t);
  await open();
  await dialog.getByRole("heading", { name: "Sara El Mansouri" }).waitFor();
  const vehicles = section(dialog, "Véhicules et besoins");
  const fleet = vehicles.locator(".fiche-project").filter({ has: page.getByRole("heading", { name: "Projet d’achat 1" }) });
  const trafic = fleet.locator(".fiche-vehicle").filter({ has: page.getByRole("heading", { name: "Renault Trafic" }) });
  const express = fleet.locator(".fiche-vehicle").filter({ has: page.getByRole("heading", { name: "Renault Express" }) });
  await fleet.getByText("Renouvellement de flotte", { exact: true }).waitFor();
  await trafic.getByText("Transport d’équipe", { exact: true }).waitFor();
  await express.getByText("Livraison", { exact: true }).waitFor();
  assert.equal(await fleet.locator(".fiche-vehicle").getByText("Renouvellement de flotte", { exact: true }).count(), 0);
  assert.equal(await express.getByText("Transport d’équipe", { exact: true }).count(), 0);
  await dialog.getByRole("heading", { name: "Renault Master" }).getByText("Historique").waitFor();
  await dialog.locator("summary").filter({ hasText: /^Financement$/ }).click();
  const financing = section(dialog, "Financement");
  await financing.getByRole("heading", { name: "Projet d’achat 2" }).waitFor();
  await financing.getByText(/350.000,00/).waitFor();
  await financing.locator(".fiche-vehicle").filter({ hasText: /Renault Trafic/ }).getByText(/25.000,00/).waitFor();
  await financing.locator(".fiche-vehicle").filter({ hasText: /Renault Express/ }).getByText(/15.000,00/).waitFor();

  const personal = section(dialog, "Informations personnelles");
  assert.equal(await personal.getByRole("button", { name: "Modifier : Téléphone WhatsApp" }).count(), 0);
  await personal.getByRole("button", { name: "Historique : Ville" }).click();
  await personal.getByText("Propositions à vérifier").waitFor();
  await personal.getByRole("button", { name: "Modifier : Ville", exact: true }).click();
  const form = personal.getByRole("form", { name: "Modifier : Ville" });
  const edit = form.getByRole("textbox", { name: "Ville", exact: true });
  await edit.fill("Meknès");
  const priorReads = reads.length;
  const priorChat = chatReads.length;
  const scroll = dialog.getByRole("tabpanel", { name: "Fiche client" });
  const top = await scroll.evaluate((node) => node.scrollTop);
  const updated = page.waitForResponse((response) =>
    response.url().endsWith(`/${first}/fiche`) && response.request().method() === "GET");
  records.get(first).revision++;
  event();
  await updated;
  assert.equal(await edit.evaluate((node) => node.ownerDocument.activeElement === node), true);
  assert.equal(await scroll.evaluate((node) => node.scrollTop), top);
  assert.equal(await edit.inputValue(), "Meknès");
  await form.getByRole("button", { name: "Enregistrer et verrouiller" }).click();
  await form.getByText(/Votre saisie est conservée/).waitFor();
  assert.ok(reads.length > priorReads);
  assert.equal(chatReads.length, priorChat);
  await form.getByRole("button", { name: "Utiliser la version actuelle" }).click();
  assert.equal(await edit.inputValue(), "Meknès");
  await form.getByRole("button", { name: "Enregistrer et verrouiller" }).click();
  await personal.getByText("Saisie manuelle · verrouillée").waitFor();
  await personal.getByRole("button", { name: "Modifier : Ville", exact: true }).click();
  await form.getByRole("button", { name: "Effacer", exact: true }).click();
  await personal.getByText("Valeur effacée", { exact: true }).waitFor();
  await personal.getByRole("button", { name: "Modifier : Ville", exact: true }).click();
  await form.getByRole("button", { name: "Déverrouiller", exact: true }).click();
  await personal.getByText("Rabat", { exact: true }).waitFor();
  assert.deepEqual(updates.map((item) => item.action), ["set", "set", "clear", "unlock"]);
  await personal.getByRole("button", { name: "Voir la source : Ville", exact: true }).click();
  await personal.getByRole("button", { name: "Voir dans la conversation" }).last().click();
  await page.locator(".inbox-message:focus").getByText("J’habite à Rabat.").waitFor();
  assert.deepEqual(forbidden, []);
});

test("recovers a missed WebSocket revision after reconnecting", async (t) => {
  const { dialog, open, records, reconnect, connections } = await inbox(t);
  await open();
  await dialog.getByText("Rabat", { exact: true }).waitFor();
  const record = records.get(first);
  record.revision++;
  record.profile.find((item) => item.field === "city").value = "Fès";
  reconnect();
  await dialog.getByText("Fès", { exact: true }).waitFor();
  assert.ok(connections() > 1);
});

test("assistance updates preserve a pending Client Fiche edit and do not reload message history", async (t) => {
  const { page, dialog, open, assist, reads, messageReads, forbidden } = await inbox(t);
  await open();
  await dialog.getByRole("button", { name: "Modifier : Ville", exact: true }).click();
  const form = dialog.getByRole("form", { name: "Modifier : Ville" });
  const input = form.getByRole("textbox", { name: "Ville", exact: true });
  await input.fill("Meknès");
  const before = { fiche: reads.length, messages: messageReads.length };
  const updated = page.waitForResponse((response) =>
    response.url().endsWith(`/conversations/${first}`));
  assist();
  await updated;
  await page.locator(".chat-assistance-trigger").waitFor();
  assert.equal(await input.evaluate((element) => element === element.ownerDocument.activeElement), true);
  assert.equal(await input.inputValue(), "Meknès");
  assert.equal(reads.length, before.fiche);
  assert.equal(messageReads.length, before.messages);
  assert.deepEqual(forbidden, []);
});

test("uses typed controls for quantity, currency, dates and stages, and summarizes current values", async (t) => {
  const { dialog, open, updates, forbidden } = await inbox(t);
  await open();
  const project = section(dialog, "Véhicules et besoins").locator(".fiche-project").first();
  const trafic = project.locator(".fiche-vehicle").filter({ hasText: /Renault Trafic/ });
  await trafic.getByRole("button", { name: "Modifier : Quantité" }).click();
  const quantity = trafic.getByRole("form", { name: "Modifier : Quantité" });
  await quantity.getByRole("spinbutton", { name: "Quantité" }).fill("4");
  await quantity.getByRole("button", { name: "Enregistrer et verrouiller" }).click();
  await trafic.getByText("Saisie manuelle · verrouillée").waitFor();

  await dialog.locator("summary").filter({ hasText: /^Financement$/ }).click();
  const finance = section(dialog, "Financement");
  await finance.getByRole("button", { name: "Modifier : Budget maximum" }).click();
  const budget = finance.getByRole("form", { name: "Modifier : Budget maximum" });
  await budget.getByRole("textbox", { name: "Budget maximum" }).fill("385 000,50");
  await budget.getByRole("button", { name: "Enregistrer et verrouiller" }).click();
  await finance.getByText(/385.000,50/).waitFor();

  await dialog.locator("summary").filter({ hasText: /^Qualification$/ }).click();
  const qualification = section(dialog, "Qualification");
  await qualification.getByRole("button", { name: "Modifier : Échéance d’achat" }).click();
  const timeline = qualification.getByRole("form", { name: "Modifier : Échéance d’achat" });
  await timeline.locator('input[type="date"]').fill("2026-03-12");
  await timeline.getByRole("button", { name: "Enregistrer et verrouiller" }).click();
  await qualification.getByText("12 mars 2026").waitFor();

  await dialog.locator("summary").filter({ hasText: /^Suivi commercial$/ }).click();
  const progress = section(dialog, "Suivi commercial");
  await progress.getByRole("button", { name: "Modifier : Étape commerciale" }).click();
  const stage = progress.getByRole("form", { name: "Modifier : Étape commerciale" });
  await stage.getByRole("combobox", { name: "Étape commerciale" }).selectOption("negotiation");
  await stage.getByRole("button", { name: "Enregistrer et verrouiller" }).click();
  await progress.getByText("Négociation", { exact: true }).waitFor();

  await dialog.locator("summary").filter({ hasText: /^Résumé client$/ }).click();
  const overview = section(dialog, "Résumé client");
  await overview.getByText("Justificatif de revenus").waitFor();
  await overview.getByText("Négociation", { exact: true }).waitFor();
  assert.equal(await overview.getByText("Rabat", { exact: true }).count(), 0);
  assert.equal(await overview.getByText(/Renault Master/).count(), 0);
  assert.deepEqual(updates.map((item) => item.value), [4, "385000.50", "2026-03-12", "negotiation"]);
  assert.deepEqual(forbidden, []);
});

test("shows loading, retry and empty states without leaking an older conversation", async (t) => {
  const { page, dialog, open, release, forbidden } = await inbox(t, { fail: true, delayFirst: true });
  await open();
  await dialog.getByText(/Impossible d’actualiser/).waitFor();
  await dialog.getByRole("button", { name: "Réessayer" }).click();
  await dialog.getByText(/Chargement de la fiche client/).waitFor();
  await dialog.getByRole("button", { name: "Fermer le dossier" }).click();
  await page.getByRole("link", { name: /Amine/ }).click();
  await open();
  await dialog.getByText(/La fiche ne contient pas encore/).waitFor();
  await dialog.getByRole("heading", { name: "Amine" }).waitFor();
  release();
  assert.equal(await dialog.getByRole("heading", { name: "Sara El Mansouri" }).count(), 0);
  assert.deepEqual(forbidden, []);
});
