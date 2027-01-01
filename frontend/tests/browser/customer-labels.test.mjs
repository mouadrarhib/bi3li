import assert from "node:assert/strict";
import { mkdir } from "node:fs/promises";
import { join } from "node:path";
import { env } from "node:process";
import { after, before, test } from "node:test";
import { URL } from "node:url";
import { chromium } from "playwright-core";
import { preview } from "vite";

const id = (n) => `00000000-0000-0000-0000-${String(n).padStart(12, "0")}`;
const at = "2026-01-07T12:00:00Z";
const primary = id(1), secondary = id(2), third = id(3);
const sara = id(4), yassine = id(5), source = id(6);
const accountA = id(7), accountB = id(8), credit = id(9), trade = id(10), created = id(11);
const system = "system:human_assistance";
const systemLabel = { id: system, name: "Assistance humaine", color: "amber", kind: "system" };
const custom = (labelId, name, color) => ({ id: labelId, name, color, kind: "custom" });
const maskedLocal = "+212 ••• •• 0198", maskedLong = "+881 ••• ••• •• 9012";
const accounts = [
  { id: accountA, phone_number: "212600550198", display_name: "GoWA (experimental)", provider: "gowa", is_active: true },
  { id: accountB, phone_number: "+881123456789012", display_name: "Rabat", provider: "meta", is_active: true },
  { id: id(12), phone_number: "442079460000", display_name: null, provider: "gowa", is_active: false },
];
const threads = [
  { id: primary, contact: sara, account: accounts[0], name: "Sara El Mansouri" },
  { id: secondary, contact: sara, account: accounts[1], name: "Sara El Mansouri" },
  { id: third, contact: yassine, account: accounts[0], name: "Yassine Amrani" },
];
const sourceText = "Bonjour, pouvez-vous préparer un devis pour deux véhicules ?";
const triggers = (revision, reason = "quotation_requested") => [
  { message_id: source, reason, revision, created_at: at },
];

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

