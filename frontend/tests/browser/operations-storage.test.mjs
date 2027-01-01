import assert from "node:assert/strict";
import { after, before, test } from "node:test";
import { URL } from "node:url";
import { chromium } from "playwright-core";
import { preview } from "vite";

const id = "00000000-0000-0000-0000-000000000001";
let browser, server, origin;

before(async () => {
  server = await preview({ configFile: false, preview: { host: "127.0.0.1", port: 0 } });
  origin = `http://127.0.0.1:${server.httpServer.address().port}`;
  browser = await chromium.launch({ channel: "chrome", args: ["--no-sandbox"] });
});

after(async () => {
  await browser?.close();
  if (server) await new Promise((resolve, reject) =>
    server.httpServer.close((error) => error ? reject(error) : resolve()));
});

for (const width of [360, 390, 430, 768, 1440]) {
  test(`private Operations displays storage warnings and remains usable at ${width}px`, async (t) => {
    const context = await browser.newContext({ viewport: { width, height: 850 }, reducedMotion: "reduce" });
    t.after(() => context.close());
    const page = await context.newPage();
    let critical = false;
    await page.route("**/*", (route) => {
      const url = new URL(route.request().url());
      if (url.origin !== origin) return route.abort();
      if (!url.pathname.startsWith("/api/")) return route.continue();
      if (url.pathname === "/api/v1/auth/me") {
        return route.fulfill({ json: { id, email: "admin@example.test", full_name: "Admin", is_admin: true } });
      }
      if (url.pathname === "/api/v1/operations") {
        return route.fulfill({ json: {
          checks: [
            { name: "API", state: "ok", detail: "Responding" },
            { name: "Media filesystem", state: critical ? "critical" : "warning", detail: critical
              ? "99.6% used · 0.5 GiB available · Below critical free-space limit"
              : "92.3% used · 9.0 GiB available · 25 GiB recommended · Below 15% free-space warning" },
          ],
          sends: [], has_more_sends: false, recovery_hold: false, unknown_unreviewed: 0,
        } });
      }
      return route.fulfill({ status: 404, json: {} });
    });
    await page.goto(`${origin}/operations`);
    await page.getByText(/92.3% used · 9.0 GiB available · 25 GiB recommended/).waitFor();
    assert.equal(await page.getByRole("alert").count(), 0);
    critical = true;
    const refresh = page.getByRole("button", { name: "Refresh", exact: true });
    await refresh.click();
    await page.getByRole("alert").getByText(/Storage needs immediate attention: Media filesystem/).waitFor();
    await page.getByText(/99.6% used · 0.5 GiB available/).waitFor();
    assert.ok(await refresh.isEnabled());
    const overflow = await page.locator("main").evaluate((element) => element.scrollWidth - element.clientWidth);
    assert.ok(overflow <= 1, `Horizontal overflow: ${overflow}px`);
  });
}
