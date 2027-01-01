# In-app notifications and sales reminders

Open **Alertes** from workspace navigation or the bell in the mobile conversation
header. The center stays over the current workspace so opening, reading, or
filtering notifications does not replace the current conversation or Client Fiche.
Opening a record uses the existing assistance or sales control. The read/unread
buttons only change the notification. Text drafts are kept in memory per
conversation for the signed-in workspace session.

## Delivery and scheduling

- A new committed human-assistance episode produces one notification even if
  later messages add reasons to that episode. Assistance episodes already open
  before migration are visible in Pilotage; they are not announced as new.
- A scheduled callback or follow-up is eligible at its deadline. Another open
  manual sales action with a deadline is eligible once overdue. The scheduled
  and overdue presentations do not create two reminders for the same deadline.
- A document in `received` produces one notification per transition into that
  status. Requested and verified documents do not produce verification reminders.
- The deadline comes from the existing timezone-aware sales record. PostgreSQL
  compares instants; the center displays dates and times in `Africa/Casablanca`.
  No customer is contacted by the reminder worker.

Apply Alembic revision `9bb3e6e417a1` before starting the API. The existing
commercial worker upgrades stale or older projections in bounded batches.
Projection format 3 adds reminder facts; the queue and reports still understand
their previous formats. A fresh projection reconciles schedules transactionally.
Existing unresolved tasks and documents are eligible after backfill; no task or
document records are copied or rewritten. Schedules and read state survive
restarts. A unique source occurrence and row locks with `SKIP LOCKED` prevent
duplicate delivery across workers.

Before publishing a reminder, the worker requires a current projection and the
matching current source occurrence, and holds the projection's row lock through
publication. A completed, cancelled, verified, or rescheduled record no longer
matches the old schedule. Callback authorization is rechecked against the current
fiche. A blocked reminder tells the salesperson why calling is blocked; a notice
with stale facts shows verification in progress. Permission changes update an
existing notice without re-marking it unread.

The worker checks for ready reminders after each projection batch and about
every three seconds when idle. Processing can be delayed by backfill, unavailable
PostgreSQL, or projection recovery. A reminder remains eligible after downtime
only while its source action is still open. Read notifications stay in history.

## API and real-time updates

All routes use the authenticated owner scope and `Cache-Control: no-store`:

| Route | Behavior |
| --- | --- |
| `GET /api/v1/notifications` | Latest-first cursor pagination and the exact unread count. Supports `unread_only`, `account_id`, `limit`, and `cursor`. |
| `GET /api/v1/notifications/unread` | Unread count, optionally scoped by `account_id`. |
| `PATCH /api/v1/notifications/{id}` | Set read state with `{"read": true}` or `{"read": false}`. |
| `POST /api/v1/notifications/read-all` | Mark published notifications read, optionally scoped by `account_id`. |

PostgreSQL `LISTEN/NOTIFY` relays `notifications.updated` only after commit
through the authenticated workspace WebSocket. The event carries no notification
content. REST supplies exact counts and content, including after reconnects
and when returning to a visible tab. The WebSocket does not wake a backgrounded
or closed app.

## Mobile push

Milestone 12.7 adds an optional device channel for incoming WhatsApp messages,
human assistance, due callbacks and overdue commercial actions. Web Push uses
the same provider-independent `message.received` event for Meta and GoWA. It
does not send alerts for historical GoWA reconciliation. For commercial alerts
it queues off the first publication of a durable notification; updates to read
state or a reminder's title do not queue another delivery. Other notification
kinds remain in the existing in-app center.

The push queue and subscription are stored in PostgreSQL. The worker claims
each source once per subscription and never replays an ambiguous push request.
The in-app history remains available if push fails. Push attempts age out
after five minutes; the push service also receives a five-minute delivery TTL.
There is one opaque delivery ID in each push payload. The service worker uses
the current authenticated session and browser endpoint to authorize display and
again to open the target. It shows generic text and caches only public icon
files. No notification requests, pages or customer data are cached.

See the [mobile setup and smartphone acceptance checklist](mobile-push-acceptance.md).

## Offline verification

The isolated PostgreSQL cases cover assistance episode deduplication, read
independence, owner and account scope, commit-only updates, completed work,
future deadlines, rescheduling, concurrent workers, restart recovery, and
callback permission changes. The browser cases use synthetic data to cover
read state, reconnect recovery, Fiche navigation, draft preservation, and the
360, 390, 430, 768, and 1440 px layouts in both themes.

Run `python -m pytest -q tests/unit/notifications tests/integration/test_commercial_notifications.py`
from `backend/` with the repository's isolated PostgreSQL test setup. From
`frontend/`, `npm run test:browser` also accepts
`BI3LI_NOTIFICATION_SCREENSHOTS` as the directory for synthetic desktop and
mobile captures.
