# Milestone 11.6 — Commercial verification

## Architecture and scope

Pilotage uses the owner-scoped commercial actions, summary and metric drilldown
routes. **À traiter** reflects current unresolved work. **Activité commerciale**
separates current counts and pipeline from historical activity and manually
recorded outcomes. Account, label, model and stage filters apply to the matching
records; the reporting period does not hide current actions. Deadlines and
calendar windows use `Africa/Casablanca`.

The Client Fiche ledger, assistance episodes, message delivery state and
salesperson edits are authoritative. PostgreSQL projections store rebuildable
per-conversation facts. Source writes invalidate a generation transactionally,
the worker publishes only the generation it read, and queue and reporting reads
replay missing or stale facts in a consistent snapshot. The version 3
projection also supplies reminder schedules.

**Alertes** stores durable occurrences and independent read state. New
assistance episodes are scheduled by their committed source change. Task and
document reminders are synchronized by projection publication. The worker
locks and checks the current source occurrence and callback permission before
publishing. PostgreSQL relays an owner-scoped invalidation on the authenticated
WebSocket after commit. Links reuse the existing Inbox, assistance and Client
Fiche controls.

See the [reporting contract](commercial-operational-queue.md) and
[notification rules and push audit](commercial-notifications.md).

## Verification results

**Offline verified** against isolated PostgreSQL and synthetic inputs. No
live AI or WhatsApp delivery is implied.

- Backend unit and PostgreSQL integration regression: 1,486 passed. The
  opt-in browser case was run separately and passed.
- Frontend lint, type check, and production build passed. The frontend
  unit suite passed 21 tests and the mocked browser suite passed 71 tests.
  That suite exercised Inbox, Resources, Client Fiche, labels, automatic
  sending safeguards, and mobile and desktop layouts.
- The opt-in Chromium case used a real session cookie and authenticated
  WebSocket against FastAPI, with SQLAlchemy and PostgreSQL on an isolated
  database. It compared totals with the underlying Client Fiche workflow
  records and assistance state before and after mutations. It checked queue
  filters, a pipeline drilldown into the exact project, assistance
  resolution, marking an alert without closing the callback, completing
  the callback from Alertes, verifying a document, and live pipeline and
  outcome changes after a manual stage edit. A custom historical period
  left current assistance and quotation work visible.
- The first backend regression run exposed a test that re-queried an
  unordered account list after changing a row. The test now retains the
  original account; the clean rerun passed. The integrated browser harness
  also waits for a dialog to close and the replacement report to render
  before asserting reset filter state. These are test changes only.

To reproduce the opt-in run, build the frontend with `npm run build` from
`frontend/` (install Playwright Chromium as for `npm run test:browser`).
From `backend/`, with the virtual environment and isolated PostgreSQL tools
available, run:

```bash
BI3LI_COMMERCIAL_BROWSER=1 python -m pytest -q tests/integration/test_commercial_browser_workflow.py
```

Only the commercial worker and database notification relay run in the
browser harness. Network requests outside its loopback origin are blocked,
and only the test's expected write routes are allowed.

## Benchmarks

Isolated PostgreSQL 18.6. Each dataset included 500, 2,500 or 10,000
conversations for the measured owner across four accounts, plus another
owner with 20% as many conversations. The fixture used 12 messages and six
intelligence receipts per conversation, projects, manual stage changes, open
and settled actions, and due reminders. It was seeded before the notification
migration to exercise an existing installation.

Times are local wall-clock measurements, not production service-level
guarantees. Read timings include in-process FastAPI transport, query/response
validation, PostgreSQL work and serialization, with the authenticated
principal injected. They exclude network and browser rendering. Ten warm
samples followed one warm-up per case, with a 25-record page. Dashboard views
are shown as separate endpoint reads. Projection updates use ten real
`/fiche/sales` title edits, each followed by a scoped refresh. Cold reads
are one observation per case, before backfill, not cold disk caches.

