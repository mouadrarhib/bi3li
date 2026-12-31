import { appendFileSync, readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { chromium } from "../../frontend/node_modules/playwright-core/index.mjs";

const directory = new URL("./.live/staging/", import.meta.url);
const env = Object.fromEntries(readFileSync(new URL("backend/.env", directory), "utf8")
  .trim().split("\n").map((line) => line.split(/=(.*)/s, 2)));
const origin = "http://127.0.0.1:5178";
const write = (kind, data = {}) => appendFileSync(
  fileURLToPath(new URL("browser.jsonl", directory)),
  JSON.stringify({ kind, at_ms: Date.now(), ...data }) + "\n",
  { mode: 0o600 },
);

const browser = await chromium.launch({ executablePath: "/usr/bin/google-chrome" });
try {
  const context = await browser.newContext({ viewport: { width: 1440, height: 900 } });
  await context.addCookies([{
    name: "bi3li_session", value: env.STAGING_BROWSER_SESSION, url: origin, httpOnly: true,
  }]);
  await context.route("**/*", (route) => {
    const url = new URL(route.request().url());
    return url.origin === origin ? route.continue() : route.abort();
  });
  const page = await context.newPage();
  await page.exposeBinding("recordStagingToken", (_source, entry) => write("visible", entry));
  await page.addInitScript(() => {
    const seen = new Set();
    const scan = () => {
      const links = [...document.querySelectorAll(".inbox-thread")];
      for (const [rank, element] of links.entries()) {
        if (!element.getClientRects().length) continue;
        const tokens = element.innerText.match(/\bm1265-[a-z0-9-]{1,32}\b/gi) ?? [];
        for (const label of tokens) {
          if (seen.has(label)) continue;
          seen.add(label);
          requestAnimationFrame(() => requestAnimationFrame(() => window.recordStagingToken({
            label, visible_ms: performance.timeOrigin + performance.now(), rank: rank + 1,
            unread: element.querySelector(".inbox-unread")?.getAttribute("aria-label") ?? "0 unread",
          })));
        }
      }
    };
    new MutationObserver(scan).observe(document, {
      childList: true, subtree: true, characterData: true,
    });
    window.addEventListener("load", scan, { once: true });
  });
  page.on("websocket", (socket) => {
    if (!socket.url().endsWith("/api/v1/ws")) return;
    socket.on("framereceived", ({ payload }) => {
      const event = JSON.parse(String(payload));
      write("ws_event", {
        event: event.type, message: event.data?.message_id, status: event.data?.status,
        conversation: event.data?.conversation_id,
      });
    });
    socket.on("close", () => write("socket_close"));
    write("socket_open");
  });
  await page.goto(`${origin}/conversations`);
  const response = await page.request.get(`${origin}/api/v1/auth/me`);
  if (!response.ok()) throw new Error("The staging account did not authenticate.");
  await page.locator(".inbox-list").waitFor();
  write("ready");
  console.log("Authenticated Bi3Li inbox observer ready.");
  await new Promise((resolve) => process.once("SIGTERM", resolve));
} finally {
  await browser.close();
}
