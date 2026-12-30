import assert from "node:assert/strict";
import { Buffer } from "node:buffer";
import { after, before, test } from "node:test";
import { URL } from "node:url";
import { chromium } from "playwright-core";
import { preview } from "vite";

const id = (n) => `00000000-0000-0000-0000-${String(n).padStart(12, "0")}`;
const conversationId = id(1);
const messageId = id(2);
const groupId = id(3);
const root = `/api/v1/conversations/${conversationId}`;
const timestamp = "2026-01-01T12:00:00Z";
const editedReply = "Merci, voici les éléments que j’ai sélectionnés.";
const resource = {
  id: groupId, title: "Trafic", category: "Sales", vehicle_model_id: null,
  created_at: timestamp, archived: false, favorite: false,
};
const items = [
  ["photo", "Photo", "png", "image/png"],
  ["audio", "Audio", "ogg", "audio/ogg"],
  ["video", "Video", "mp4", "video/mp4"],
  ["document", "PDF", "pdf", "application/pdf"],
].map(([kind, title, extension, mime_type], position) => ({
  id: id(position + 10), resource_id: groupId, kind, title, position, mime_type,
  filename: `${title}.${extension}`, size_bytes: 100, language: null, text: null, visibility: "customer_facing",
}));
const photo = Buffer.from(
  "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jf2sAAAAASUVORK5CYII=",
  "base64",
);
const mediaPath = (item) => `/api/v1/resources/${groupId}/items/${item.id}/preview`;
const account = { id: id(4), phone_number: "+12025550100", display_name: "Sales", is_active: true };

let browser;
let server;
let origin;

before(async () => {
  server = await preview({ configFile: false, preview: { host: "127.0.0.1", port: 0 } });
  origin = `http://127.0.0.1:${server.httpServer.address().port}`;
  browser = await chromium.launch();
});

after(async () => {
  await browser?.close();
  await server?.close();
});

async function inbox(t, { width = 1440, mobile = false, attachmentStatus = "sent" } = {}) {
  const page = await browser.newPage({
    viewport: { width, height: mobile ? 780 : 900 }, hasTouch: mobile, reducedMotion: "reduce",
  });
  t.after(() => page.close());
  page.setDefaultTimeout(4000);
  let version = 4;
  let socket;
  const sends = [];
  await page.routeWebSocket("**/api/v1/ws", (route) => { socket = route; });
  await page.route("**/*", async (route) => {
    const req = route.request();
    const url = new URL(req.url());
    if (url.origin !== origin) return route.abort();
    const { pathname: path } = url;
    if (!path.startsWith("/api/")) return route.continue();
    const json = (value, status = 200) => route.fulfill({ json: value, status });
    const details = {
      id: conversationId, status: "open", read_version: version, unread_count: 0,
      last_message: null, last_message_at: timestamp, whatsapp_account: account,
      contact: { profile_name: "Customer", phone_number: "+12025550101" },
    };
    const history = [{
      id: version === 4 ? messageId : id(5), direction: "inbound", message_type: "text",
      content: "Bonjour, envoyez-moi les infos du Trafic.", attachments: [], status: "received",
      idempotency_key: null, message_timestamp: timestamp, reply_to: null, reply_to_id: null,
    }];
    const list = (entries) => json({ items: entries, next_cursor: null, has_more: false });
    if (path === "/api/v1/auth/me") return json({ id: id(6), email: "sales@example.test", full_name: "Test Seller" });
    if (path === "/api/v1/whatsapp/accounts") return json([account]);
    if (path === "/api/v1/conversations") return list([details]);
    if (path === root) return json(details);
    if (path === `${root}/messages` && req.method() === "GET") return list(history);
    if (path.endsWith("/reply-suggestion")) return json({
      suggested_reply: "Voici les ressources du Trafic.",
      supporting_resource_ids: [groupId], human_assistance_required: false,
    });
    if (path === "/api/v1/resources/picker") {
      return json(items.map((item) => ({ item, resource, last_sent_at: null })));
    }
    if (path === mediaPath(items[0])) return route.fulfill({ contentType: "image/png", body: photo });
    // Keep the media preload pending; these tests cover dialog lifecycle, not decoding.
    if (items.slice(1, 3).some((item) => path === mediaPath(item))) return;
    if (req.method() === "POST" && (path === `${root}/messages` || path === `${root}/messages/resource`)) {
      const body = req.postDataJSON();
      sends.push({ path, body });
      const status = path.endsWith("/resource") ? attachmentStatus : "sent";
      return json({
        id: id(30 + sends.length), conversation_id: conversationId, whatsapp_message_id: "mock",
        idempotency_key: req.headers()["idempotency-key"], message_timestamp: timestamp, status,
      }, { sent: 201, pending: 202, failed: 502 }[status]);
    }
    return json({ detail: "Not mocked" }, 404);
  });
  const open = (locator) => mobile ? locator.tap() : locator.click();
  await page.goto(`${origin}/conversations/${conversationId}`);
  await open(page.getByRole("button", { name: "Suggest reply", exact: true }));
  const editor = page.getByRole("dialog", { name: "Reply suggestion", exact: true });
  const draft = editor.getByRole("textbox", { name: "Reply draft" });
  await draft.fill(editedReply);
  await editor.getByRole("checkbox", { name: "Include Photo", exact: true }).check();
  await editor.getByRole("checkbox", { name: "Include PDF", exact: true }).check();
  return {
    page, editor, draft, open, sends,
    receiveMessage() {
      version++;
      assert.ok(socket);
      socket.send(JSON.stringify({
        type: "message.received", event_id: id(25), timestamp, data: { conversation_id: conversationId },
      }));
    },
  };
}

