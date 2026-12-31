# Commercial reporting contract and incremental projection

## Identities and periods

- Customer: owner-scoped `contacts.id`. Conversation: `conversations.id` (one per
  WhatsApp account and contact). Opportunity: `(conversation_id, opportunity_id)`.
  Count vehicles by `(conversation_id, opportunity_id, catalog_model_id)` when
  reporting model interests. These units are not interchangeable or additive.
- Operational counts describe currently committed state at the read snapshot.
  Historical activity counts describe events in a selected period. `today`,
  `yesterday`, `last_7_days`, `last_30_days` and `custom` use local calendar days
  in `Africa/Casablanca`. The rolling presets include today. Convert local
  midnight boundaries to UTC as a half-open interval; a custom end date is
  inclusive in the UI. Cap ongoing activity periods at the reporting instant.
- The action queue always shows current unresolved work. A selected historical
  period does not restrict it or change its deadlines.

## Frozen metric definitions

| Metric | Unit and source |
| --- | --- |
| New customers (all accounts) | Distinct contacts by `contacts.created_at` in the period. |
| New on a selected account | Distinct contacts by first conversation creation on that account in the period. One person can be new on multiple accounts; do not sum accounts to obtain workspace acquisitions. |
| Active conversations | Distinct conversations with an inbound message or outbound `sent`/`delivered`/`read` message whose `message_timestamp` is in the period. Pending and failed outbound attempts do not count. |
| Unread | Current sum of conversation `unread_count`; separately count conversations with `unread_count > 0`. No historical unread snapshot is available. |
| Human assistance | Distinct contacts with active assistance, and separately distinct conversations with active assistance (`resolved_at IS NULL`). Queue identity includes `opened_revision`; multiple triggers share one episode. |
| Callbacks | Latest manual `callback` per conversation and record ID, where status is `pending` or `scheduled`. Overdue is the subset with a deadline before the read instant. An unset or refused call permission blocks the action; blocked rows and overdue rows can overlap. |
| Follow-ups | Latest manual `follow_up` with status `pending`/`scheduled`. Upcoming scheduled = `scheduled` with deadline at or after the read instant; overdue = open with deadline before it. Open `await_information` is its own action type. |
| Outstanding quotations | Current nonhistorical `open` fiche quote IDs in actionable scope. Open preparation tasks are separate manual records; completing one does not mark a quote fulfilled. |
| Documents | Latest manual `document` record: `requested` = awaiting receipt, `received` = awaiting verification, `verified` = excluded. Attachments and extracted mentions do not change checklist state. |
| Payment preferences | One bucket per active nonterminal opportunity, using current explicit/manual `payment_method`, vehicle overrides and the fiche's plan fallback. An explicit conflict or locked clear blocks fallback in that vehicle scope. Buckets: cash, financing, leasing, other, mixed (different known methods), unspecified (no established method). Manual customer labels are independent. |
| Vehicle interests | One active nonterminal opportunity per current model. Use the accepted owner catalog ID or a unique deterministic catalog match; keep unresolved models separate. A comparison can appear under several models. Do not multiply by quantity. |
| Pipeline | Active nonterminal opportunities grouped by the effective manual `sales_stage`: `new`, `qualified`, `test_drive`, `proposal`, `negotiation`, or unset. Respect manual clears and unlocks; an unset stage is not `new`. |
| Confirmed and lost sales | One opportunity whose effective manual stage at period cutoff is `won` or `lost` and whose transition into that stage falls in the period. Repeated same-stage edits do not count again; a reopen/clear before cutoff removes the outcome. No extracted intention, reported stage, or financing outcome is a sale. Manual `won` attests to staff recording, not an independently verified order. |

The action queue and reporting summary use these definitions. Action counts
are not customer, conversation, or project counts.

## Filters and action ordering

- Account and manual label filters are owner-scoped. Labels use current contact
  membership. The system assistance indicator is not a manual label.
- Model and effective manual stage filters must match the **same** project, in
  the same conversation. A vehicle-scoped quote must match its own vehicle. A
  conversation-level action qualifies if a project in that conversation matches,
  but the action remains conversation-level. `unassigned` matches an existing
  project with no authoritative stage; no-project conversations do not match it.
- Model filters use current vehicle evidence and an owner-scoped catalog ID.
  Keep an existing accepted ID for an archived model; when resolving text, only
  a unique exact model or make-and-model match in the active catalog qualifies,
  ignoring case and whitespace. A manual model override supersedes the extracted ID.
- Manual tasks and documents on closed or inactive projects remain in the
  unfiltered queue until staff resolve them. A `won`/`lost` filter can find work
  linked to a manually closed project. Historical vehicle alternatives never
  satisfy a model filter.
