import assert from "node:assert/strict";
import { after, before, test } from "node:test";
import { URL } from "node:url";
import { chromium } from "playwright-core";
import { preview } from "vite";

const id = "00000000-0000-0000-0000-000000000001";
const budget = { limit: 100000000, booked: 90000000, remaining: 10000000, alert: 90 };
const usage = {
  estimated: 80000000, planned_or_booked: 90000000, attempts: 24,
  unknown_usage: 3, incomplete_cost: 3, prompt_tokens: 42900, completion_tokens: 1900,
};
const summary = {
  enabled: true, provider_model: "deepseek-flash", provider_enabled: true, price: null, total: usage,
  daily_budget: budget, monthly_budget: budget,
  accounts: [{
    id, name: "Compte commercial avec un nom plus long", email: "salesperson-long-address@example.test",
    paused: false, daily: budget, monthly: budget, estimated: usage.estimated,
  }],
  features: [{ label: "resource_recommendation", ...usage }],
  daily: [{ label: "2026-12-30", ...usage }], monthly: [{ label: "2026-12-01", ...usage }],
  outcomes: { completed: 20, http_error: 4 }, mean_latency_ms: 360,
  extraction_incidents: [{
    occurred_at: "2026-12-30T14:00:00Z", conversation_id: id, message_id: id,
    outcome: "partial_success", issue_codes: ["items[0]:invalid_reference"],
  }],
};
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

async function pageFixture(t, width, admin) {
  const context = await browser.newContext({ viewport: { width, height: 850 }, reducedMotion: "reduce" });
  t.after(() => context.close());
  let reads = 0;
  const page = await context.newPage();
  await page.route("**/api/v1/**", (route) => {
    const { pathname } = new URL(route.request().url());
    if (pathname.endsWith("/auth/me")) {
      return route.fulfill({ json: { id, email: "actor@example.test", full_name: "Test Actor", is_admin: admin } });
    }
    if (pathname === "/api/v1/administration/ai") {
      reads++;
      return route.fulfill({ json: summary });
    }
    if (pathname.endsWith("/notifications/unread")) return route.fulfill({ json: { unread: 0 } });
    return route.fulfill({ status: 404, json: {} });
  });
  return { page, reads: () => reads };
}

for (const width of [360, 390, 430, 768, 1440]) {
  test(`private administration reflows at ${width}px`, async (t) => {
    const { page } = await pageFixture(t, width, true);
    await page.goto(`${origin}/administration`);
    await page.getByRole("heading", { name: "AI expenditure" }).waitFor();
    await page.getByRole("button", { name: "Budget for salesperson-long-address@example.test" }).click();
    await page.getByText("Leave a limit blank to apply only the platform budget.").waitFor();
    await page.getByLabel("Period").selectOption("monthly");
    await page.getByText("2026-12-01", { exact: true }).waitFor();
    await page.getByText(/^partial success ·/).click();
    await page.getByText("items[0]:invalid_reference", { exact: true }).waitFor();
    const overflow = await page.locator("main").evaluate((element) =>
      element.scrollWidth - element.clientWidth);
    assert.ok(overflow <= 1, `horizontal overflow: ${overflow}px`);
    const target = await page.getByRole("button", { name: "Save budget and availability" }).first().boundingBox();
    assert.ok(target && target.height >= 44 && target.width >= 44);
    assert.ok(await page.getByText("90% budget alert", { exact: true }).count() >= 2);
  });
}

test("salesperson redirect never requests private administration data", async (t) => {
  const { page, reads } = await pageFixture(t, 390, false);
  await page.goto(`${origin}/administration`);
  await page.waitForURL("**/conversations");
  assert.equal(reads(), 0);
  assert.equal(await page.getByRole("link", { name: "Administration", exact: true }).count(), 0);
});