async function fixture(t, { width = 1440, theme = "light", chat = false } = {}) {
  const page = await browser.newPage({
    viewport: { width, height: width < 768 ? 820 : 900 },
    colorScheme: theme, reducedMotion: "reduce", hasTouch: width < 768,
  });
  t.after(() => page.close());
  page.setDefaultTimeout(6000);
  const labels = new Map([[credit, custom(credit, "Crédit", "blue")], [trade, custom(trade, "Flotte", "teal")]]);
  const assigned = new Map([[sara, new Set([credit])], [yassine, new Set()]]);
  let assistance = { status: "active", revision: 1, opened_at: at, triggers: triggers(1) };
  let socket, connectionCount = 0, conflict = false, eventId = 100;
  const history = [], mutations = [], filters = [], unexpected = [];
  await page.routeWebSocket("**/api/v1/ws", (route) => { socket = route; connectionCount++; });
  function emit(type, data) {
    socket.send(JSON.stringify({ type, data, timestamp: at, event_id: id(eventId++) }));
  }
  function assist(revision, reason, notify = true) {
    assistance = { status: "active", revision, opened_at: at, triggers: triggers(revision, reason) };
    if (notify) emit("assistance.updated", { conversation_id: primary, revision });
  }
  function summary(thread, unread = 0) {
    const active = thread.id === primary && assistance.status === "active";
    return {
      id: thread.id, status: "open", read_version: 3, unread_count: unread,
      last_message_at: at, last_message: null, whatsapp_account: thread.account,
      contact: { id: thread.contact, profile_name: thread.name, phone_number: "+12025550101" },
      labels: [
        ...(active ? [systemLabel] : []),
        ...[...assigned.get(thread.contact)].map((key) => labels.get(key)),
      ],
      assistance: thread.id === primary ? assistance : null,
    };
  }
  await page.route("**/*", async (route) => {
    const req = route.request();
    const url = new URL(req.url());
    if (url.origin !== origin) return route.abort();
    const path = url.pathname, method = req.method(), query = url.searchParams;
    if (!path.startsWith("/api/v1/")) return route.continue();
    const json = (value, status = 200) => route.fulfill({ json: value, status });
    const list = (items, cursor = null) => json({ items, next_cursor: cursor, has_more: Boolean(cursor) });
    const scoped = threads.filter((thread) => !query.has("account_id") || thread.account.id === query.get("account_id"));
    if (path === "/api/v1/auth/me") return json({ id: id(40), email: "test@example.test", full_name: "Conseiller Bi3Li" });
    if (path === "/api/v1/ai/availability" && method === "GET") return json({ available: false });
    if (path === "/api/v1/whatsapp/accounts") return json(accounts);
    if (path === "/api/v1/notifications/unread") return json({ unread: 0 });
    if (path === "/api/v1/account/automatic-sending" && method === "GET") {
      return json({ enabled: false, test_recipient_configured: false, activity: [] });
    }
    if (path === "/api/v1/labels" && method === "GET") {
      return json([systemLabel, ...labels.values()].map((label) => ({
        ...label, customer_count: new Set(scoped.filter((thread) => summary(thread).labels.some(
          (entry) => entry.id === label.id,
        )).map((thread) => thread.contact)).size,
      })));
    }
    if (path === "/api/v1/labels" && method === "POST") {
      const { name, color } = req.postDataJSON();
      const item = custom(created, name, color);
      labels.set(created, item);
      mutations.push([method, created]);
      emit("label.created", { label_id: created });
      return json(item, 201);
    }
    const labelId = path.match(/^\/api\/v1\/labels\/([^/]+)$/)?.[1];
    if (labels.has(labelId) && method === "PATCH") {
      const item = { ...labels.get(labelId), ...req.postDataJSON() };
      labels.set(labelId, item);
      mutations.push([method, labelId]);
      emit("label.updated", { label_id: labelId });
      return json(item);
    }
    if (labels.has(labelId) && method === "DELETE") {
      labels.delete(labelId);
      for (const set of assigned.values()) set.delete(labelId);
      mutations.push([method, labelId]);
      emit("label.deleted", { label_id: labelId });
      return route.fulfill({ status: 204 });
    }
    const assignment = path.match(/^\/api\/v1\/contacts\/([^/]+)\/labels\/([^/]+)$/);
    if (assignment && labels.has(assignment[2]) && assigned.has(assignment[1]) && ["PUT", "DELETE"].includes(method)) {
      const [, contactId, key] = assignment;
      if (method === "DELETE") assigned.get(contactId).delete(key);
      else assigned.get(contactId).add(key);
      mutations.push([method, contactId, key]);
      emit("contact.labels_updated", { contact_id: contactId, label_id: key });
      return route.fulfill({ status: 204 });
    }
    if (path === "/api/v1/conversations") {
      filters.push(Object.fromEntries(query));
      const selection = scoped.filter((thread) => {
        const unread = thread.id === secondary;
        return (!query.has("unread") || unread === (query.get("unread") === "true"))
          && thread.name.toLowerCase().includes(query.get("search")?.toLowerCase() ?? "")
          && (!query.has("label_id") || summary(thread).labels.some((label) => label.id === query.get("label_id")));
      });
      const items = selection.map((thread) => summary(thread, thread.id === secondary ? 2 : 0));
      return query.get("cursor") ? list(items.slice(1))
        : query.has("label_id") && items.length > 1 ? list(items.slice(0, 1), "next") : list(items);
    }
    const match = path.match(/^\/api\/v1\/conversations\/([^/]+)(.*)$/);
    const thread = threads.find((entry) => entry.id === match?.[1]);
    const suffix = match?.[2];
    if (thread && suffix === "") return json(summary(thread));
    if (thread && suffix === "/prepared-reply") return json({ status: "idle" });
    if (thread && suffix === "/messages" && method === "GET") {
      history.push(thread.id);
      return list([{
        id: source, direction: "inbound", message_type: "text", content: sourceText,
        attachments: [], status: "received", idempotency_key: null, message_timestamp: at,
        reply_to: null, reply_to_id: null,
      }]);
    }
    if (thread?.id === primary && suffix === "/assistance/resolve" && method === "POST") {
      const { revision } = req.postDataJSON();
      mutations.push(["resolve", revision]);
      if (conflict) { conflict = false; assist(revision + 1, "pricing_or_negotiation", false); }
      if (revision !== assistance.revision) return json({ detail: "Revision conflict" }, 409);
      assistance = { ...assistance, status: "resolved", revision: revision + 1 };
      emit("assistance.updated", { conversation_id: primary, revision: assistance.revision });
      return json(assistance);
    }
    unexpected.push(`${method} ${path}`);
    return json({ detail: "Not mocked" }, 404);
  });
  await page.goto(`${origin}/conversations${chat ? `/${primary}` : ""}`);
  const manager = page.getByRole("dialog", { name: "Gérer les étiquettes" });
  const assign = page.getByRole("dialog", { name: "Étiquettes du client" });
  const help = page.getByRole("dialog", { name: "Assistance humaine" });
  const labelsFilter = page.getByRole("combobox", { name: "Filtrer par étiquette" });
  const openManager = () => page.getByRole("button", { name: "Gérer les étiquettes" }).click();
  const openAssign = () => page.getByRole("button", { name: "Étiquettes du client" }).click();
  const openHelp = () => page.getByRole("button", { name: "Assistance humaine", exact: true }).click();
  const openThread = (threadId) => page.locator(`.inbox-thread[href^="/conversations/${threadId}"]`).click();
  return {
    page, manager, assign, help, openManager, openAssign, openHelp, openThread, labelsFilter,
    history, mutations, filters, unexpected, assist,
    race() { conflict = true; },
    renameCredit(name) {
      labels.set(credit, { ...labels.get(credit), name });
      emit("label.updated", { label_id: credit });
    },
    removeCreditWhileDisconnected() {
      labels.delete(credit);
      assigned.get(sara).delete(credit);
    },
    fillCatalog() {
      for (let n = 200; n < 224; n++) {
        labels.set(id(n), custom(id(n), `Étiquette professionnelle longue ${n}`, "slate"));
        assigned.get(sara).add(id(n));
      }
      emit("contact.labels_updated", { contact_id: sara, label_id: id(200) });
    },
    reconnect() { socket.close(); },
    connections: () => connectionCount,
  };
}