- Priorities, in queue order: `overdue` (**En retard**) if deadline is before
  the read instant; `today` (**Aujourd’hui**) if still due on the current
  Casablanca date; `undated` (**Sans échéance**) if no recorded deadline; then
  `upcoming` (**À venir**). Sort within each by due date, or original creation
  time for undated records, then stable action ID. Callback permission is an
  independent block, not a priority.

## `GET /api/v1/commercial/actions`

Requires the existing authenticated session. The response uses
`Cache-Control: no-store`.

| Query parameter | Behavior |
| --- | --- |
| `account_id`, `label_id`, `model_id` | Optional UUIDs; omit for all accessible values. A non-owned or unknown ID matches no actions. |
| `sales_stage` | Optional authoritative stage from the pipeline above, `won`, `lost`, or `unassigned`. |
| `action_type` | Optional single action type: `assistance`, `callback`, `follow_up`, `await_information`, `quotation`, `quotation_request`, `document_receipt`, or `document_verification`. Counts use the same type filter as the queue. |
| `period`, `start_date`, `end_date` | Optional reporting context. Supply both ISO dates with `period=custom`. The context never filters actions or counts. |
| `limit`, `cursor` | `limit` defaults to 25 (1–100). Use the returned `next_cursor` with the same account, label, model, stage, and action type filters. Invalid or mismatched cursors return `422`. |

The response contains `timezone`, `as_of`, `items`, `counts`, and
`next_cursor` (`null` on the last page). `counts` contains the full filtered
queue's `total`, distinct `customers` and `conversations`, `blocked_callbacks`,
`by_priority` (including zeros), and `by_type` (omitted types have zero).
Every item includes a stable `id`, customer and account identity,
`conversation_id`, `action_type`, source `status`, `priority`, `created_at`,
optional `due_at`, project and vehicle context, and a `navigation` object.
Document `requested` and `received` are distinct action types
(`document_receipt`, `document_verification`). Titles are returned for manual
records; `assistance_reasons` reports distinct reasons on assistance rows.
Only callback rows have `callback_permission`: `status` is `allowed`,
`refused`, or `unknown`, alongside `blocked` and a machine-readable reason.
An `allowed` value reflects the latest committed evidence at read time. The
queue does not place calls or authorize dispatch.

`navigation.path` is the existing `/conversations/{id}` route. Its structured
`control`, `record_id`, `revision`, and optional `message_id` identify the
destination used by Pilotage:

| Control | Target |
| --- | --- |
| `assistance` | Assistance episode (`record_id` is its opening revision). The current revision is used by `POST /api/v1/conversations/{id}/assistance/resolve`. |
| `fiche_sales_record` | Existing task or document UUID in **Actions et relances**. The fiche revision is used as `expected_revision` by `POST /api/v1/conversations/{id}/fiche/sales`. |
| `fiche_quotation` | Existing quotation ID in the fiche, with its source message ID. Read/review the request in the existing conversation; there is no quote status write endpoint. |

Each request reads one repeatable-read PostgreSQL snapshot. Cursor requests
open fresh snapshots; a commit or a deadline passing can move rows between
pages. Pilotage refreshes from the first page on relevant WebSocket changes
and reconnect, and restores the filter URL and scroll position on return
from a conversation. Resolution stays in the existing assistance and fiche
controls.

The browser suite checks Pilotage at 360, 390, 430, 768 and 1440 px in both
themes. From `frontend/`, set `BI3LI_COMMERCIAL_SCREENSHOTS` to an output
directory when running `npm run test:browser` to capture the 390 px and
1440 px queue and activity views with synthetic data.

## Milestone 11.4 — Commercial activity and pipeline

`GET /api/v1/commercial/summary` returns two blocks:

- `activity`: new customers, active conversations, and won/lost outcomes at
  the selected cutoff. The default period is `last_7_days`. The `window`
  includes both local dates and the inclusive-start/exclusive-end instants,
  with the latter capped at `as_of`.
- `current`: unread messages and threads, assistance customers and threads,
  outstanding quotes, document, callback, and follow-up counts, and
  distributions over payment methods, vehicle interests, and the current
  open pipeline. All current metrics use the read snapshot, even for a
  historical or future-only date selection.

Both blocks use the same owner, account, label, and model constraints as the
queue. Stage filtering uses the current manual stage except for won/lost
outcomes, where it uses the effective stage at the selected cutoff. A reporting
period does not reconstruct historical labels or catalog information. Matching
a model filters the projects counted in the pipeline and payment breakdown;
payment classification still considers all current vehicles in each selected
project. The vehicle breakdown only shows the selected model when a model
filter is applied.

