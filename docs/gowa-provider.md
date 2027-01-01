# Experimental GoWA provider

Meta Cloud API remains the default. Migration `f2c3647a821e` gives existing
WhatsApp accounts a `meta` provider default and adds GoWA bindings, contact
aliases, delivery deduplication and pending receipts. Existing Meta IDs,
inbox API responses and WebSocket event shapes are preserved. The running
[standalone GoWA v10.11.1 lab](../evaluation/gowa/recovery-evaluation.md) is
unchanged. This milestone applies migrations only on disposable test databases.

## Enable in a separately approved pilot

1. Use the pinned GoWA release on a private network. Configure the paired slot
   with a device API key (`whatsapp:read`; add `whatsapp:send` only for
   approved manual sends). Use a separate generated webhook secret for each
   slot. Use authenticated stored files (`APP_STATICS_REQUIRE_AUTH=true`).
   Don't re-pair or reassign a bound slot with Bi3Li enabled; disable its
   binding and rotate its API key and signing secret before reassignment.
2. Apply `alembic upgrade head` in the approved Bi3Li environment. Set
   `GOWA_ENABLED=true` and `GOWA_BASE_URL` to a trusted GoWA origin (HTTPS,
   or HTTP loopback for a local backend). Populate `GOWA_DEVICES`, a JSON map
   keyed by slot, with `api_key` and `webhook_secret` in the backend's private
   `.env`. Keep `GOWA_OUTBOUND_ENABLED=false` initially. To allow approved
   manual sends later, enable that switch and set the slot's
   `authorized_recipient` to the approved international number.
3. From `backend/`, bind an **already paired** slot to the correct Bi3Li owner:

   ```sh
   python -m app.cli associate-gowa --slot example-slot \
     --email owner@example.com --number 12025550101
   ```

   The command checks the paired JID with the device key and requires
   confirmation. It neither pairs nor sends. Select the appropriate account
   using the existing account/conversation selector; the account is labeled
   **GoWA (experimental)**. Do not convert or share an active Meta binding.
