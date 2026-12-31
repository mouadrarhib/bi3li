# Milestone 12.6.5 — Live GoWA verification in Bi3Li

**Staging UI:** [http://127.0.0.1:5178/conversations](http://127.0.0.1:5178/conversations).
The source is Bi3Li `12b647d` plus the uncommitted GoWA provider implementation
and this evaluation. Staging's private PostgreSQL cluster is socket-only;
the API and local fihrIA-ASR bind to loopback on ports `8018` and `18090`.
Staging source, database, media, credentials and captures are under the
ignored `evaluation/gowa/.live/staging/` directory. Only that cluster was
migrated to `f2c3647a821e`; `alembic check` found no schema drift. No production
or development account/database was used.

The existing `eval-a` WhatsApp session was bound without pairing. It uses a
read-only GoWA device key. The existing webhook receiver is still configured;
its second target is a bridge reachable only on the local GoWA Docker network.
The bridge verifies signed attempts, matches `eval-a` and the existing
authorized contact, and forwards the untouched body to Bi3Li. The GoWA
administrative dashboard's account routes may be limited by GoWA's
device-key policy while the key is active. `eval-b` is unpaired.

DeepSeek, automatic replies, automatic transcription, Meta outbound and GoWA
outbound are disabled. A manual transcription, after a real test voice note
arrives, can use the isolated local fihrIA-ASR without enabling AI sending.

## Operator steps

1. From the previously authorized personal number, send `m1265-in-01`,
   `m1265-in-02` and `m1265-in-03` to `eval-a`, a few seconds apart.
2. Send a WhatsApp push-to-talk voice note and the existing `test-image.jpg`
   and `test-document.pdf` from `evaluation/gowa/.live/fixtures/`. Send the
   JPEG as a photo and the PDF as a document. If asked for a caption, use
   `m1265-image` and `m1265-pdf`.
3. From the phone linked to `eval-a`, manually send `m1265-phone-01` to the
   same authorized personal number. Tell the evaluator when done.

You do not need to log into staging to send these phone messages. Use a
private browser window to inspect staging so its session cookie does not
replace a different Bi3Li session on the same hostname. The generated
operator email and password are stored as
`STAGING_EMAIL` and `STAGING_PASSWORD` in `.live/staging/backend/.env`. The
operator is a synthetic sales user with normal MFA. The existing staging TOTP
seed is the private `STAGING_TOTP_SEED` in that file; add it to an authenticator
only if using your own browser session. Never share or reuse staging
credentials. The observer already has a separate authenticated session.

**Approved outbound test:** The operator authorized one manual text
`m1265-ui-send-01` and the three individual approved synthetic vehicle photos
from **Staging vehicle photo set**, all from Bi3Li to the existing authorized
recipient. The key temporarily had `whatsapp:send` and a local gate accepted
only that text and those three fixture hashes, each once. Both the gate and
GoWA outbound are now off, and the key is read-only again.

## Observed so far

- Staging authenticated against its own database and GoWA status endpoint.
  During a controlled GoWA restart, Bi3Li readiness reported `false` by
  **0.32 s** and returned `true` after **3.90 s**, with no QR scan. No
  outage-time test message was sent.
- Read-only reconciliation against the **live** GoWA history brought **6/6**
  previously authorized outbound test messages into an isolated Bi3Li
  conversation. Repeating the same window examined six and inserted zero.
  The recovered outbound history did not increment unread counts or
  fabricate delivery/read statuses. The Chromium test opened the recovered
  GoWA text in the existing message history and confirmed it remained after
  refreshing the page. It also opened the Meta control in the same UI.
- The real Bi3Li frontend received `message.received` over its authenticated
  WebSocket for a signed **synthetic** Meta control and rendered its unread
  inbox row. An anonymous WebSocket handshake was denied with HTTP 403.
  This verifies the existing Meta webhook/inbox path in staging only; no
  real Meta credentials or traffic were used.
- Three previously approved synthetic vehicle photos were staged in the
  resource library. The Chromium test confirmed the resource was visible.
- The two offline provider checks for conflicting webhook replays and
  ambiguous send recovery passed on a separate disposable PostgreSQL
  cluster. The ambiguity test uses a simulated timeout and verifies a repeat
  with the same key returns the existing reservation after one provider
  request. It was not a live lost HTTP response after a send.

## Timing and remaining live checks

The bridge timestamps original signed webhook arrival and the forward to
Bi3Li. A separate actual Chromium inbox session timestamps WebSocket frames
and the first rendered conversation preview carrying each `m1265-` probe
token. The DOM timestamp includes up to two animation frames for rendering.
Compare timestamps on the same host, only for matching tokens/IDs. Report
accepted sample counts, median, nearest-rank p95 and maximum; separately count
duplicates, retries and missed samples. Do not use the synthetic Meta control
or history imports as new live GoWA latency measurements.

### Live results

- All three new incoming texts appeared in order in the authenticated inbox
  and moved the GoWA conversation to the top. The unread badge rose
  **1 → 2 → 3**. The linked-phone reply appeared as outgoing and left the
  badge at **3**. Browser history retained that order after refresh.
- Webhook arrival at the staging bridge to the visible inbox preview, **n=3
  inbound texts**: **261.6 ms median, 267.6 ms p95 and max**. The linked-phone
  reply took **509.6 ms** (one sample). DOM measurement includes up to two
  animation frames. WebSocket frame to inbox preview was **202.8 ms median**
  for the three GoWA texts versus **188.9 ms** for one synthetic Meta
  control; this does not establish a live provider latency difference.
- Exactly one text and three approved JPEGs were sent through Bi3Li.
  **4/4** requests were accepted and **4/4** delivery receipts reached the
  Bi3Li WebSocket and database. **0/4** read receipts were captured by report
  time. GoWA API acceptance took **743.4 ms median** (p95/max **902.5 ms**);
  request start to delivery webhook was **1.58 s median** (p95/max **1.70 s**).
  All four had distinct provider IDs. No request was retried.
- Replaying the four observed message IDs under fresh webhook delivery IDs
  produced zero additional messages and left the unread version unchanged.
  The offline timeout regression remains separate from that live dedup check.
- No new media upload arrived in either collector during the manual run.
  A replay of three previously captured test media notifications triggered
  real authenticated GoWA downloads into Bi3Li. The OGG, JPEG and PDF all
  matched the recorded byte lengths and SHA-256. Chromium played the
  **8.87-second** voice note, decoded the JPEG and offered the PDF for
  download. Local fihrIA-ASR processed the note in **0.95 s**, and the
  transcript appeared in Bi3Li after refresh. This verifies the media path
  with recorded notifications, not fresh handset-to-inbox media latency or
  transcription accuracy.

For the outage-time live test after initial messages, the evaluator can make
only the staging bridge return `503` (`.live/staging/pause-webhook`), leaving
the existing lab receiver and session online. Once the user sends a separately
tagged `m1265-recover-01`, observe retry exhaustion, restore the bridge,
reconcile just the authorized chat from before that timestamp, then repeat
the reconciliation and check the inbox after refresh. Recovery from real
outage-time messages is distinct from recovery of the six earlier stored
messages. A missed receipt must remain unknown unless independently observed.
