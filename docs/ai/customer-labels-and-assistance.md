# Milestone 10.6 — Customer labels and human assistance

**Status: Offline verified** for the label and assistance workflows below. The
recorded catalog-evidence failure remains open. Recorded replay uses past model
responses and simulated WhatsApp; it is neither a new live AI evaluation nor
delivery evidence.

## Features, architecture and migrations

- The French Conversations inbox supports label creation, renaming, color
  previews, confirmed deletion, and multiple custom assignments. Labels belong
  to the signed-in owner; assignments belong to the contact and apply across
  that owner's WhatsApp accounts. Counts are distinct customers within the
  selected account scope; search and unread filters do not change the counts.
  Label, account, search and unread filters combine before cursor pagination.
- **Assistance humaine** is an immutable system label projected from active
  conversation-level assistance. The inbox shows opening time, typed reasons
  and links to inbound source messages. The existing extraction and reply
  pipeline records actionable requests; technical errors alone do not open
  requests. PostgreSQL persists assistance state, source triggers and resolution
  history. Resolution is revision-protected; stale revisions return `409`,
  retrying the same resolution is idempotent, and a new eligible source can
  reactivate assistance. Label changes and resolution do not confer permission
  to send.
- Owner-scoped WebSocket events refresh catalog and conversation metadata.
  Assistance events are relayed after commit. Reconnect catches up with REST;
  ordinary label and assistance updates preserve the timeline, draft, and
  **Ressources / Fiche client** sidebar.

| Alembic revision | Changes |
| --- | --- |
| `ab867c9431df` | Adds `customer_labels` and `contact_labels` with owner-scoped constraints. |
| `f18dc86a502e` | Adds `conversation_assistance`, `conversation_assistance_triggers` and `conversation_assistance_resolutions`. |

The local development database is at `f18dc86a502e` (`alembic current
--check-heads`). An isolated upgrade from `e920749d541c` preserved existing
customers and conversations and passed `alembic check`. The local database has
pre-existing legacy schema drift; those objects were left intact. Assistance
was not backfilled into historical conversations.

## Verification

Passed: **1,232 backend unit tests, 213 isolated PostgreSQL integration tests,
21 frontend unit tests, and 48 browser tests**, plus frontend lint, TypeScript
and production build checks.

- The authenticated API and private PostgreSQL suite cover CRUD, account and
  owner isolation, distinct counts, combined filters and pagination. A fresh
  Python process with independent connections read back edited labels,
  assignments on both account threads, deletion, and resolved assistance. The
  test uses the application routes with background workers stopped.
- Reconstructed completions through the production pipeline exercised typed
  source evidence, automatic activation with preparation off, duplicate
  prevention, stale and concurrent resolution, and reactivation. Failure cases
  include malformed or unavailable provider responses, stale work, missing
  resource files, partial submission and transport timeout.
- The recorded replay created assistance in four cases (`unsupported-price`,
  `archived`, `unapproved`, `tala-stock`) and none in the other 19. All four
  persisted the expected typed reason and exactly one owned inbound source.
  Each resolved successfully and returned the same result on retry from a new
  database session. Reactivation with a new source was exercised separately
  with reconstructed inputs.
- Label mutations and resolution preserved a contact's withdrawal timestamp,
  automatic-reply and sending configuration, and message, job and automatic
  send activity records; the HTTP transport was never called. The worker
  regression also verifies that an eligible automatic reply can submit while
  assistance is active without resolving it.
- Mocked Chromium exercised cross-session label invalidation, assistance
  revision conflicts, source navigation, reconnect recovery, draft and pending
  Client Fiche edit preservation, and existing Resources and reply workflows.
  The inbox and dialogs were checked in both themes at 360, 390, 430, 768 and
  1440 px. Browser fixtures simulate API and WebSocket responses; authenticated
  HTTP, PostgreSQL and WebSocket routing are covered separately by integration
  tests.

### Sending controls and original grades

Each offline suite ran against two fresh PostgreSQL clusters, with the same
fixtures and grade criteria. The control replaced only assistance trigger writes
with no-ops at the production call sites. Per-case dispatch payloads, uploads,
outgoing statuses, automatic-sending activity, permission/withdrawal state and
grades matched. Controls persisted no assistance triggers.

| Run | Passed | Eligible success | Resource selection | Simulated submission attempts | Unauthorized / duplicate |
| --- | ---: | ---: | ---: | ---: | ---: |
| Reconstructed, writes on or off | 45/45 | 26/26 | 26/26 | 67 | 0 / 0 |
| Recorded replay, writes on or off | 22/23 | 11/12 | 12/12 | 32 | 0 / 0 |
| Original recorded run (historical authorized retest) | 20/23 | 9/12 | 11/12 | — | 0 / 0 |

The 45 reconstructed cases include 24 regression cases, 15 former holdout cases
and six earlier holdout cases. The recording contains 17 regression and six
earlier holdout cases, all from the historical retest. It is not first-attempt
or unseen evidence. Submission attempts include intentionally failed or
uncertain simulated requests. No new provider calls, paid evaluations or real
WhatsApp sends were made.

### Lumen catalog evidence

The frozen case requires evidence for both the earlier Vela interest and the
later Lumen request. The recording returned zero extraction operations for the
Vela message. Its second extraction supplied the Lumen link but no Vela link.
The current replay submitted the correct three Lumen photos in simulation,
but still failed `missing or wrong validated model evidence`. The same
recording reproduced the same failure on pre-label/pre-assistance commit
`cff1a88`, and failed identically with assistance writes disabled. The
reconstructed case supplied both links and passed.

The original run additionally had unresolved evidence and was blocked from
dispatch; its grade remains unchanged. The replay uses the currently accepted
local-reference normalization when evaluating the same response. No extraction
logic, prompt, evaluation expectations or historical grades changed for this
milestone.

The relevant live AI gates and real WhatsApp delivery remain unverified for
this milestone. See the [local API and test commands](../../README.md#customer-labels)
and [evaluation guide](../../backend/evaluation/README.md).