`GET /api/v1/commercial/summary/{metric}` returns matching source records and
exact `total`, with `limit` (1–100, default 25) and an opaque `next_cursor`
bound to the owner, metric, bucket, scope, and date range. A customer appears
once in customer-level drilldowns; the displayed thread is a representative
conversation in scope, when available. The unread messages drilldown lists
one row per thread with its unread weight, so sum row counts rather than
counting rows. Project and action rows link to the existing Client Fiche or
assistance controls. Drilldown reads have their own snapshots; reopening a
drilldown reflects committed updates.

| Metric | `bucket` parameter |
| --- | --- |
| `new_customers`, `active_conversations`, `unread_messages`, `unread_conversations`, `assistance_customers`, `assistance_conversations`, `pending_quotations`, `callbacks`, `overdue_callbacks`, `blocked_callbacks`, `follow_ups`, `upcoming_follow_ups`, `await_information` | Omit |
| `outcomes` | `won`, `lost` |
| `documents` | `requested`, `received` |
| `payment_methods` | `cash`, `financing`, `leasing`, `other`, `mixed`, `unspecified` |
| `sales_stages` | `new`, `qualified`, `test_drive`, `proposal`, `negotiation`, `unassigned` |
| `vehicle_interests` | Use the value from the summary: `model:<id>`, `unresolved:<normalized name>`, or `unknown`. |

The summary and drilldowns use the same SQL record definitions in
repeatable-read snapshots. Projection format 2 adds each project's effective
payment bucket and effective manual stage transitions. No schema migration
or business record duplication is needed. The worker rebuilds version 1
rows in bounded batches automatically; the action queue can keep serving
valid version 1 rows during the upgrade. Reporting replays stale or missing
version 2 facts and reads activity, unread, assistance, labels and catalog
data directly from their authoritative tables.

### Summary and drilldown benchmark

Isolated local PostgreSQL 18.6 with four WhatsApp accounts, twelve messages
and six evidence receipts per conversation, manual stage transitions, and
20% additional conversations under a separate owner. Measurements used the
FastAPI routes through the in-process test client, with auth injected and no
network transport. Each warm case ran ten times after a warm-up, with a
25-record first page for drilldowns. Timings include validation, PostgreSQL
queries and JSON serialization. This is a synthetic workload, not a production
load test. Every measured warm request used five SQL statements. Latencies
are median / p95.

| Conversations | Summary | Summary with model | Pipeline drilldown | Active conversation drilldown |
| ---: | ---: | ---: | ---: | ---: |
| 500 | 45 / 71 ms | 46 / 54 ms | 44 / 48 ms | 49 / 58 ms |
| 2,500 | 139 / 189 ms | 153 / 232 ms | 113 / 177 ms | 90 / 102 ms |
| 10,000 | 290 / 293 ms | 272 / 289 ms | 186 / 189 ms | 234 / 244 ms |

The full activity and current-state aggregates matched forced ledger replay
at all three sizes. One forced-replay summary per size took 1.52 s, 5.07 s,
and 15.91 s, respectively; those samples were measured directly at the
service layer. A cold workspace remains slower until backfill completes.

## PostgreSQL benchmark

Local PostgreSQL 18.6, migrated in a private cluster, with 2,500 conversations
across four accounts for the measured owner and 500 conversations for another
owner. The synthetic data contained 36,000 messages, 20,100 ledger entries
and 10,200 operations, including resolved tasks and fulfilled quotations.
Timings cover the queue service, database access and serialization of one
25-row page. Each row below is five warm runs after one warm-up; HTTP and
authentication overhead are excluded.

| Filters | Matching actions | SQL statements per read | Median | Slowest |
| --- | ---: | ---: | ---: | ---: |
| All accounts | 1,500 | 11 | 4.27 s | 5.16 s |
| One account | 378 | 6 | 1.22 s | 1.32 s |
| Model + unassigned stage | 750 | 11 | 4.45 s | 4.99 s |

Batch-loading receipts and selecting only the latest manual record as a
candidate reduced the all-account median from 6.76 s and 35 statements.
`EXPLAIN (ANALYZE, BUFFERS)` put the final candidate query at approximately
17.5 ms for all accounts; profiling identified durable ledger replay as the
main cost. No index or migration is proposed from this sample. Exact counts
still require projecting every candidate, even for a short or later page.
Large, old ledgers or concurrent dashboard refreshes were not load-tested.

## Milestone 11.2.1 — Read-path optimization

