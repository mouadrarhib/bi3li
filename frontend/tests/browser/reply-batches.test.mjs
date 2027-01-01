import assert from "node:assert/strict";
import { after, before, test } from "node:test";
import { URL } from "node:url";
import { chromium } from "playwright-core";
import { preview } from "vite";

const id = "00000000-0000-0000-0000-000000000001";
const gowa = "00000000-0000-0000-0000-000000000002";
const batchPath = "/api/v1/account/reply-batches";
const sendPath = "/api/v1/account/automatic-sending";
let server, browser, origin;

before(async () => {
  server = await preview({ configFile: false, preview: { host: "127.0.0.1", port: 0 } });
  origin = `http://127.0.0.1:${server.httpServer.address().port}`;
  browser = await chromium.launch({ channel: "chrome", args: ["--no-sandbox"] });
});

after(async () => {
  await browser?.close();
  if (server) await new Promise((resolve, reject) => server.httpServer.close((error) => error ? reject(error) : resolve()));
});

for (const width of [360, 390, 430, 768, 1440]) {
  test(`reply batch preview fits ${width}px and requires explicit approval`, async (t) => {
    const context = await browser.newContext({ viewport: { width, height: 850 }, reducedMotion: "reduce" });
    t.after(() => context.close());
    const page = await context.newPage();
    let batch = null;
    let activated = false;
    let mode = "draft";
    const requests = [];
    const conversation = { conversation_id: id, provider: "gowa",
      name: "Compte commercial — " + "nomclient".repeat(12) };
    const view = (status, itemStatus, reason = null) => ({
      id, mode, status, estimated_cost: 123000, truncated: false, reason,
      conversations: [
        { ...conversation, status: itemStatus, reason },
        { ...conversation, conversation_id: gowa, status: "excluded", reason: "history" },
      ],
    });
    await page.route("**/*", (route) => {
      const { pathname, searchParams, origin: requestOrigin } = new URL(route.request().url());
      if (requestOrigin !== origin) return route.abort();
      if (!pathname.startsWith("/api/")) return route.continue();
      const method = route.request().method();
      let json = {};
      if (pathname.endsWith("/auth/me")) json = { id, email: "owner@example.test", full_name: "Owner" };
      if (pathname.endsWith("/reply-preparation")) json = { enabled: true };
      if (pathname === `${sendPath}/targets`) {
        json = { meta: true, active_account_id: activated ? gowa : null, gowa: [{ id: gowa, label: "Test" }] };
      }
      if (pathname === sendPath) {
        if (method === "PATCH") {
          requests.push({ account: searchParams.get("account_id"), body: route.request().postDataJSON() });
          activated = true;
        }
        json = {
          enabled: activated && searchParams.get("account_id") === gowa,
          test_recipient_configured: true, activity: [],
        };
      }
      if (pathname === `${batchPath}/latest`) return route.fulfill({ contentType: "application/json", body: JSON.stringify(batch) });
      if (pathname === `${batchPath}/preview`) {
        const body = route.request().postDataJSON();
        ({ mode } = body);
        json = { ...view("preview", "eligible"), next_cursor: body.cursor ? null : "older-page" };
        if (body.cursor) requests.push(body);
      }
      if (pathname === `${batchPath}/${id}/approve`) {
        requests.push(route.request().postDataJSON());
        json = batch = view("running", "queued");
      }
      if (pathname === `${batchPath}/${id}/cancel`) json = batch = view("cancelled", "skipped", "cancelled");
      return route.fulfill({ json });
    });
    await page.goto(`${origin}/dashboard`);
    const panel = page.getByRole("region", { name: "Traiter les conversations en attente" });
    if (width === 390) {
      await page.getByLabel("WhatsApp account").selectOption(gowa);
      const toggle = page.getByRole("switch", { name: "Automatically send approved replies" });
      await page.locator("input[aria-labelledby='dashboard-auto-send-label']:enabled").waitFor({ state: "attached" });
      await toggle.press("Space");
      await page.locator(".dashboard-auto-send-status[data-enabled='true']").waitFor();
      assert.deepEqual(requests.shift(), { account: gowa, body: { enabled: true } });
      await panel.getByLabel("Mode de traitement").selectOption("send");
    }
    await panel.getByRole("button", { name: "Afficher l’aperçu" }).click();
    await panel.getByText("Conversations exclues (1)").click();
    await panel.getByText(/Historique importé ou récupéré/).waitFor();
    const action = panel.getByRole("button", {
      name: mode === "send" ? "Autoriser le traitement et l’envoi" : "Lancer la préparation",
    });
    assert.ok(await action.isDisabled());
    const overflow = await page.locator("main").evaluate((element) => element.scrollWidth - element.clientWidth);
    assert.ok(overflow <= 1, `horizontal overflow: ${overflow}px`);
    const target = await action.boundingBox();
    assert.ok(target && target.height >= 44 && target.width >= 44);
    assert.deepEqual(requests, []);
    if (width === 390) {
      await panel.getByRole("checkbox").check();
      await panel.getByRole("button", { name: "Voir les conversations plus anciennes" }).click();
      await panel.getByRole("checkbox").waitFor();
      assert.ok(await action.isDisabled());
      assert.deepEqual(requests.shift(), { mode: "send", cursor: "older-page" });
      await panel.getByRole("checkbox").check();
      await action.click();
      await panel.getByRole("progressbar").waitFor();
      assert.deepEqual(requests, [{ mode: "send", authorized: true }]);
      await panel.getByRole("button", { name: "Annuler le traitement" }).click();
      await panel.getByText(/Annulé · 1 sur 1/).waitFor();
    }
  });
}