test("creates, edits, shares and removes custom assignments; confirms catalog deletion", async (t) => {
  const f = await fixture(t);
  await f.openManager();
  await f.manager.getByText("Étiquette système · 1 client").waitFor();
  assert.equal(await f.manager.getByRole("button", { name: /Modifier Assistance humaine|Supprimer Assistance humaine/ }).count(), 0);
  await f.manager.getByRole("button", { name: "Nouvelle étiquette" }).click();
  const form = f.page.getByRole("dialog", { name: "Créer une étiquette" });
  await form.getByLabel("Nom de l’étiquette").fill("Suivi");
  await form.getByRole("radio", { name: "Orange" }).check();
  await form.getByRole("button", { name: "Créer l’étiquette" }).click();
  await f.manager.getByRole("button", { name: "Modifier Suivi" }).click();
  const edit = f.page.getByRole("dialog", { name: "Modifier l’étiquette" });
  await edit.getByLabel("Nom de l’étiquette").fill("À relancer");
  await edit.getByRole("radio", { name: "Bleu" }).check();
  await edit.getByRole("button", { name: "Enregistrer" }).click();
  await f.manager.getByText("À relancer", { exact: true }).waitFor();
  await f.manager.getByRole("button", { name: "Fermer" }).click();

  await f.openThread(primary);
  await f.openAssign();
  assert.equal(await f.assign.getByRole("checkbox", { name: "Assistance humaine" }).count(), 0);
  assert.equal(await f.assign.getByRole("checkbox", { name: "Crédit" }).isChecked(), true);
  const assignments = f.assign.getByRole("group", { name: "Étiquettes personnalisées" });
  async function assignLabel(name) {
    await assignments.and(f.assign.locator('[aria-busy="false"]')).waitFor();
    await assignments.getByRole("checkbox", { name, checked: false }).click();
    await assignments.getByRole("checkbox", { name, checked: true }).waitFor();
    await assignments.and(f.assign.locator('[aria-busy="false"]')).waitFor();
  }
  await assignLabel("À relancer");
  await assignLabel("Flotte");
  await f.assign.getByRole("button", { name: "Fermer" }).click();
  await f.openThread(secondary);
  await f.openAssign();
  await f.assign.getByRole("checkbox", { name: "Flotte", checked: true }).waitFor();
  assert.equal(await f.assign.getByRole("checkbox", { name: "À relancer" }).isChecked(), true);
  await f.assign.getByRole("checkbox", { name: "Flotte" }).uncheck();
  await f.assign.getByRole("button", { name: "Fermer" }).click();

  await f.openManager();
  await f.manager.locator("li").filter({ hasText: "À relancer" }).getByText("1 client").waitFor();
  await f.manager.getByRole("button", { name: "Supprimer À relancer" }).click();
  const confirm = f.page.getByRole("dialog", { name: "Supprimer l’étiquette" });
  await confirm.getByRole("button", { name: "Annuler" }).click();
  assert.equal(f.mutations.some(([method, key]) => method === "DELETE" && key === created), false);
  await f.manager.getByRole("button", { name: "Supprimer À relancer" }).click();
  await confirm.getByRole("button", { name: "Supprimer définitivement" }).click();
  await f.manager.getByText("À relancer", { exact: true }).waitFor({ state: "hidden" });
  await f.manager.getByRole("button", { name: "Fermer" }).click();
  await f.page.locator(".inbox-thread").filter({ hasText: "À relancer" }).first().waitFor({ state: "hidden" });
  assert.deepEqual(f.mutations, [
    ["POST", created], ["PATCH", created], ["PUT", sara, created], ["PUT", sara, trade],
    ["DELETE", sara, trade], ["DELETE", created],
  ]);
  assert.deepEqual(f.unexpected, []);
});

