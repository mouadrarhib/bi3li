import assert from "node:assert/strict";
import { createRequire } from "node:module";
import { readFileSync } from "node:fs";

const require = createRequire(new URL("../frontend/package.json", import.meta.url));
const { chromium } = require("playwright-core");
const { port, token } = JSON.parse(readFileSync(0, "utf-8"));
const origin = `https://localhost:${port}`;
const browser = await chromium.launch({
  executablePath: process.env.CHROME_PATH || "/usr/bin/google-chrome",
  headless: true,
});
try {
  const context = await browser.newContext({ ignoreHTTPSErrors: true, reducedMotion: "reduce" });
  await context.addCookies([{ name: "bi3li_session", value: token, url: origin }]);
  // Only the fixture origin is allowed; nothing leaves the local staging stack.
  await context.route("**/*", (route) => route.request().url().startsWith(`${origin}/`) ? route.continue() : route.abort());
  const page = await context.newPage();
  await page.goto(`${origin}/operations`);
  await page.getByRole("heading", { name: "Outbound dispatch is paused" }).waitFor();
  await page.getByRole("heading", { name: "Service health and backups" }).waitFor();
  assert.equal(await page.getByRole("button", { name: "Authorize dispatch" }).isDisabled(), true);
  for (const width of [360, 390, 430, 768, 1440]) {
    await page.setViewportSize({ width, height: 850 });
    const overflow = await page.locator(".dashboard-main").evaluate((main) => main.scrollWidth > main.clientWidth);
    assert.equal(overflow, false, `Operations overflow at ${width}px`);
    const button = await page.getByRole("button", { name: "Record do not resend" }).first().boundingBox();
    assert.ok(button && button.height >= 44, `Review target at ${width}px`);
  }
  console.log("PASS: protected Operations browser view at 360, 390, 430, 768 and 1440px");
} finally {
  await browser.close();
}
