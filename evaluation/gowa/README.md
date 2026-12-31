# Milestone 12.6.1 — GoWA standalone evaluation

For the paired-account run and operator instructions, see
[Milestone 12.6.2 — Single-account live evaluation](live-evaluation.md).

**Status, 2026-12-31:** Standalone installation verified locally against Bi3Li
baseline `12b647d`. Both lab containers were left running. There are two
disconnected slots and zero paired WhatsApp accounts. No real message was sent.
The existing Bi3Li application, Meta integration, database and deployment were
outside this lab. No AI reliability or live delivery status is claimed.

## Installation and access

- Dashboard and API: **http://127.0.0.1:30126/**. API user: `gowa-admin`.
  The password is in the owner-readable `evaluation/gowa/.env` under
  `GOWA_ADMIN_PASSWORD`. Enter it in the browser authentication prompt; avoid
  embedding it in URLs or posting it in logs.
- GoWA [`v10.11.1`](https://github.com/aldinokemal/go-whatsapp-web-multidevice/releases/tag/v10.11.1)
  was the upstream latest stable release (published December 29). The running
  binary and `/app/info` both reported that version. The official image is
  `ghcr.io/aldinokemal/go-whatsapp-web-multidevice:v10.11.1@sha256:e2e179b4b61dc039a395a72b415173db6dc5e5f6492ebf47c26b2162542718d5`.
  Its OpenAPI schema is still version 10.11.0, as noted in the release.
- `bi3li-gowa-eval-gowa-1` publishes only `127.0.0.1:30126`.
  `bi3li-gowa-eval-postgres-1` runs pinned PostgreSQL 17.12 Alpine with no host
  port and a dedicated `gowa_eval` database and credential. The project has its
  own Docker bridge with no Bi3Li service attached. Database traffic stays on
  that bridge; PostgreSQL TLS is disabled for this local transport.
- Named volumes `bi3li-gowa-eval_postgres`, `bi3li-gowa-eval_storages` and
  `bi3li-gowa-eval_statics` persist PostgreSQL (registry, WhatsApp sessions/keys,
  chat history), auxiliary storage, and media. The separate dashboard asset is
  read-only; the server does not auto-update it. REST, dashboard and stored
  files require authentication. `/health` is a loopback-only unauthenticated
  probe on the host. MCP, Chatwoot, direct calls and auto-mark-read are disabled;
  there is no webhook destination or automatic reply configured.

For a fresh local lab, run from the repository root:

```sh
cd evaluation/gowa
mkdir -p .dashboard
curl -fLsS https://github.com/aldinokemal/gowa-ui/releases/download/v1.23.0/gowa-ui.html \
  -o .dashboard/index.html
printf '%s  %s\n' 94d529372a7984ceb40c3e56ad9a416eef4767bf56bff18409112921c7e0c3e6 \
  .dashboard/index.html | sha256sum -c
test -f .env || (
  umask 077
  set -C
  printf 'GOWA_ADMIN_PASSWORD=%s\nGOWA_DB_PASSWORD=%s\nGOWA_WEBHOOK_SECRET=%s\n' \
    "$(openssl rand -hex 32)" "$(openssl rand -hex 32)" "$(openssl rand -hex 32)" > .env
)
docker compose up -d --wait
docker compose ps
curl -fsS --user gowa-admin http://127.0.0.1:30126/app/info
```

Proceed only if the asset checksum passes. Keep the existing `.env` when
recreating containers: the PostgreSQL bootstrap password is only set on first
initialization. `docker compose stop` preserves the volumes.

## Infrastructure measurements

Local Linux Docker amd64, Intel i7-8550U (4 physical cores / 8 threads).
No paired accounts, WhatsApp traffic or receiver workload. Startup is a
single observation per scenario, with images already pulled. Ready means the
final database process could accept connections or GoWA logged its listening
socket, measured from Docker `StartedAt`. Initial `compose up --wait` took
**20.61 s** including creation, ordering and health-check intervals.

| Metric | GoWA | PostgreSQL |
|---|---:|---:|
| Compressed registry layer bytes, amd64 manifest | 96.56 MiB | 114.57 MiB |
| Local Docker per-image disk usage, including content and snapshots | 350.81 MiB | 418.73 MiB |
| Cold start, new PostgreSQL volume | 0.78 s | 11.45 s |
| Warm start, both containers recreated with the same volumes | 0.45 s | 0.37 s |
| Idle working-set RAM, median (min–max) | 12.47 MiB (12.00–16.24) | 30.62 MiB (29.23–34.82) |
| Idle CPU, average share of one logical core | 1.76% | 9.33% |
| Persistent disk after recreation, allocated KiB (`du -ks`) | 1,368 KiB auxiliary storage including pinned dashboard bind; 0 KiB media | 48,636 KiB data directory, including WAL |

Idle figures are one 60-second cgroup v2 window with two disconnected slots:
61 one-second RAM readings (`memory.current` less `inactive_file`) and CPU
usage deltas of 1.0583 and 5.5982 CPU-seconds, respectively. They include
the configured health checks (HTTP every 5 s; authenticated SQL every 1 s).
Image disk usage is per image, before shared-layer savings. PostgreSQL's
logical `gowa_eval` database size after the probes was 9,393,843 bytes; the
data-directory total already includes it. Writable container layers were
0 bytes for GoWA and 4,096 bytes for PostgreSQL, separate from the volumes and
container logs. After recreation the database had two slots, zero paired
sessions and zero messages.

**VPS assessment:** The lab's idle footprint is small enough to justify a
pilot on the planned 4 vCPU / 8 GiB size. Production co-location is unproven.
The existing [Bi3Li capacity run](../../docs/capacity-verification.md) measured
2.63 GiB in summed per-service memory peaks and 3.26 CPU cores on average in
its largest four-CPU ASR burst (voice end-to-end p95: 146.33 s), before GoWA.
CPU contention during ASR and media processing is the immediate sizing concern.
On the proposed profile, measure the full combined load for the intended
number of connected accounts, including initial sync and replay bursts. Check
host/cgroup memory, CPU throttling, swap/OOM, disk and retention growth, I/O
wait, transcription backlog and inbox p95. Idle usage does not predict resource
consumption per connected account.

## Multiple accounts and permissions

**Verified on the running binary:** Two independent unpaired registry slots,
`eval-a` and `eval-b`, were created with `POST /devices`. Both returned
`is_connected=false` and `is_logged_in=false`. An unselected admin `/chats`
call returned `400 DEVICE_ID_REQUIRED` with two slots. An `eval-a` read-only
key could read its own status and received `403 ACCESS_DENIED` for `eval-b`
status, cross-device chat selection, global inventory and both QR and code
pairing routes. Unauthenticated dashboard, API and a media path returned
`401`; a bare media path was denied even with Basic Auth while a key was
active. A device-key WebSocket returned only `eval-a` in `LIST_DEVICES` and
rejected cross-device, anonymous and untrusted-origin requests. Both slots
and the key survived recreation of GoWA and PostgreSQL. The temporary key
was revoked and subsequently returned `401`. These checks establish control
and routing behavior with empty slots; paired sessions, media and real message
isolation remain live-test requirements.

**Published contract and release source:** One instance supports multiple
slots, normally one slot per number. GoWA has no salesperson concept: several
numbers per salesperson would require explicit Bi3Li ownership/membership and
routing rules. Always select an explicit slot for admin sends. A Device API
Bearer key selects its registered slot, is stored hashed, and has one active
key per slot. Scopes include read, send, manage, privacy, delete, delete-chat
and session; quoting stored messages requires read plus send. Basic Auth is
instance-wide admin authority, subject to key-protected route rules. Do not
share it with salespeople. Independent QR/code login, status, logout and
reconnect are under `/devices/{device_id}/...`. PostgreSQL restores registered
companion sessions on startup; ordinary connection loss can auto-reconnect.
Remote logout, stream replacement, outdated client and some connect failures
need operator action. Same-number companions can refer to the same account
history partition. Separate the actual accounts; duplicate slots for one number
are not separate tenant boundaries.

No documented numeric GoWA account cap per instance was found.
[Upstream](https://docs.gowaoss.dev/concepts/multidevice.md) documents up to four
linked companions **per WhatsApp account** and possible unlinking after about
14 days with the primary phone offline. Capacity and reconnect reliability are
unmeasured with paired accounts.

## Messaging capability matrix

These are **contract/source findings**, with zero live WhatsApp verification.

| Capability | v10.11.1 evidence and limitations |
|---|---|
| Text | `POST /send/message`; `message` event carries text in `payload.body`. A successful send response contains a provider message ID; it does not prove delivery. |
| Voice and audio | `POST /send/audio` supports a file or URL and `ptt=true` for OGG/Opus voice notes via FFmpeg. Incoming audio has media metadata including `ptt` when available. This is separate from voice calling. |
| Images, videos, PDFs | `POST /send/image`, `/send/video`, `/send/file` (PDF as a document); incoming media is downloadable. Advertised input limits: image 20 MB, audio/document 50 MB, video 100 MB. Verify codecs, MIME, filenames, size and the protected download flow. |
| Several vehicle photos | `/send/image` takes one image; no general outbound album endpoint found in the installed contract. Send photos individually with one idempotency key per photo and track partial outcomes. Incoming albums have a header with expected counts, followed by individual media messages with `album_id`; do not assume item order. |
| Delivery and read | `message.ack` carries `payload.ids` and `receipt_type`. Primary contact-device receipts are the default; receiving them from all linked devices can increase duplicates. Own-account read events and privacy settings affect observations. |
| Phone/manual sends | Phone or linked-device sends can arrive as `message` with `is_from_me=true`. GoWA API-send echoes require `WHATSAPP_WEBHOOK_INCLUDE_OUTGOING=true` and use `source: "api"`. Treat both as outbound conversation activity, never customer triggers. |
| Replies and quotes | `reply_message_id` on supported sends; `replied_to_id` and `quoted_body` on inbound. Correlate within the selected account and chat. |
| Phone/LID identity | `from`, `from_lid`, chat JID aliases and `/user/lid`. Mapping is best-effort; a bare `@lid` cannot be reverse-looked up upstream unless already known to the session store. Do not merge identities using display names or matching digits alone. |
| Facebook and Instagram Click-to-WhatsApp | The release extracts `contextInfo.externalAdReply` into optional `payload.referral`, including `ctwa_clid` and source/ad fields when WhatsApp supplies them. This supports CTWA extraction in principle. Facebook/Instagram placement attribution, parity with Meta and field completeness are unverified; check actual samples for each placement. |
| History | `/chats` and `/chat/{chat_jid}/messages` provide paginated stored history with time filters on messages. `POST /chat/{chat_jid}/history` requests older data asynchronously and requires an existing stored anchor. Pairing sync is upstream-controlled and partial. Full sync is opt-in before pairing; it is not a completeness or webhook-replay guarantee. |

## Real-time contract and reliability

- **Webhook:** `POST` JSON `{event, device_id, device_jid, timestamp, payload}`;
  routing may be global or per slot. Non-device events can lack slot metadata;
  quarantine ambiguous or unknown bindings. `X-Hub-Signature-256` signs the
  raw body. `X-Webhook-Signature-256` signs `<timestamp>.<raw body>`; validate
  freshness and use constant-time comparison with a stable signing key.
  `X-Webhook-Request-Id` is stable across retries for one target; attempt and
  signing timestamp can change. **Verified locally:** one `gowa.test` diagnostic
  POST to a temporary isolated receiver returned 204 after validating both
  signatures, body, timestamp, attempt number and request UUID. This CLI probe
  does not exercise the live event pipeline or retries.
- **Retries:** Per URL, five total attempts by default, 10 s timeout each,
  exponential jitter (default sleeps 0.5–1, 1–2, 2–4 and 4–8 s; up to 65 s
  overall). Any non-2xx/network failure can retry; `2xx` stops delivery.
  The retry loop is in memory, drops work after exhaustion, and does not survive
  process restart. No durable webhook queue, exactly-once, order or complete
  replay guarantee. Lost response after durable commit can duplicate an event.
- **WebSocket:** `/ws?device_id=…&events=message,message.ack` wraps selected
  webhook bodies in `{code:"WEBHOOK_EVENT", message:<event>, result:<body>}`.
  Basic Auth header or a selected Device API key (`whatsapp:read`); browser
  Device API authentication uses the `gowa.device` subprotocol. Legacy Basic
  Auth query credentials must never appear in access logs. QR and passkey
  events require session scope for a device key. Webhook allowlists do not
  filter WS subscriptions. No replay; a client with more than 256 queued
  frames is disconnected. The slot/auth handshake was verified; live event
  frames were not. Use signed webhooks as the primary ingest.
- **Durable processing:** In a future adapter, acknowledge after a durable
  inbox write. Deduplicate both by delivery request ID and by logical provider
  identity (provider, bound account, chat, message ID; event-specific keys for
  receipts/mutations). Store GoWA's WhatsApp IDs as opaque, alongside existing
  Meta `wamid` values with separate namespaces. Process receipts idempotently
  and monotonically; retain early receipts until their message exists. After
  an outage or reconnect, perform bounded overlap reconciliation of GoWA
  history once per incident, compare expected IDs and surface unrecoverable
  gaps; do not trigger AI actions for imported messages. No normal polling.
- **Outbound ambiguity:** On supported sends, `Idempotency-Key` yields an
  account-scoped deterministic message ID; completed sends are remembered for
  24 hours in memory and can also be found in retained history. A timeout
  between WhatsApp acceptance and persistence may still be ambiguous. Persist
  the application intent, key, payload and returned ID; never turn an unknown
  outcome into a new send with a fresh key. Test the same-key semantics across
  restart and reconcile from receipts/history before any operator retry.
- **Private data:** With device keys active, use the device/chat-scoped
  `/message/{message_id}/download?phone=…` and its full signed `file_url` with
  the same credentials. Reissue links after restart or credential rotation.
  Keep raw webhooks disabled: they may contain media keys or message secrets.
  Keep the Docker socket, `.env`, volumes and any future backups private;
  treat session material as account access. Never share QR codes, phone codes,
  authorization headers or signed media URLs. A single GoWA process and its
  datastore are shared trust boundaries; require negative paired-account tests
  before considering shared-instance tenancy.
- **Unofficial client:** GoWA is not supported by Meta. Protocol changes may
  regress features or stop service; use may trigger restrictions, unlinking or
  account suspension. Stop tests on any enforcement signal. Keep the official
  Meta path available and use nonessential, consented test accounts only.

## Manual pairing — after separate live-test authorization

1. Open **http://127.0.0.1:30126/** on this machine. Sign in as `gowa-admin`
   with the password from `.env`. Select slot `eval-a`; the second slot is
   reserved for a different test number. If starting from a fresh install, use
   **Add device** to create those IDs.
2. Select **Scan QR code**. On the nonessential phone, open WhatsApp
   **Linked devices → Link a device** (Android: three-dot menu; iOS: Settings)
   and scan the private dashboard QR before it expires. Alternatively, select
   **Login with pairing code**, enter the test number with country code and
   select **Get pairing code**. On the phone select **Linked devices → Link a
   device → Link with phone number instead** and enter the shown code.
3. Confirm dashboard status or run
   `curl -fsS --user gowa-admin http://127.0.0.1:30126/devices/eval-a/status`
   and look for `is_connected` and `is_logged_in` both `true`. Do not use
   the account's production chats, QR screenshots or real customer media.

## Proposed authorized live procedure and benchmark

Use pre-approved test numbers and contacts, controlled test media, and a
private receiver on the lab network. Approve the Meta test sender/receiver
and any costs separately. Use authorized existing test assets for CTWA;
otherwise record CTWA as untested. Freeze fixtures, expected results and
thresholds before the run.

1. **One account:** Pair `eval-a` with QR. Capture inbound/outbound text,
   quoted replies, manual phone sends, delivery/read and own-account read
   events, contact/LID resolution, and history snapshots. Validate actual
   phone delivery independently of API responses. Use a second test contact
   with read receipts enabled; report suppressed/missing receipts separately.
2. **Media:** Send and receive a PTT voice note, normal audio, image, video and
   PDF; send several individual vehicle photos and receive a phone album.
   Verify sender, caption, quote, ordering/grouping, recipient media usability,
   download auth and no cross-slot access to signed file URLs.
3. **Two accounts:** Pair `eval-b` by code. Compare separate status and
   webhooks; send overlapping conversations with the same contact and verify
   account-level separation for sends, reads, history, WebSockets, receipts
   and media. Try key A with B's explicit ID, JID and signed media link through
   ordinary APIs and vice versa. Log out or temporarily disconnect B and
   confirm A is unaffected. Fail on any cross-account result.
4. **Resource profile:** Sample each service at zero, one and two paired
   accounts, then at the planned pilot count. Separate first-pair sync,
   connected idle and matched loads (text, media, restart/replay). Record
   elapsed time, cgroup CPU/working set/peak, disk and WAL deltas, I/O,
   throttling and backlog. Repeat with Bi3Li and fihrIA-ASR on the four-CPU
   sizing profile before approving co-location.
5. **Recovery:** With paired sessions, recreate both lab containers without
   removing volumes; check reconnection without QR and account/history/session
   continuity. Interrupt webhook reception and then GoWA separately. Return 503
   and also simulate an ACK lost after commit; test restart during pending
   retries, out-of-order and duplicate receipts, and a lost outbound HTTP
   response with the same idempotency key. Reconcile via history after each
   outage and compare with the phones' expected ID ledger. Record missing
   events, recovery time and any gaps; require zero duplicate logical messages
   or outbound deliveries, unauthorized actions and cross-account reads.

For latency, alternate GoWA and the existing Meta Cloud API path using
equivalent consented test accounts, geography, egress, phone networks and
message mix. Use fixed pacing and comparable test windows instead of bulk
traffic. Aim for at least 100 matched text trials per provider across
authorized runs, then report p50/p95/p99, denominators, missed/late events,
attempt numbers and whether failures or retries affected the percentiles.
Analyze text and media separately, with and without concurrent ASR load.

| Timestamp | Instrumentation and comparison |
|---|---|
| `T0` customer send; `T1` GoWA reception | Correlate a unique token with handset send time (synchronized clock and screen recording or agreed capture method) and first local whatsmeow handler entry. Use evaluation-only instrumentation for `T1` if needed. Provider timestamps are not high-resolution ingress timings; if internal Meta or GoWA ingress is unavailable, omit that segment and report `T2−T0`. |
| `T2` webhook arrival; `T3` durable processing; `T4` inbox receipt | Capture receiver arrival before verification, then durable commit, and separately observe the corresponding authenticated Bi3Li `/api/v1/ws` update in adapter staging. Report `T2−T1`, `T3−T2`, `T4−T3` and `T4−T0` where measured. In standalone GoWA, stop at the isolated receiver's durable commit and report it as such. |
| Outgoing and receipts | Capture request start, HTTP/provider acceptance, actual handset delivery/open, then delivery/read webhook receipt, durable status update and Bi3Li WebSocket notification when applicable. Report acceptance, observed delivery and receipt propagation separately; human delay before opening is not read propagation latency. |

Measure same-host spans with monotonic clocks and cross-host spans with
synchronized UTC clocks; record uncertainty with the results. Proposed
receive target: **p95 under 1 s from customer send to inbox update**, subject
to measured Meta baseline and network conditions. The historical local Meta
fixture measured **217–341 ms webhook** and **243–363 ms webhook-to-WebSocket**
p95 on the four-CPU profile; it used synthetic providers and excluded the
customer/network hop. No GoWA live percentile or like-for-like Meta result
exists yet.

## Integration roadmap, contingent on live evidence

1. Run the isolated authorized evaluation and compare risk, live latency,
   account isolation, recovery coverage and combined-host headroom. Keep Meta
   as the supported fallback; do not advance if cross-account access,
   unrecoverable message loss or duplicates fail the agreed gates.
2. With separate approval, add a staged GoWA provider adapter with signed
   durable intake, explicit provider/account binding, normalized IDs and
   events, authenticated media fetch, send idempotency and incident-driven
   reconciliation. Keep raw events and credentials out of browser and logs.
3. Reuse Bi3Li's authenticated `/api/v1/ws` and existing post-persistence inbox
   updates, conversation history, unread counters and message status handling.
   Run replay and outage tests before enabling any GoWA sends. Preserve existing
   DeepSeek, automatic replies, Client Fiche, resources, admin and budget
   policies; any later AI-controlled dispatch needs its own validation and
   authorization. Pilot behind explicit account opt-in with a rollback switch.

References: [release OpenAPI](https://github.com/aldinokemal/go-whatsapp-web-multidevice/blob/v10.11.1/docs/openapi.yaml),
[release webhook payloads](https://github.com/aldinokemal/go-whatsapp-web-multidevice/blob/v10.11.1/docs/webhook-payload.md),
[configuration](https://docs.gowaoss.dev/configuration.md),
[device API authentication](https://docs.gowaoss.dev/api-reference/authentication.md),
[webhooks](https://docs.gowaoss.dev/concepts/webhooks.md),
[WebSocket](https://docs.gowaoss.dev/api-reference/websocket.md).
