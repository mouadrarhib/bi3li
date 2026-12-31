# Milestone 12.6.3 — GoWA multi-account isolation and recovery

**Result:** The isolated GoWA `v10.11.1` stack recovered the existing `eval-a`
session and its captured history. `eval-b` is ready for a separately authorized
manual pairing but remains unpaired. No new WhatsApp messages or pairings
were initiated. Bi3Li remains at `12b647d`; its provider, data and runtime
configuration were untouched.

## Account boundary

Using a temporary read-only Device API key for `eval-b`, the running API
allowed B's own status and its own WebSocket inventory. It denied A's status,
global inventory, A-selected chat listing, A's actual chat history and
voice-note download, a WebSocket upgrade targeting A, and B's own QR route
without session permission. These all returned `403`. An actual signed A
voice-note URL returned `200` with the issuing administrator credentials,
`403` with B's key and `401` without authentication. The temporary B key
was revoked, leaving the slot available for dashboard pairing.

The dedicated PostgreSQL instance had one companion session and zero B
message rows. The schema keys the slot registry by `device_id`, the companion
store by JID, chats by `(jid, device_id)` and messages by `(id, chat_jid,
device_id)`. User-facing message reads are partitioned by the paired account
identity, which need not equal the display slot ID. The inspected tables have
no PostgreSQL row-level security: API-level separation is not a separate
tenant database or protection from a compromised GoWA instance or DB role.

**Pending with a second connected account:** B's real session persistence,
positive routing for both accounts, webhook attribution for both numbers,
two-way cross-account history/media checks, and concurrent CPU, RAM, disk,
network and latency. Do not use a second slot paired to the same number as an
isolation test. After explicit approval, manually pair a different dedicated
number to B, confirm A's session remains unchanged, and configure distinct
test contact allowlists and device-key access. With separate send approval,
alternate or overlap tagged messages from the two accounts and test both
directions of the negative access matrix. Repeat measurements with
zero/one/two accounts under matched idle, text and media phases.

## Recovery evidence

| Interruption | Observed result |
|---|---|
| GoWA container restart | The same `eval-a` session was logged in again in **4.17 s** without QR. The original authenticated receiver and WebSocket both saw `device.connected`. |
| Receiver unavailable | A temporary secondary receiver on the lab bridge returned `503` for a genuine `device.connected` webhook. It saw **5 signed attempts** with the same request ID and body over **9.48 s**. Once restored, it got **no replay in the next 17 s**. The primary receiver remained online as an independent observation point. |
| Receiver failure after simulated commit | A second legitimate reconnect generated a new event. One logical event was accepted into the test receiver's in-memory dedup set, then it deliberately answered `503`. The retry arrived **0.78 s** later with the same request ID and body, and got `204` without a second logical insert. This demonstrates transport redelivery and dedup behavior, not crash durability of that test receiver. |
| PostgreSQL stopped cleanly, then restarted | GoWA `/health` still returned **200** while authenticated history and device status returned **503**. After starting PostgreSQL, authenticated history returned in **4.23 s**, with the same logged-in session and companion row. No data volume was recreated. |
| History reconciliation | An overlapping authorized-chat history query before and after the DB outage returned **12/12 known IDs**, in identical API order and with no duplicate rows: two manual texts, four inbound media messages and six approved API sends from 12.6.2. Reading the two overlapping sets produced 24 observations and 12 logical IDs. This establishes repeatable ordering for the observed snapshot, not event order under simultaneous traffic. |

**What can be recovered:** From stored history we recovered message IDs,
direction, provider timestamps and media references for the known chat.
This also provides an incident-reconciliation input for missed webhook
notifications if GoWA persisted the corresponding messages. The earlier
live run separately verified actual media bytes; a retained reference does
not guarantee that media is still available.

**What cannot be recovered from that history:** The exhausted lifecycle
event did not replay to the failed target. The installed history response
does not expose delivery/read/played events or their original timestamps.
There is no receipt table in this lab, and the retained GoWA logs for the
earlier API batch showed acknowledgment forwarding records without the
message IDs needed to reconstruct receipts. We could recover those prior
receipts from the independent private webhook/WS trace only (six delivered,
six read, one played). Treat an uncaptured receipt, lifecycle event, or its
original ordering as unavailable once retries are exhausted unless a separate
consumer has its own evidence. Do not infer “unread” from an absent receipt.

