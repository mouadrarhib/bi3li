import assert from "node:assert/strict";
import { after, test } from "node:test";
import { createServer } from "vite";

const vite = await createServer({
  configFile: false, appType: "custom", optimizeDeps: { noDiscovery: true },
  server: { middlewareMode: true, ws: false, watch: null },
});
after(() => vite.close());

const {
  latestRecommendationMessage, loadRecommendedPhotos, loadRecommendations, NewCustomerMessage, recordRecommendationFeedback,
} = await vite.ssrLoadModule("/src/features/conversations/recommendations.ts");
const { dispatchApprovedReply, getPreparedReply, loadReplyResources, loadReplySuggestion, requirePreparedSource } = await vite.ssrLoadModule(
  "/src/features/conversations/replySuggestions.ts",
);
const { sendSavedMedia, sendText } = await vite.ssrLoadModule("/src/features/conversations/api.ts");
const { pageSize } = await vite.ssrLoadModule("/src/features/resources/api.ts");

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
const reply = { suggested_reply: "Voici les dimensions.", supporting_resource_ids: [groupId], human_assistance_required: false };
const media = { id: itemId, resource_id: groupId, kind: "photo", filename: "van.jpg", mime_type: "image/jpeg", size_bytes: 1 };
const draft = { text: "Edited reply.", sourceIds: [] };

test("reads prepared drafts and current resources with GET requests only", async (t) => {
  const { signal } = new globalThis.AbortController();
  const requests = [];
  t.mock.method(globalThis, "fetch", async (path, options) => {
    assert.equal(options.method, "GET");
    requests.push(path);
    if (path === `${root}/prepared-reply`) return globalThis.Response.json({
      status: "ready", generation: "3", read_version: 4, message_id: messageId, suggestion: reply,
    });
    assert.match(path, /^\/api\/v1\/resources\/picker\?/);
    return globalThis.Response.json([pickerEntry()]);
  });

  const prepared = await getPreparedReply(conversationId, signal);
  assert.deepEqual(prepared.source, { ...source, generation: "3" });
  const result = await loadReplyResources(conversationId, prepared.suggestion, signal);
  assert.equal(result.text, reply.suggested_reply);
  assert.deepEqual(result.groups, [[pickerEntry()]]);
  await requirePreparedSource(conversationId, prepared.source, signal);
  assert.equal(requests.length, 3);
});

test("rejects a superseded preparation even if the inbound message version is unchanged", async (t) => {
  const { signal } = new globalThis.AbortController();
  t.mock.method(globalThis, "fetch", async () => globalThis.Response.json({
    status: "ready", generation: "4", read_version: 4, message_id: messageId, suggestion: reply,
  }));

  await assert.rejects(requirePreparedSource(conversationId, { ...source, generation: "3" }, signal),
    NewCustomerMessage);
});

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
    if (path === `${root}/messages/${messageId}/resource-recommendations` ||
      path === `${root}/messages/${messageId}/reply-suggestion`) {
      assert.equal(options.method, "POST");
      assert.equal(options.body, undefined);
      return globalThis.Response.json(payload, { headers: { "X-Recommendation-Id": itemId } });
    }
    const url = new globalThis.URL(path, "http://test");
    assert.equal(url.pathname, "/api/v1/resources/picker");
    assert.equal(url.searchParams.get("conversation_id"), conversationId);
    return globalThis.Response.json(url.searchParams.get("resource_id") === missingId ? [] : items);
  });
  return { requests, load: () => loadRecommendations(conversationId, source, controller.signal),
    loadReply: () => loadReplySuggestion(conversationId, source, controller.signal) };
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