test("an edited text-only reply sends directly with no confirmation checkbox", async (t) => {
  const { page, editor, draft, sends } = await inbox(t);
  await editor.getByRole("checkbox", { name: "Include Photo", exact: true }).uncheck();
  await editor.getByRole("checkbox", { name: "Include PDF", exact: true }).uncheck();
  assert.equal(await editor.getByRole("checkbox", { name: /^I checked/ }).count(), 0);
  const send = editor.getByRole("button", { name: "Send reply only", exact: true });
  await draft.fill(" ");
  assert.equal(await send.isDisabled(), true);
  await draft.fill(editedReply);
  assert.deepEqual(sends, []);
  const response = page.waitForResponse((result) =>
    result.url().endsWith(`${root}/messages`) && result.request().method() === "POST");
  await send.click();
  assert.equal((await response).status(), 201);
  assert.deepEqual(sends, [
    { path: `${root}/messages`, body: { content: editedReply, resource_item_ids: [], expected_read_version: 4 } },
  ]);
});

for (const [width, mobile, previews] of [
  [1440, false, items], [390, true, items],
  [360, true, items.slice(0, 1)], [430, true, items.slice(0, 1)], [768, false, items.slice(0, 1)],
]) {
  for (const item of previews) {
    test(`${item.title} preview preserves the reply editor at ${width}px`, async (t) => {
      const { page, editor, draft, open, sends } = await inbox(t, { width, mobile });
      const trigger = editor.getByRole("button", { name: `Preview ${item.title}`, exact: true });
      const dialog = page.getByRole("dialog", { name: item.title, exact: true });
      for (const escape of [false, true]) {
        await open(trigger);
        await dialog.waitFor();
        const bounds = await dialog.boundingBox();
        assert.ok(bounds && bounds.x >= 0 && bounds.x + bounds.width <= width);
        if (item.kind === "photo") {
          await dialog.getByRole("img", { name: item.title }).evaluate((image) => image.decode());
        } else if (item.kind === "document") {
          assert.equal(await dialog.getByRole("link", { name: "Download PDF" }).getAttribute("href"),
            `${mediaPath(item)}?download=true`);
        } else {
          assert.equal(await dialog.locator(item.kind).getAttribute("src"), mediaPath(item));
        }
        if (escape) await page.keyboard.press("Escape");
        else await open(dialog.getByRole("button", { name: "Close dialog", exact: true }));
        await dialog.waitFor({ state: "detached" });
        assert.equal(await editor.isVisible(), true, "closing the preview must not dismiss the editor");
        assert.equal(await draft.inputValue(), editedReply);
        assert.equal(await editor.getByRole("checkbox", { name: "Include Photo", exact: true }).isChecked(), true);
        assert.equal(await editor.getByRole("checkbox", { name: "Include PDF", exact: true }).isChecked(), true);
        assert.equal(await editor.getByRole("button", { name: "Send reply + 2", exact: true }).isEnabled(), true);
      }
      assert.deepEqual(sends, []);
      await open(editor.getByRole("button", { name: "Close dialog", exact: true }));
      await editor.waitFor({ state: "detached" });
    });
  }
}

test("approval after preview sends the selected items once, then the edited reply", async (t) => {
  const { page, editor, sends } = await inbox(t);
  await editor.getByRole("button", { name: "Preview PDF", exact: true }).click();
  const dialog = page.getByRole("dialog", { name: "PDF", exact: true });
  await dialog.getByRole("button", { name: "Close dialog" }).click();
  await dialog.waitFor({ state: "detached" });
  const textResponse = page.waitForResponse((response) =>
    response.url().endsWith(`${root}/messages`) && response.request().method() === "POST");
  await editor.getByRole("button", { name: "Send reply + 2", exact: true }).evaluate((button) => {
    button.click();
    button.click();
  });
  assert.equal((await textResponse).status(), 201);
  assert.deepEqual(sends, [
    { path: `${root}/messages/resource`, body: { item_id: items[0].id, expected_read_version: 4 } },
    { path: `${root}/messages/resource`, body: { item_id: items[3].id, expected_read_version: 4 } },
    { path: `${root}/messages`, body: { content: editedReply, resource_item_ids: [], expected_read_version: 4 } },
  ]);
});

test("a new inbound message invalidates an editor even while a preview is open", async (t) => {
  const { page, editor, receiveMessage, sends } = await inbox(t, { width: 390, mobile: true });
  await editor.getByRole("button", { name: "Preview Photo", exact: true }).tap();
  const dialog = page.getByRole("dialog", { name: "Photo", exact: true });
  await dialog.waitFor();
  receiveMessage();
  await dialog.waitFor({ state: "detached" });
  await editor.waitFor({ state: "detached" });
  assert.deepEqual(sends, []);
});

for (const attachmentStatus of ["failed", "pending"]) {
  test(`${attachmentStatus} attachment after preview stops remaining sends`, async (t) => {
    const { page, editor, sends } = await inbox(t, { attachmentStatus });
    await editor.getByRole("button", { name: "Preview Audio", exact: true }).click();
    const dialog = page.getByRole("dialog", { name: "Audio", exact: true });
    await dialog.getByRole("button", { name: "Close dialog" }).click();
    await dialog.waitFor({ state: "detached" });
    await editor.getByRole("button", { name: "Send reply + 2", exact: true }).click();
    await page.getByText("An attachment couldn’t be confirmed. The reply and any remaining attachments were not sent.")
      .waitFor();
    assert.deepEqual(sends, [
      { path: `${root}/messages/resource`, body: { item_id: items[0].id, expected_read_version: 4 } },
    ]);
  });
}