The owner-scoped SQL prefilter selects active assistance, latest open manual
records and possible quote requests. A model or stage filter also requires
purchase-project evidence. Unfiltered assistance-only conversations need no
fiche read. For remaining candidates, compact ledger input is loaded in bulk
within the same repeatable-read transaction. Historical quote evidence remains
only a candidate hint because a failed delivery, a withdrawal, or a retraction
can change the effective quote state.

Empty receipts retain their source parts and revisions without replaying
nonexistent transitions. The queue can reuse an already verified binding for
self-contained receipts; cited context, cross-receipt links, and edits still
take the reference replay path. Sales preconditions are applied in both
paths. The queue projects effective stage and model fields without building
the rest of the fiche, calculates matching project/vehicle scopes once per
conversation, and counts every matching action while retaining only one page
plus its look-ahead row. There is no cross-request cache.

### Benchmark method and profile

Compared Milestone 11.2 and 11.2.1 on PostgreSQL 18.6 with deterministic
synthetic data: 500, 2,500, and 10,000 conversations for the measured owner,
four WhatsApp accounts, and a second owner with another 20% as many
conversations. Each conversation has 12 messages and six intelligence
receipts, with a mix of manual actions, active assistance, open quotes, and
completed work. Each timed run reads the first 25 actions and serializes the
response, including exact counts. One warm-up was followed by eight timed runs
per size and version; p95 is an interpolated estimate from those samples.
The measurement excludes HTTP authentication and transport. Peak RSS is for
the Python runner during the timed reads, including its setup high-water mark,
and excludes the PostgreSQL server. These are local wall-clock runs, not
production load or a CPU-isolated latency test.

All-account results, before → after:

| Conversations | Matching actions | Median (s) | p95 (s) | SQL statements | Peak RSS (MiB) |
| ---: | ---: | ---: | ---: | ---: | ---: |
| 500 | 300 | 1.05 → 0.41 | 1.13 → 0.49 | 6 → 6 | 127.3 → 120.2 |
| 2,500 | 1,500 | 4.09 → 2.19 | 4.11 → 2.61 | 11 → 11 | 141.0 → 126.2 |
| 10,000 | 6,000 | 17.35 → 11.97 | 18.01 → 13.70 | 29 → 29 | 175.2 → 144.3 |

All nine before/after comparisons matched across the three dataset sizes and
three scopes: all accounts, one account, and a model with an unassigned
stage. They compared full action payloads, ordering, and exact counts,
excluding only the snapshot timestamp and JSON object key ordering.

Separate median phases at 2,500 conversations (milliseconds):

| Phase | 11.2 | 11.2.1 |
| --- | ---: | ---: |
| SQL execution across all statements | 161.75 | 155.27 |
| Candidate query and row loading | 55.18 | 58.95 |
| Batched ledger load, including database access | 745.60 | 545.81 |
| Receipt verification and deterministic replay | 2,693.81 | 1,273.75 |
| Fiche projection and project context | 419.80 | 194.86 |
| Project/model/stage filtering in Python | 2.11 | 1.73 |
| Exact counting | 4.96 | 5.52 |
| Response serialization | 0.28 | 0.31 |

SQL execution overlaps the two load phases; phase medians are not additive.
Baseline counting was instrumented separately in a three-run spot check.
Ledger replay is still the largest cost. The benchmark's active assistance
episodes already had fiche work, so its query counts do not show the savings
for assistance-only threads. A PostgreSQL regression verifies that those
threads skip ledger and catalog loading when no project filter applies.

## Incremental PostgreSQL projection

`commercial_projections` stores the existing deterministic fiche's commercial
facts by `(user_id, conversation_id)`: the fiche revision, relevant projects
and vehicle facts, effective manual stage, callback permission, and open
task/document/quotation records with stable source IDs. Reporting also uses
effective payment and manual stage history stored independently of the action
list. The table has no conversation excerpts or
customer identity copies. Existing workflow and ledger tables remain authoritative.

- PostgreSQL statement triggers stamp a new source generation for changed
  intelligence entries or operations, including manual writes, new transcript
  receipts, and deletions. A message trigger also stamps a generation when
  evidence time, speaker direction, or outgoing delivery eligibility changes.
  A failed delivery can reopen a quote without appending a fiche revision.
- Assistance, contact/account identity, labels, and catalog matching are read
  live in the same database snapshot. These changes take effect on the next
  read without rebuilding unchanged fiche facts. Model filter resolution uses
  current catalog membership and the same normalized name lookup as the
  response, including archived accepted IDs and ambiguous names.
- A bounded worker rebuilds dirty or missing conversations. It reads the
  ledger in a repeatable-read snapshot, then publishes only if the row still
  has the observed generation. Publication skips rows locked by concurrent
  writers. Failed replays leave the generation dirty and retry after a minute;
  restart recovery uses the durable pending rows. A failed publication rolls
  back only its derived-data transaction. There is no source write during replay.