test("combines labels with accounts, search, unread and scoped pagination", async (t) => {
  const f = await fixture(t);
  await f.labelsFilter.locator(`option[value="${credit}"]`).waitFor({ state: "attached" });
  assert.match(await f.labelsFilter.getByRole("option", { name: /Crédit/ }).textContent(), /\(1\)$/);
  const nextPage = f.page.waitForResponse((response) => {
    const { pathname, searchParams } = new URL(response.url());
    return pathname === "/api/v1/conversations"
      && searchParams.get("label_id") === credit && searchParams.get("cursor") === "next";
  });
  await f.labelsFilter.selectOption(credit);
  await nextPage;
  await f.page.locator(`.inbox-thread[href^="/conversations/${secondary}"]`).waitFor();
  assert.ok(f.filters.some((query) => query.label_id === credit && query.cursor === "next"));
  await f.page.getByRole("button", { name: /WhatsApp account:/ }).click();
  await f.page.getByRole("button", { name: maskedLong, exact: true }).click();
  await f.page.getByRole("button", { name: "Unread", exact: true }).click();
  const filtered = f.page.waitForResponse((response) => {
    const params = new URL(response.url()).searchParams;
    return params.get("label_id") === credit && params.get("account_id") === accountB
      && params.get("unread") === "true" && params.get("search") === "Sara";
  });
  await f.page.getByRole("searchbox", { name: "Search conversations" }).fill("Sara");
  await filtered;
  await f.page.locator(`.inbox-thread[href^="/conversations/${primary}"]`).waitFor({ state: "hidden" });
  assert.equal(await f.page.locator(".inbox-thread").count(), 1);
  assert.match(await f.labelsFilter.getByRole("option", { name: /Assistance humaine/ }).textContent(), /\(0\)$/);
  await f.labelsFilter.selectOption("");
  await f.page.locator(`.inbox-thread[href^="/conversations/${secondary}"]`).waitFor();
  assert.deepEqual(f.unexpected, []);
});

test("resolves only the reviewed revision, reactivates live and recovers missed assistance on reconnect", async (t) => {
  const f = await fixture(t, { chat: true });
  const draft = f.page.locator("#inbox-draft");
  await draft.fill("Brouillon à conserver");
  await f.labelsFilter.selectOption(system);
  const row = f.page.locator(`.inbox-thread[href^="/conversations/${primary}"]`);
  await row.waitFor();
  await f.openHelp();
  await f.help.getByText("Devis demandé").waitFor();
  await f.help.getByRole("button", { name: "Voir le message" }).click();
  await f.page.locator(".inbox-message:focus").getByText(sourceText).waitFor();
  await f.openHelp();
  const before = f.history.length;
  f.race();
  await f.help.getByRole("button", { name: "Résoudre l’assistance" }).click();
  await f.help.getByRole("alert").getByText(/L’assistance a été mise à jour/).waitFor();
  await f.help.getByText("Prix ou négociation").waitFor();
  assert.deepEqual(f.mutations, [["resolve", 1]]);
  await f.help.getByRole("button", { name: "Résoudre l’assistance" }).click();
  await f.help.getByText("Assistance résolue", { exact: true }).waitFor();
  await f.help.getByRole("button", { name: "Fermer" }).click();
  await f.page.getByRole("button", { name: "Assistance humaine", exact: true }).waitFor({ state: "hidden" });
  await row.waitFor({ state: "hidden" });
  await f.labelsFilter.getByRole("option", { name: "Assistance humaine (0)", exact: true }).waitFor({ state: "attached" });
  f.assist(4, "callback_requested");
  await f.openHelp();
  await f.help.getByText("Rappel demandé").waitFor();
  await row.waitFor();
  assert.equal(f.history.length, before);
  assert.equal(await draft.inputValue(), "Brouillon à conserver");
  f.assist(5, "financing_requested", false);
  f.reconnect();
  await f.help.getByText("Financement demandé").waitFor();
  assert.ok(f.connections() > 1);
  assert.equal(await draft.inputValue(), "Brouillon à conserver");
  assert.deepEqual(f.mutations, [["resolve", 1], ["resolve", 2]]);
  assert.deepEqual(f.unexpected, []);
});