test("a bulk photo reply includes later picker pages and sends the text after the full gallery", async (t) => {
  const { signal } = new globalThis.AbortController();
  const offsets = [];
  const entries = Array.from({ length: pageSize + 3 }, (_, position) => ({
    ...pickerEntry(),
    item: {
      ...pickerEntry().item, ...media, position, text: null, language: null,
      id: `00000000-0000-0000-0000-${String(position + 100).padStart(12, "0")}`,
    },
  }));
  t.mock.method(globalThis, "fetch", async (path, options) => {
    const url = new globalThis.URL(path, "http://test");
    assert.equal(url.pathname, "/api/v1/resources/picker");
    assert.equal(url.searchParams.get("conversation_id"), conversationId);
    assert.equal(url.searchParams.get("resource_id"), groupId);
    assert.equal(url.searchParams.get("kind"), "photo");
    assert.equal(options.signal, signal);
    const offset = Number(url.searchParams.get("offset"));
    offsets.push(offset);
    return globalThis.Response.json(entries.slice(offset, offset + pageSize + 1));
  });

  const photos = await loadRecommendedPhotos(conversationId, groupId, signal);
  assert.deepEqual(photos, entries.map(({ item }) => item));
  assert.deepEqual(offsets, [0, pageSize]);

  const steps = [];
  const result = await dispatchApprovedReply(draft, photos, async () => {}, async (step) => {
    steps.push(step);
    return "accepted";
  });
  assert.equal(result, "accepted");
  assert.deepEqual(steps, [...photos.map((resource) => ({ resource })), { draft }]);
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

test("loads a reply and its available resources without any send operation", async (t) => {
  const { loadReply, requests } = mockApi(t, { payload: { ...reply, supporting_resource_ids: [groupId, missingId] } });
  assert.deepEqual(await loadReply(), {
    text: reply.suggested_reply, needsHelp: false, groups: [[pickerEntry()]], unavailable: true,
  });
  assert.equal(requests.filter((path) => path.includes("/messages")).length, 1);
  assert.ok(requests.includes(`${root}/messages/${messageId}/reply-suggestion`));
});

test("distinguishes a handoff from no reply and discards suggestions generated for an outdated message", async (t) => {
  for (const needsHelp of [true, false]) {
    await t.test(`null reply with assistance ${needsHelp}`, async (scenario) => {
      const { loadReply } = mockApi(scenario, {
        payload: { suggested_reply: null, supporting_resource_ids: [], human_assistance_required: needsHelp },
      });
      assert.deepEqual(await loadReply(), { text: null, needsHelp, groups: [], unavailable: false });
    });
  }
  await t.test("new inbound while generating", async (scenario) => {
    const { loadReply } = mockApi(scenario, { payload: reply, versions: [4, 5] });
    await assert.rejects(loadReply, NewCustomerMessage);
  });
});

test("approval sends each selected attachment before the edited reply and rechecks freshness", async () => {
  const calls = [];
  const result = await dispatchApprovedReply(draft, [media], async () => { calls.push("check"); },
    async (step) => { calls.push(step); return "accepted"; });
  assert.equal(result, "accepted");
  assert.deepEqual(calls, ["check", { resource: media }, "check", { draft }]);
});

test("failed, uncertain, or stale attachment sends do not dispatch the reply", async () => {
  for (const result of ["failed", "uncertain"]) {
    const calls = [];
    assert.equal(await dispatchApprovedReply(draft, [media, media], async () => {},
      async (step) => { calls.push(step); return result; }), "attachment-stopped");
    assert.deepEqual(calls, [{ resource: media }]);
  }
  let checks = 0;
  const calls = [];
  await assert.rejects(dispatchApprovedReply(draft, [media], async () => {
    if (++checks === 2) throw new NewCustomerMessage();
  }, async (step) => { calls.push(step); return "accepted"; }), NewCustomerMessage);
  assert.deepEqual(calls, [{ resource: media }]);
});

test("assisted submissions transmit the version precondition and manual sends keep their contract", async (t) => {
  const calls = [];
  t.mock.method(globalThis, "fetch", async (path, options) => {
    calls.push([path, JSON.parse(options.body)]);
    return globalThis.Response.json({
      id: messageId, conversation_id: conversationId, idempotency_key: messageId,
      whatsapp_message_id: "mock", status: "sent", message_timestamp: "2026-01-01T00:00:00Z",
    }, { status: 201 });
  });
  const { signal } = new globalThis.AbortController();
  await sendSavedMedia(conversationId, messageId, media, signal, 4);
  await sendText(conversationId, messageId, draft.text, [], signal, 4);
  await sendText(conversationId, messageId, draft.text, [], signal);
  assert.deepEqual(calls, [
    [`${root}/messages/resource`, { item_id: itemId, expected_read_version: 4 }],
    [`${root}/messages`, { content: draft.text, resource_item_ids: [], expected_read_version: 4 }],
    [`${root}/messages`, { content: draft.text, resource_item_ids: [] }],
  ]);
});