**Coverage limit:** No message was generated during these outages. No
claim is made that WhatsApp will sync every message sent while GoWA is down,
or that GoWA persists incoming messages received while PostgreSQL is down.
The next authorized test should send uniquely tagged low-volume messages
while (a) the webhook target exceeds its retry budget but GoWA stays online,
(b) GoWA is stopped and (c) PostgreSQL is stopped. Compare the handset
ledger, first deliveries, duplicates, time/order and recovered history,
including media and receipts. Report unrecovered IDs per scenario.

## Outbound reliability

All six previously accepted API requests used distinct `Idempotency-Key`
values; the release's account-scoped ID calculation matched **6/6** returned
provider IDs without a new send. The OpenAPI and release source describe
in-process serialization/cache and a completed-message lookup in retained
history after restart. Do not assume that a response timeout means a send did
not occur, or that a key prevents every duplicate around a crash between
network acceptance and persistent storage.

In a read-only response-loss simulation, with the original API result
treated as unavailable, the unique outbound text was found by token,
direction and time in the authorized GoWA chat history. A real interrupted
send and same-key live replay were **not** performed. A future send ledger
must bind account, target, immutable payload and stable key before issuing the
request, retain `unknown` on an ambiguous outcome, and check matching history
and observed receipts. Never automatically resend an unknown outcome, with
the same key or a different one. Absence in a partial history is not proof
that no delivery occurred.

## Media retention and validation

Read-only inventory found **nine files with four distinct SHA-256 digests**
occupying **5,992 KiB** under GoWA's `statics/media`. Each observed media item
had one original auto-downloaded copy and one identical dated explicit-download
copy. The authenticated isolation check fetched the voice note once more and
created its third copy. The release's download path extracts to a dated
chat directory each time; don't call it as a status probe.

Use at most one authenticated fetch per account/chat/message attachment when
possible. Reuse a valid authenticated static link if it is available and
authorized; otherwise use the device-scoped download endpoint once and copy
validated bytes into private application storage. Consider disabling GoWA
auto-download in a future controlled pilot only after testing lazy download,
expiry/reupload behavior and latency. Start retention with a dry-run inventory
of generated incoming and explicit-download files, report counts and bytes by
age, and remove only eligible files after an approved retention window,
successful private copy and no active users, retries, holds or writers. Use
opaque path receipts or a reference manifest to avoid deleting the last
required copy; don't deduplicate across account boundaries by hash alone.
Exclude session/DB volumes, pending/scheduled send files, UI cache and
non-generated paths. Existing URLs break on removal, and later WhatsApp
re-download is not guaranteed. Nothing was removed in this milestone.

An `application/octet-stream` response must use the normalized type from
authenticated GoWA event/lookup metadata, bound to the known device, chat
and message ID. Require the expected bytes and available provider SHA-256,
use authenticated same-origin retrieval with no redirect or arbitrary URL
following, and validate format, codecs, size limits and PDF safety through
the existing Bi3Li media validator. Keep signed URLs and keys out of browser
and application logs. Preserve the verified `ptt` flag for voice transcription;
quarantine or reject mismatches instead of guessing the format from extension.

## Minimal integration proposal — not implemented

1. Add an explicit provider/account binding under the existing WhatsApp
   feature. Resolve GoWA `device_id` and paired identity to a Bi3Li account
   and owner from server-side state; reject unknown or changed mappings.
   Keep Meta's current receiver, account mapping and official send path.
2. Add a signed GoWA webhook ingress that durably accepts bounded raw
   events before acknowledging. Normalize into existing conversation ingest,
   using provider/account/chat/message identity plus event-specific keys;
   deduplicate delivery IDs and logical events. Stage early receipts and
   apply monotonic status updates. Mark manual phone sends, API echoes and
   reconciled history so they cannot trigger inbound customer automation.
3. Reuse post-commit conversation events and the authenticated Bi3Li
   `/api/v1/ws` for inbox updates, history, unread counters and statuses.
   Reconcile on an incident or reconnect with bounded overlapping reads and
   explicit uncertain states. Keep receipt evidence in the durable inbox;
   normal operation stays push-based. Monitor database-backed readiness
   separately from GoWA `/health`.
4. Add a GoWA send/media transport behind existing application policy and
   approval controls, with a persistent send-intent ledger. Route validated
   media through the current private storage and transcription pipeline.
   Preserve customer intelligence, Client Fiche, resources, automatic
   replies, DeepSeek budgeting and other sending safeguards. Enable only for
   explicitly opted-in accounts after dual-account and failure gates pass.
