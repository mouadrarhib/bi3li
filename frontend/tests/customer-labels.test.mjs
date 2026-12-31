import assert from "node:assert/strict";
import { after, test } from "node:test";
import { createServer } from "vite";

const vite = await createServer({
  configFile: false, appType: "custom", optimizeDeps: { noDiscovery: true },
  server: { middlewareMode: true, ws: false, watch: null },
});
after(() => vite.close());

const { getConversation, listConversations, listLabels } = await vite.ssrLoadModule(
  "/src/features/conversations/api.ts",
);
const { labelInvalidation } = await vite.ssrLoadModule("/src/features/conversations/labelRealtime.ts");

const labelId = "00000000-0000-0000-0000-000000000001";
const accountId = "00000000-0000-0000-0000-000000000002";
const conversationId = "00000000-0000-0000-0000-000000000003";
const credit = { id: labelId, name: "Crédit", color: "blue", kind: "custom" };
const system = { id: "system:human_assistance", name: "Assistance humaine", color: "amber", kind: "system" };
const summary = {
  id: conversationId, status: "open", read_version: 1, unread_count: 1,
  last_message_at: null, last_message: null,
  contact: { profile_name: "Agence Nord", phone_number: "0" },
  whatsapp_account: { id: accountId, phone_number: "0", display_name: null, is_active: true },
  labels: [credit],
};

test("reads scoped counts, label-filtered pages and standalone summaries without history requests", async (t) => {
  const requests = [];
  t.mock.method(globalThis, "fetch", async (path, options) => {
    assert.equal(options.method, "GET");
    const url = new globalThis.URL(path, "http://test");
    requests.push(url.pathname);
    if (url.pathname === "/api/v1/labels") {
      assert.equal(url.searchParams.get("account_id"), accountId);
      return globalThis.Response.json([system, credit].map((label) => ({
        ...label, customer_count: Number(label.kind === "custom"),
      })));
    }
    if (url.pathname === "/api/v1/conversations") {
      assert.deepEqual(Object.fromEntries(url.searchParams), {
        label_id: labelId, account_id: accountId, unread: "true", search: "Agence", cursor: "next",
      });
      return globalThis.Response.json({ items: [summary], next_cursor: null, has_more: false });
    }
    assert.equal(url.pathname, `/api/v1/conversations/${conversationId}`);
    return globalThis.Response.json(summary);
  });
  const { signal } = new globalThis.AbortController();

  assert.deepEqual(await listLabels(accountId, signal), [
    { ...system, customerCount: 0 }, { ...credit, customerCount: 1 },
  ]);
  const page = await listConversations(
    { label: labelId, account: accountId, unread: "true", search: "Agence" }, "next", signal,
  );
  assert.deepEqual(page.items[0].labels, [credit]);
  assert.deepEqual((await getConversation(conversationId, signal)).labels, [credit]);
  assert.equal(requests.length, 3);
});

test("routes label events separately from message, preparation and fiche refreshes", () => {
  const definition = { label_id: labelId };
  assert.equal(labelInvalidation("label.created", definition), "catalog");
  assert.equal(labelInvalidation("label.updated", definition), "summaries");
  assert.equal(labelInvalidation("label.deleted", definition), "summaries");
  assert.equal(labelInvalidation("contact.labels_updated", definition), null);
  assert.equal(labelInvalidation("contact.labels_updated", { ...definition, contact_id: accountId }), "summaries");
  for (const type of ["message.received", "reply_preparation.updated", "fiche.updated"]) {
    assert.equal(labelInvalidation(type, definition), null);
  }
});