4. Point only that device's webhook to
   `<private-Bi3Li-origin>/api/v1/whatsapp/gowa/webhook/<slot>` with the matching
   secret. Subscribe to `message,message.ack`; keep raw payloads disabled.
   Configure `WHATSAPP_AUTO_DOWNLOAD_MEDIA=false` for the GoWA instance used
   by Bi3Li. The standalone evaluation showed GoWA's explicit download
   endpoint independently writes a file even if its auto-download already
   saved one. Disabling the first write and storing each verified attachment
   once in Bi3Li avoids the normal duplicate. Keep upstream media retention
   private and use the [cleanup guidance](../evaluation/gowa/recovery-evaluation.md#media-retention-and-validation);
   the adapter does not delete GoWA files. These settings were not applied
   to the live lab.

The owner-only `GET /api/v1/whatsapp/gowa/accounts/{account_id}/status`
returns `ready` only when the scoped GoWA status endpoint succeeds and the
paired JID matches. It does not use `/health`, which stayed green during the
observed GoWA PostgreSQL failure.

## Compte → Connexion WhatsApp (v1.0.4)

For an approved private GoWA origin, set `GOWA_MANAGEMENT_ENABLED=true` in
the **backend-only** configuration. This switch is independent of `GOWA_ENABLED`
(intake) and the outbound switches. Configure the intended slots under
`GOWA_DEVICES`. Read-only slots need `whatsapp:read`; to allow pairing,
reconnection and logout on one specific slot, also grant `whatsapp:session`
to its device key in GoWA and explicitly set `manage_session: true` on that
slot in Bi3Li. Keep read-only slots unprivileged. GoWA must require
authentication on static files and the QR image origin must match
`GOWA_BASE_URL`.

Use `associate-gowa` above to verify and associate an already connected slot
without touching its session. To prepare an empty slot, provision its key
and slot in GoWA. Set `pairing_owner` to the Bi3Li owner's email and
`pairing_number` to the expected international number on that managed slot
in `GOWA_DEVICES`. The owner can then select **Connecter WhatsApp** even if
they have no WhatsApp binding. Recent MFA is required before the app reserves
the slot or starts pairing. The `associate-gowa --reserve` command is also
available for operator provisioning. The reservation
belongs to the named Bi3Li owner and is inactive until verified. The number
is fixed at reservation time; neither the browser nor a mismatched QR scan
can change it. Existing associations are never transferred to a different
owner by either command.

In **Compte → Connexion WhatsApp**, reconnect a disconnected saved session
or display a QR when no saved session exists. Sign in with your authenticator
first; if a trusted browser skipped the prompt, sign out using **Forget
this browser** and sign back in. Keep the page open while pairing so it can
verify the scan in the same browser session. After the displayed code
expires, request a new one. If the code was scanned but the verification
window closed, a private operator can verify the exact number with the
read-only `associate-gowa` command after the pending window has ended.
An unexpected number stays unbound; have the operator inspect that specific
slot before trying again.

Explicit disconnection requires confirmation and recent MFA. It preserves
the Bi3Li account and its data, disables its GoWA binding and any automatic
sending opt-in targeting it, and logs out the slot in GoWA. A later verified
pairing does not reactivate automatic sending. These connection operations
do not trigger history reconciliation.

The account panel is available at `/dashboard#dashboard-whatsapp`. On the
local Docker pilot, a backend-only overlay may mount the private GoWA `.env`
file on the API. If GoWA uses plain HTTP, attach its existing container to the
pilot's existing internal `speech` network with the alias `bi3li-gowa.internal`.
Use `GOWA_BASE_URL=http://bi3li-gowa.internal:3000` and explicitly set
`GOWA_PRIVATE_MANAGEMENT_HTTP=true`. This exact HTTP origin is accepted only
with management on and all three GoWA intake/outbound/automatic switches off.
Reapply the network attachment if the GoWA container is recreated. Keep the
GoWA port bound to loopback and use a device-specific key on each slot.

## Integration architecture

`backend/app/whatsapp/provider.py` defines the shared messaging and media
interfaces. The existing Meta Cloud API client and the GoWA client implement
the provider operations; the conversation service owns the durable send
reservation, outbound state and event publication for both. GoWA's inbound
router verifies the slot and signatures, and its intake service normalizes
events before handing them to the shared inbox path. The GoWA-specific
account, alias, webhook delivery and pending receipt records remain in the
WhatsApp feature. AI workers and the frontend use the existing conversation,
resource and WebSocket contracts.

## Behavior and recovery

- Inbound private chats authenticate both GoWA signatures and require a
  fresh attempt timestamp, the configured slot, and the expected paired
  identity. A delivery marker and normalized inbox changes commit together
  before HTTP acknowledgment. Replaying an accepted webhook is safe; a
  conflicting body under the same request ID is rejected. Message IDs are
  scoped to the provider, account and canonical contact. Explicit phone/LID
  aliases can join one contact; ambiguous mappings fail closed. LID-only
  contacts cannot be used as phone-authorized send targets.
- Linked-phone sends appear as outbound activity and do not increment unread
  counts or trigger inbound automation. Only observed `delivered` and `read`
  update outbound statuses. Early receipts can be applied when the linked
  phone message arrives. Own-account reads and `played` do not masquerade as
  recipient `read`. Bi3Li publishes the existing owner-scoped WebSocket events
  after commit; there is no GoWA polling for normal reception.
- The existing send authorization, service window, storage checks
  and operational hold still apply. GoWA automatic sending is off by default.
  Before a GoWA request, Bi3Li persists the send reservation and the ID
  derived from its stable GoWA idempotency key. An ambiguous request remains
  pending. Reusing the Bi3Li idempotency key returns that reservation without
  automatically resending.
- For a gap in an existing conversation, the owner can submit
  `POST /api/v1/whatsapp/gowa/conversations/{conversation_id}/reconcile` with
  `{"since":"<UTC ISO-8601 time>"}`. If the first message of a chat was missed,
  use `POST /api/v1/whatsapp/gowa/accounts/{account_id}/reconcile` with an
  additional `chat` field containing the specific direct-chat JID. Requests
  cover up to seven days and 500 stored messages; `truncated` means the
  window may be incomplete. Recovery imports message history without
  triggering AI or dispatch. It does not recover uncaptured receipts or
  create synthetic receipt timestamps. If GoWA narrowly confirms an unknown
  outbound message ID in history, Bi3Li marks it `sent`, not `delivered`.
- The media worker uses authenticated content type, length and SHA-256, even
  when GoWA's file response is `application/octet-stream`. It fetches a
  protected same-origin, slot-bound file without redirecting, then reuses
  the existing private content validation, storage and transcription path.
  Historic media without checksum metadata remains an unavailable
  attachment until authenticated metadata arrives. Reconciliation also
  removes that account's expired delivery markers (two days) and unmatched
  receipts (seven days). Neither operation deletes inbox history.

To stop the pilot without removing data, set the GoWA feature and outbound
flags to `false` and remove the private webhook target in GoWA. Do not use
migration downgrade as a kill switch: it refuses to run while GoWA bindings
exist. Keep `eval-b` unpaired until multi-account testing is separately
authorized.

## Intelligent automation (Milestone 12.6.6)

For the separately authorized mode for new customer conversations, see
[GoWA production automatic replies](gowa-production-replies.md). The
single-recipient test mode below retains its existing restrictions.

GoWA uses the same inbox intake, voice-note transcription and completed-transcript
scheduling, Client Fiche jobs, recommendations, reply preparation and human
assistance as Meta. Linked-phone messages are stored as salesperson messages.
They can invalidate a prepared customer reply, including when the phone reply
shares the customer's provider timestamp. Recovered history does not enqueue AI.

Migration `8e5a21c7316b` keeps existing Meta opt-ins and starts GoWA opted out.
For an approved pilot, configure `GOWA_AUTOMATIC_ENABLED=true` and
`GOWA_OUTBOUND_ENABLED=true` in addition to the existing inbound configuration.
Set `auto_send_test_recipient` on the bound slot to the same international
number as its `authorized_recipient`. Enable reply preparation for the owner
and keep the private AI policy, pricing and budgets active. With the owner's
authenticated session, use:

```http
PATCH /api/v1/account/automatic-sending?account_id=<owned-gowa-account-uuid>
Content-Type: application/json

{"enabled":true}
```

`GET` on the same URL reports eligibility and activation. Activation is scoped
to one provider/account per owner. A request without `account_id` still
activates Meta. To stop, set `GOWA_AUTOMATIC_ENABLED=false` and send
`{"enabled":false}` to the same settings endpoint. Disable the outbound flag
and restore a read-only key if manual sending is also finished. Failed or
ambiguous submissions stop the pilot. There is no automatic retry of an
uncertain send or automatic follow-up.

See the [automation evaluation](../evaluation/gowa/automation-evaluation.md)
for the offline comparison, fresh-media procedure, and proposed live AI test.

## Offline verification

The provider replay benchmark uses a sanitized representation of the
captured incoming `m1262-in-01` event with regenerated IDs/timestamps, and
equivalent Meta text events. It alternates providers against the real
FastAPI handlers and a disposable PostgreSQL cluster. It measures response
and the existing post-commit publish call, excluding the handset, network,
actual socket delivery, media download and AI.

```sh
cd backend
BI3LI_GOWA_REPLAY_TRACE=../evaluation/gowa/.live/trace.jsonl \
  python -m pytest -q -s tests/integration/test_gowa_provider.py
```

Omit `BI3LI_GOWA_REPLAY_TRACE` to run a reconstructed fixture without local
evidence. The private trace is not checked into the project.

| Local replay, milliseconds (40 text events per provider) | Meta median / p95 / max | GoWA median / p95 / max |
|---|---:|---:|
| Request construction and signing to webhook response | 34.33 / 38.56 / 41.76 | 38.72 / 44.63 / 45.89 |
| Request construction and signing to post-commit publish | 31.83 / 36.23 / 38.63 | 36.08 / 41.64 / 42.66 |

At the 12.6.4 provider-adapter checkpoint, 1,271 backend unit tests,
8 GoWA/provider PostgreSQL tests and
39 existing reply-preparation, operations and conversation-assistance PostgreSQL
tests passed. The existing offline workflow suite passed 45/45 scenarios,
including 26/26 eligible responses and 26/26 resource selections, with zero
unauthorized dispatches or duplicates using simulated WhatsApp. Those results
exercise existing workflows with reconstructed AI responses, not GoWA-driven
AI delivery. Migration tests verified an existing Meta binding through upgrade
and checked that Alembic found no schema drift.

## Pilot evidence and remaining limits

- [Standalone delivery and media](../evaluation/gowa/live-evaluation.md) and
  [recovery tests](../evaluation/gowa/recovery-evaluation.md) cover the pinned
  provider in the local lab. [Bi3Li staging](../evaluation/gowa/staging-evaluation.md)
  records manual delivery, authenticated media, WebSocket latency and replay
  deduplication. The Meta timing control used synthetic traffic.
- [Automation comparison](../evaluation/gowa/automation-evaluation.md)
  records the offline Meta/GoWA comparison and two approved live DeepSeek
  scenarios with simulated dispatch. The [final live check](../evaluation/gowa/final-live-automation.md)
  records fresh inbound media and the one approved automatic gallery with
  actual delivery and read receipts. These are scoped results, not the full
  unseen-suite AI reliability gate or production load/capacity evidence.
- Two-account scoping was verified offline. Only one device was connected for
  live testing; isolation with two concurrently paired accounts is unverified.
- The lab verified reconnect and reconciliation of known stored messages.
  No new message was sent during an outage, so recovery of outage-time
  messages remains unverified.
- GoWA is an unofficial WhatsApp client. Account restrictions or suspension
  remain possible even when the integration works. Keep Meta Cloud API as the
  default and use GoWA only for explicitly approved private pilots.

Raw traces, credentials, device sessions, handset messages, test media and
temporary evaluation artifacts stay in ignored private storage. The reports
above preserve sanitized results and benchmark methodology.

## Closeout verification

The offline voice-note regression starts with a fresh signed GoWA webhook and
a checksum-verified mock download. A push-to-talk message queues one pending
transcription with automatic transcription enabled. A repeated delivery and a
second download pass do not create another job. With the setting disabled, the
voice media still downloads and no transcription is queued. The queued case
completes through the existing worker with a stubbed speech model.

The migration head is `8e5a21c7316b` following `f2c3647a821e`. Disposable
PostgreSQL tests verified upgrade, downgrade and re-upgrade, preservation of
existing Meta bindings, and no Alembic schema drift. The original staging
inbox remains at `f2c3647a821e`; the separate one-shot automation snapshot
was migrated to head. No public environment was migrated for closeout.

Both staging databases ended with automatic reply preparation and sending
disabled, no active test-recipient opt-in, and the DeepSeek policy off. The
temporary egress gate is closed. GoWA reports a read-only key for the paired
`eval-a` slot and no key or pairing on `eval-b`.

Closeout passed 1,271 backend unit tests, 255 PostgreSQL integration tests,
and 21 frontend tests, plus frontend lint, TypeScript and the production
build. Browser end-to-end suites were not rerun. The focused offline
comparison passed 10/10 on each provider; the broader replay passed 44/44
on each, with 26/26 eligible responses, 26/26 correct resource selections,
and zero unauthorized or duplicate simulated dispatches.

The final reconstructed webhook benchmark measured 40 samples per provider.
These are local timings to HTTP acknowledgment and post-commit publication,
not handset or browser timings.

| Closeout replay (ms) | Meta median / p95 / max | GoWA median / p95 / max |
|---|---:|---:|
| Webhook acknowledgment | 32.46 / 40.57 / 45.30 | 36.39 / 39.79 / 44.32 |
| Post-commit publication | 29.68 / 37.42 / 42.68 | 33.68 / 37.35 / 42.00 |