| Conversations | Queue | Model + stage queue | Summary | Pipeline drilldown | Alertes |
| ---: | ---: | ---: | ---: | ---: | ---: |
| 500 | 33 / 43 ms | 31 / 34 ms | 43 / 56 ms | 34 / 36 ms | 20 / 32 ms |
| 2,500 | 50 / 50 ms | 54 / 54 ms | 89 / 92 ms | 63 / 65 ms | 20 / 21 ms |
| 10,000 | 137 / 142 ms | 149 / 150 ms | 294 / 316 ms | 190 / 197 ms | 21 / 22 ms |

Read pairs are median / p95. The commercial endpoints issued five SQL
statements per warm read and Alertes issued three. Full queue items, ordering,
counts and cursors and the full summary matched their unprojected results at
all three sizes; the benchmark also compared a stale queue read immediately
after a source write against forced replay and checked the pipeline drilldown
total. The title edits did not create additional reminders.

| Conversations | Cold queue / summary | Whole fixture backfill | Source edit median / p95 | Scoped projection median / p95 |
| ---: | ---: | ---: | ---: | ---: |
| 500 | 0.53 / 0.82 s | 600 rows in 1.22 s | 31 / 36 ms | 28 / 29 ms |
| 2,500 | 2.36 / 3.81 s | 3,000 rows in 5.24 s | 27 / 30 ms | 27 / 28 ms |
| 10,000 | 16.36 / 21.10 s | 12,000 rows in 30.07 s | 26 / 28 ms | 24 / 24 ms |

Projection refresh used five SQL statements for one conversation. Whole
fixture backfill used batches of 200, including the second owner. A fully
cold workspace is correct but remains slower until projections are built.

### Restart and notification recovery

The fixture left due work unpublished with the worker stopped, then started
the real commercial worker in a fresh application process using the same
database. The second start used another fresh process. Only the commercial
worker ran. Startup timings include Python imports and local app startup,
not production orchestration or PostgreSQL startup. The drain checkpoint was
the first REST observation of the expected affected-owner unread count.

| Conversations | First unread response | Affected owner drained | Reminders published for both owners | Positive batch median / p95 | Next restart / new reminders |
| ---: | ---: | ---: | ---: | ---: | ---: |
| 500 | 1.95 s | 2.01 s | 170 in 4 batches | 5.52 / 6.84 ms | 1.96 s / 0 |
| 2,500 | 1.71 s | 2.02 s | 850 in 17 batches | 6.64 / 11.26 ms | 1.72 s / 0 |
| 10,000 | 3.32 s | 7.85 s | 3,400 in 68 batches | 39.01 / 57.40 ms | 2.18 s / 0 |

The measured owner received exactly 150, 750 and 3,000 current occurrences,
respectively: one each per eligible callback, follow-up or verification
record. Completed actions and pre-migration assistance episodes did not
produce new alerts. Concurrent worker tests verified deduplication; the
integrated browser fixture also completed an already-scheduled overdue
action while the worker was offline and verified it produced no alert after
startup. There is no age limit or global rate cap for **still-open** overdue
records: a large valid backlog can surface once, in batches of at most 50.

## Local deployment check

The configured local `bi3li_db` was verified as loopback PostgreSQL 18.6.
Revision `9bb3e6e417a1` was applied and is current. The commercial tables
matched model metadata, and all three notification triggers were present.
The one existing conversation backfilled to format 3. A scoped invalidation
and rebuild updated that projection; the stale queue and rebuilt summary
matched forced replay. A repeat refresh found no remaining work.
The local database had no eligible unpublished reminders. Two standalone
worker invocations safely published zero; positive restart recovery was
verified on isolated datasets instead.

The unscoped `alembic check` on the existing local database still reports 12
legacy-only CRM/analysis tables, their indexes, and an old conversation
constraint. This is outside the two commercial tables checked above. These
objects were left in place. A newly migrated isolated database passed the
unscoped metadata check.

Background mobile push remains pending production infrastructure: HTTPS/PWA
setup, an installed service worker, opt-in subscriptions, VAPID key management,
retrying delivery to browser endpoints, and supported-device testing. On iOS,
users would need to install the app on their Home Screen. Current notifications
are delivered in-app, not when the app is closed.
