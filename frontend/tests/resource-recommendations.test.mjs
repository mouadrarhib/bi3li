import assert from "node:assert/strict";
import { after, test } from "node:test";
import { createServer } from "vite";

const vite = await createServer({
  configFile: false, appType: "custom", optimizeDeps: { noDiscovery: true },
  server: { middlewareMode: true, ws: false, watch: null },
});
after(() => vite.close());

const {
  latestRecommendationMessage, loadRecommendations, NewCustomerMessage, recordRecommendationFeedback,
} = await vite.ssrLoadModule("/src/features/conversations/recommendations.ts");

const conversationId = "00000000-0000-0000-0000-000000000001";
const messageId = "00000000-0000-0000-0000-000000000002";
const groupId = "00000000-0000-0000-0000-000000000003";
const itemId = "00000000-0000-0000-0000-000000000004";
const missingId = "00000000-0000-0000-0000-000000000005";
const source = { messageId, readVersion: 4 };
const root = `/api/v1/conversations/${conversationId}`;
const message = { id: messageId, direction: "inbound", type: "text", text: "Send the details", attachments: [] };
const proposal = {
  intent: "resource_request", vehicle_id: null, recommended_resource_ids: [groupId],
  human_assistance_required: false,
};

function conversation(version) {
  return {
    id: conversationId, status: "open", read_version: version, unread_count: 0, last_message: null,
    last_message_at: null, contact: { profile_name: null, phone_number: "+10000000000" },
    whatsapp_account: { id: groupId, phone_number: "+10000000001", display_name: null, is_active: true },
  };
}

function pickerEntry(visibility = "customer_facing") {
  return {
    resource: {
      id: groupId, title: "Brochure", category: "Sales", vehicle_model_id: null,
      created_at: "2026-01-01", archived: false, favorite: false,
    },
    item: {
      id: itemId, resource_id: groupId, title: "Dimensions", kind: "text", language: "fr", visibility,
      position: 0, text: "Dimensions of the vehicle", mime_type: null, filename: null, size_bytes: null,
    },
    last_sent_at: null,
  };
}

function mockApi(t, { versions = [4, 4], payload = proposal, items = [pickerEntry()] } = {}) {
  const history = [...versions];
  const controller = new globalThis.AbortController();
  const requests = [];
  t.mock.method(globalThis, "fetch", async (path, options) => {
    assert.equal(options.signal, controller.signal);
    requests.push(path);
    if (path === root) return globalThis.Response.json(conversation(history.shift()));
    if (path === `${root}/messages/${messageId}/resource-recommendations`) {
      assert.equal(options.method, "POST");
      assert.equal(options.body, undefined);
      return globalThis.Response.json(payload, { headers: { "X-Recommendation-Id": itemId } });
    }
    const url = new globalThis.URL(path, "http://test");
    assert.equal(url.pathname, "/api/v1/resources/picker");
    assert.equal(url.searchParams.get("conversation_id"), conversationId);
    return globalThis.Response.json(url.searchParams.get("resource_id") === missingId ? [] : items);
  });
  return { requests, load: () => loadRecommendations(conversationId, source, controller.signal) };
}

test("uses the latest inbound message, including completed voice transcripts", () => {
  const outbound = { ...message, id: itemId, direction: "outbound" };
  assert.deepEqual(latestRecommendationMessage([message, outbound]), { id: messageId, text: message.text });
  const voice = { ...message, id: missingId, type: "audio", text: null };
  assert.equal(latestRecommendationMessage([message, voice]), undefined);
  const completed = { ...voice, attachments: [{ transcription: { status: "completed", text: "عافاك" } }] };
  assert.deepEqual(latestRecommendationMessage([message, completed]), { id: missingId, text: "عافاك" });
});

test("keeps assistance and resolves recommended groups through the scoped picker", async (t) => {
  const { load } = mockApi(t, {
    payload: { ...proposal, human_assistance_required: true, recommended_resource_ids: [groupId, missingId] },
  });
  const response = await load();
  assert.equal(response.needsHelp, true);
  assert.deepEqual(response.groups, [[pickerEntry()]]);
  assert.equal(response.reviewId, itemId);
});

test("sends only a decision and distinct selected resource IDs", async (t) => {
  const bodies = [];
  t.mock.method(globalThis, "fetch", async (path, options) => {
    assert.equal(path, `/api/v1/conversations/recommendation-feedback/${itemId}`);
    assert.equal(options.method, "POST");
    bodies.push(JSON.parse(options.body));
    return new globalThis.Response(null, { status: 204 });
  });
  await recordRecommendationFeedback(itemId, [groupId, missingId, groupId]);
  await recordRecommendationFeedback(itemId, []);
  assert.deepEqual(bodies, [
    { action: "select", selected_resource_ids: [groupId, missingId] },
    { action: "dismiss" },
  ]);
});

test("does not request recommendations for a stale customer version", async (t) => {
  const { load, requests } = mockApi(t, { versions: [5] });
  await assert.rejects(load, NewCustomerMessage);
  assert.deepEqual(requests, [root]);
});

test("discards a recommendation when a message arrives during the request", async (t) => {
  const { load } = mockApi(t, { versions: [4, 5] });
  await assert.rejects(load, NewCustomerMessage);
});

test("rejects malformed model results and internal picker items", async (t) => {
  await t.test("invalid recommendation ID", async (scenario) => {
    const { load, requests } = mockApi(scenario, {
      payload: { ...proposal, recommended_resource_ids: ["not a UUID"] },
    });
    await assert.rejects(load, { message: "Bi3Li returned an unexpected API response." });
    assert.equal(requests.length, 2);
  });
  await t.test("internal item", async (scenario) => {
    const { load } = mockApi(scenario, { items: [pickerEntry("internal")] });
    await assert.rejects(load, { message: "Bi3Li returned an unexpected API response." });
  });
});