test("reflects another session's label changes and recovers a missed deletion without losing the draft", async (t) => {
  const f = await fixture(t, { chat: true });
  const draft = f.page.locator("#inbox-draft");
  const strip = f.page.locator(".chat-label-strip");
  await draft.fill("Confirmer le rendez-vous");
  await strip.getByText("Crédit").waitFor();
  await f.labelsFilter.selectOption(credit);
  const before = f.history.length;
  f.renameCredit("Financement");
  await strip.getByText("Financement").waitFor();
  await f.labelsFilter.getByRole("option", { name: "Financement (1)" }).waitFor({ state: "attached" });
  assert.equal(f.history.length, before);

  f.reconnect();
  f.removeCreditWhileDisconnected();
  await strip.getByText("Financement").waitFor({ state: "hidden" });
  await f.labelsFilter.getByRole("option", { name: "Financement (1)" }).waitFor({ state: "detached" });
  await f.page.waitForURL((url) => !url.searchParams.has("label_id"));
  assert.ok(f.connections() > 1);
  assert.equal(await draft.inputValue(), "Confirmer le rendez-vous");
  assert.deepEqual(f.mutations, []);
  assert.deepEqual(f.unexpected, []);
});

test("fits inbox and dialogs at the five required widths in both themes", async (t) => {
  for (const width of [360, 390, 430, 768, 1440]) {
    for (const theme of ["light", "dark"]) {
      await t.test(`${width}px ${theme}`, async (sub) => {
        const f = await fixture(sub, { width, theme });
        const check = async (locator) => {
          const metrics = await locator.evaluate((node) => ({
            left: node.getBoundingClientRect().left, right: node.getBoundingClientRect().right,
            scroll: node.scrollWidth, width: node.clientWidth,
          }));
          assert.ok(metrics.left >= -1 && metrics.right <= width + 1, JSON.stringify(metrics));
          assert.ok(metrics.scroll <= metrics.width + 1, JSON.stringify(metrics));
        };
        const capture = async (name) => {
          if (!env.BI3LI_LABEL_SCREENSHOTS || ![390, 1440].includes(width)) return;
          await mkdir(env.BI3LI_LABEL_SCREENSHOTS, { recursive: true });
          await f.page.screenshot({
            path: join(env.BI3LI_LABEL_SCREENSHOTS, `${name}-${width}-${theme}.png`),
            animations: "disabled",
          });
        };

        await f.page.locator(".inbox-thread").first().waitFor();
        await check(f.page.locator(".inbox-list"));
        const accountFilter = f.page.getByRole("button", { name: "WhatsApp account: All accounts" });
        await accountFilter.click();
        const accountOptions = f.page.getByRole("group", { name: "Filter by WhatsApp account" });
        assert.equal(await accountOptions.getByRole("button").first().textContent(), "All accounts");
        const localOption = accountOptions.getByRole("button", { name: maskedLocal, exact: true });
        assert.equal(await localOption.getAttribute("title"), "GoWA");
        assert.equal(await accountOptions.getByText("GoWA (experimental)").count(), 0);
        await accountOptions.getByRole("button", { name: "WhatsApp account not connected" }).waitFor();
        assert.equal(await accountOptions.getByText(/0000/).count(), 0);
        await check(accountOptions);
        const longOption = accountOptions.getByRole("button", { name: maskedLong, exact: true });
        await check(longOption);
        assert.ok((await longOption.boundingBox()).height >= 44);
        await longOption.click();
        const selectedAccount = f.page.getByRole("button", { name: `WhatsApp account: ${maskedLong}` });
        await check(selectedAccount);
        await selectedAccount.click();
        await accountOptions.getByRole("button", { name: "All accounts", exact: true }).click();
        await f.openManager();
        await f.manager.getByText("Étiquette système · 1 client").waitFor();
        await check(f.manager);
        await capture("etiquettes");
        await f.manager.getByRole("button", { name: "Fermer" }).click();
        await f.openThread(primary);
        await f.page.getByRole("button", { name: "Assistance humaine", exact: true }).waitFor();
        await check(f.page.locator(".inbox-chat"));
        await capture("conversations");
        await f.openHelp();
        await f.help.getByText("Devis demandé").waitFor();
        await check(f.help);
        await capture("assistance");
        await f.help.getByRole("button", { name: "Fermer" }).click();
        await f.openAssign();
        await f.assign.getByRole("checkbox", { name: "Crédit" }).waitFor();
        await check(f.assign);
        if (width === 360 && theme === "light") {
          f.fillCatalog();
          await f.assign.getByRole("searchbox", { name: "Rechercher une étiquette" }).fill("223");
          await f.assign.getByRole("checkbox", { name: /longue 223/, checked: true }).waitFor();
          await check(f.assign);
          await f.assign.getByRole("button", { name: "Fermer" }).click();
          await f.page.locator(".chat-label-strip .label-overflow").getByText("+23").waitFor();
          await check(f.page.locator(".chat-label-strip"));
        }
        assert.deepEqual(f.unexpected, []);
      });
    }
  }
});