- The API merges valid projections with authoritative replay for stale or
  missing candidates, inside one repeatable-read snapshot. One SQL query ranks
  and filters actions, computes exact distinct counts, and applies the cursor.
  Casablanca date buckets and overdue status are computed at read time.
  If authoritative replay itself fails, the queue returns an error rather
  than an incomplete success.

### Migration and recovery

Apply Alembic revision `fee31d92c6a4` before starting the updated API. The
migration creates the table, triggers, and pending-work index without replaying
existing conversations. The API's local projection worker starts bounded
backfill automatically. The following commands, run from `backend/`, also
support controlled operation without starting the API:

```bash
python -m alembic upgrade head
python -m app.commercial.refresh --batch-size 50 --max-batches 20
python -m app.commercial.refresh --owner OWNER_UUID --rebuild-conversation CONVERSATION_UUID
```

The last command invalidates and processes just the specified owned
conversation; existing source records are untouched. Re-run bounded backfill
after interruption. If another worker holds the replay lock, a CLI run can
report zero attempts even if work remains. The queue continues to replay
stale conversations during backfill and restarts. To roll back the schema,
stop the updated API first; the downgrade removes only the derived table and
its triggers. Do not disable the invalidation triggers while serving projected
reads.

### Incremental benchmark

Measured on isolated PostgreSQL 18.6 using the synthetic workload above. Each
sample includes database work and serialization of the first 25 actions with
exact counts, and excludes HTTP/authentication overhead. Cold means **no valid
projection**, not cold disk caches; warm means the owner's backfill completed.
Each case used one warm-up and five cold or ten warm samples. p95 is
interpolated. RSS is peak Python-process memory during the read samples;
PostgreSQL server memory is excluded.

| Conversations | Queue actions | Cold median / p95 | Warm median / p95 | Cold / warm SQL statements | Cold / warm RSS |
| ---: | ---: | ---: | ---: | ---: | ---: |
| 500 | 300 | 463 / 477 ms | 24 / 25 ms | 8 / 5 | 107.5 / 105.5 MiB |
| 2,500 | 1,500 | 2,102 / 2,137 ms | 42 / 43 ms | 13 / 5 | 114.1 / 105.0 MiB |
| 10,000 | 6,000 | 10,979 / 11,882 ms | 126 / 135 ms | 31 / 5 | 132.7 / 105.3 MiB |

The warm model-plus-stage filter took 27 / 31 ms at 500 conversations,
50 / 51 ms at 2,500, and 155 / 177 ms at 10,000. Statement counts include
transaction setup and snapshot clock queries, and exclude implicit driver
transaction commands.
Warm reads met the sub-second target at all measured sizes. A fully cold
workspace still pays for authoritative replay; correctness does not depend
on backfill having finished.

| Conversations | Backfill (200 per batch) | Source write median / p95 without trigger | With invalidation trigger | One-conversation refresh median / p95 |
| ---: | ---: | ---: | ---: | ---: |
| 500 | 0.91 s | 5.80 / 5.95 ms | 7.75 / 8.43 ms | 29.04 / 31.52 ms |
| 2,500 | 4.28 s | 5.79 / 5.87 ms | 8.55 / 8.75 ms | 39.88 / 40.44 ms |
| 10,000 | 21.19 s | 5.88 / 6.33 ms | 8.83 / 9.93 ms | 52.69 / 54.99 ms |

The write timing used the same single receipt update in the disposable
benchmark cluster with and without its invalidation trigger. Rebuilds used
six SQL statements per measured one-conversation refresh; refresh timings
exclude the worker's wait between polls. Invalidation commits with the source,
so an intervening read reflects the change even before refresh completes.

Full ranked action payloads and exact counts matched authoritative replay at
all three sizes for all accounts, one account, and a combined model/stage
filter. At 2,500 and 10,000 they also matched the prior milestone's independent
response captures after normalizing equivalent timestamp offsets. Integration
tests cover mixed warm/stale reads, mid-refresh commits, failed publication,
delivery reversal, archive/delete, Casablanca midnight, and startup recovery
from the previous database revision.

## Limits

The ledger is not a complete backfill of older inbox activity. Extraction may
lag or miss a customer request, and purchase projects can repeat across threads.
Current labels and models may change historical report membership. A quotation
does not have a separate manual resolution control or a durable link to a quote
preparation task. Use the fiche quotation/evidence and normal conversation tools;
do not infer that a task status or a sent draft fulfilled the quote.