test("account settings use the same masked binding numbers on desktop and mobile", async (t) => {
  for (const width of [360, 390, 430, 768, 1440]) {
    await t.test(`${width}px`, async (sub) => {
      const page = await browser.newPage({ viewport: { width, height: 900 }, reducedMotion: "reduce" });
      sub.after(() => page.close());
      page.setDefaultTimeout(6000);
      const connections = "/api/v1/whatsapp/gowa/connections";
      await page.route("**/api/v1/**", async (route) => {
        assert.equal(route.request().method(), "GET");
        const path = new URL(route.request().url()).pathname;
        const json = (value) => route.fulfill({ json: value });
        if (path.endsWith("/auth/me")) {
          return json({ id: id(40), email: "test@example.test", full_name: "Conseiller Bi3Li" });
        }
        if (path === `${connections}/setup`) return json({ enabled: true, number: null });
        if (path === connections) {
          return json(accounts.filter((account) => account.provider === "gowa").map((account) => ({
            id: account.id, number: account.phone_number, manageable: true,
          })));
        }
        if (path.startsWith(`${connections}/`)) {
          const connected = path.endsWith(accountA);
          return json({
            state: connected ? "connected" : "disconnected",
            connected_number: connected ? accounts[0].phone_number : null, can_reconnect: !connected, qr: null,
          });
        }
        if (path.endsWith("/automatic-sending/targets")) {
          return json({
            meta: true, meta_phone_number: accounts[1].phone_number, active_account_id: null,
            gowa: [{ id: accountA, label: accounts[0].display_name, phone_number: accounts[0].phone_number }],
          });
        }
        if (path.endsWith("/reply-batches/latest")) return json(null);
        if (path.endsWith("/reply-preparation")) return json({ enabled: false });
        if (path.endsWith("/automatic-sending")) {
          return json({ enabled: false, test_recipient_configured: false, activity: [] });
        }
        if (path.endsWith("/notifications/unread")) return json({ unread: 0 });
        return json({ available: false });
      });
      await page.goto(`${origin}/dashboard`);
      const cards = page.locator('section[aria-labelledby="dashboard-whatsapp"]');
      const connectedIdentity = cards.locator("strong").filter({ hasText: maskedLocal });
      await connectedIdentity.waitFor();
      assert.equal(await connectedIdentity.textContent(), maskedLocal);
      assert.equal(await cards.locator("strong").filter({ hasText: "Compte WhatsApp" }).count(), 1);
      const selector = page.getByRole("combobox", { name: "WhatsApp account" });
      await selector.getByRole("option", { name: maskedLocal, exact: true }).waitFor({ state: "attached" });
      assert.deepEqual(await selector.getByRole("option").allTextContents(), [maskedLong, maskedLocal]);
      for (const locator of [cards, selector]) {
        const dimensions = await locator.evaluate((element) => ({
          right: element.getBoundingClientRect().right, width: element.clientWidth, scroll: element.scrollWidth,
        }));
        assert.ok(dimensions.right <= width + 1 && dimensions.scroll <= dimensions.width + 1);
      }
    });
  }
});
