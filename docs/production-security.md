# Milestone 12.3 — Production security and customer data

## Deployment boundary

Use the [deployment guide](deployment.md) and apply the one-off migration
before starting API and transcription. Revision `58ba5c41f92a` adds only the
erased-delivery replay table. Do not apply it to a laptop or legacy database
as part of staging verification.

- Caddy terminates TLS, adds HSTS and sends WebSocket upgrades over the same
  origin. Only the Caddy ports are published. PostgreSQL and ASR are on
  internal networks; ASR has its own network shared by the API and worker.
  Uvicorn trusts only Caddy's configured IP on the dedicated proxy network.
  Do not add another trusted proxy or put this behind a CDN without reviewing
  forwarding and client-IP extraction for that topology.
- Run Compose staging on loopback, even on a VPS. Production validates its
  exact HTTPS origin, Fernet key, DB runtime role, forwarding address and
  mandatory limits at startup. Cookie-authenticated writes and WebSockets
  require the configured browser origin; signed Meta webhook POSTs use their
  own authentication and are not tied to browser request limits.
- Public API documentation is disabled. Caddy and Uvicorn access logging is
  disabled; Caddy's runtime logger drops request and response headers/metadata.
  The HTTP redirect omits the entire query. App errors use generic validation
  and unexpected-error messages. Uvicorn runs at warning level, including
  WebSocket handshakes. Do not turn on upstream request logging,
  debug HTTP tracing, SQL statement/parameter logging, ASR logs or diagnostic
  body capture on a host handling customer data. Log rotation is configured
  in Compose and caps size; external log retention must be set separately.

## Limits and media

Compose settings are in [`deploy/.env.example`](../deploy/.env.example).
The defaults apply to the one-API-process deployment.

| Control | Default in Compose |
|---|---|
| Login and recovery | Separate PostgreSQL IP buckets, 5 each per 60 s; MFA setup/verify share a 15-per-60 s IP bucket in addition to the per-challenge verification limit. |
| Expensive API | 60 calls per owner per 60 s and 6 concurrent across the API. Covers Pilotage, fiche reads, on-demand analysis/recommendation/reply, transcription, uploads and thumbnails. Regular inbox reads and webhook POSTs are unaffected. |
| WebSocket | 6 per authenticated owner and 64 total. Existing sockets recheck revocation, and the browser reconnects to REST after a dropped stream. |
| Upload and private media | 16 MB maximum accepted uploaded file, further limited by format; 10 GB total media-root bytes, including partial files and quarantine. Media writes share a filesystem lock and count hard-linked content once. Configure a dedicated filesystem/volume limit and free-space alerts as a second layer; the app quota does not include multipart spools, filesystem overhead, the database or backup files. |
| Transcription | One active decode/inference across the API and worker; 120 seconds of decoded audio per request. Saturated manual requests return `429`; busy background jobs are deferred without spending a retry. Set ASR slots and clients together. |
| Webhook | Existing constant-time signature check, 3 MiB body limit, and message/status deduplication. No browser-origin or per-owner budget is applied. If the media quota is full, the download worker defers downloads; previously saved text and metadata remain available. |

Caddy also limits headers to 32 KB, ordinary API bodies to 128 KiB, and
request body reads to two minutes. Uploads and webhooks have distinct body caps.

Private media URLs require an authenticated owner and UUID-backed file names.
The application refuses symlinks for ordinary file access and validates media
with the existing format, dimension/container and codec checks. Download names
are sanitized, PDFs are never inline, and private responses use `no-store` and
`nosniff`. Customer document bytes are disabled in Compose: do not ask for,
process or upload identity, banking or financing documents in this pilot. The
code cannot classify sensitive text or identify every suspicious image.

Invalid supported payloads and inbound integrity failures can be moved to
`<media-root>/.quarantine` (`0700`, opaque names, `0600` files). No UI or HTTP
endpoint opens it. Only designated operators with host/volume access should
review it using an isolated tool and recorded approval. Keep it out of routine
public/customer exports. Quarantine is a containment mechanism, not an antivirus
scan; malicious-but-valid files require additional scanning and isolation before
document processing is considered.

## Secrets and rotation

Use the [secret file setup](deployment.md#1-prepare-the-host-and-configuration).
Run rotations in a maintenance window; take a recoverable encrypted backup,
and never put secrets into shell arguments, Caddy configuration or log output.

1. **Database**: Stop API and transcription, keep PostgreSQL private. As the DB
   administrator, use interactive `psql` `\password bi3li_app`,
   `\password bi3li_migrator` or `\password postgres` for the credential in scope.
   Update the matching protected file using a private editor and recreate
   affected containers so they mount the new inode. Reapply any required
   SELinux label to replacement secret files. Verify migration read access and
   DB readiness before reopening. A file write alone does not change an
   initialized role password.
2. **Meta**: Create scoped replacements through the provider, update token and
   webhook secret files, recreate API, verify the HTTPS handshake and signed
   webhook using an authorized configuration, then revoke old credentials.
   Coordinate app secret changes with Meta; there is one signing key at a
   time. Keep staging on synthetic keys. Do not test rotation by sending.
3. **MFA**: Replacing the Fernet key alone locks out enrolled users. Escrow the
   old key and keep auth closed while a separately approved migration
   re-encrypts factors and any pending recovery secrets (or expires the pending
   challenges). Revoke active sessions and verify login and recovery before
   retiring the old key. A live MFA re-key is not covered by this release.

## Retention and data requests

The CLI is intentionally host/operator-only. There is no scheduled eraser or
customer-facing download endpoint. Starting review thresholds are **180 days
for message history and inactive threads, 90 days for media, 7 days for
quarantine, 30 days for backups**. These are configurable operator targets,
not legal retention periods or automatic deletions. Confirm retention for
voice/transcripts and derived evidence together with source chat. Holds,
approved purpose and applicable legal requirements override these proposals.

Run the report with the normal Compose project, after the schema is current:

```sh
dc exec api bi3li-entrypoint python -m app.customer_data.cli preview-retention
```

For an approved request, identify the authorized owner and exact contact UUID;
verify subject identity outside the CLI. Create an encrypted, operator-only
work directory accessible to container UID `10001`. Mount it only into a
one-off container. Stop web, API and transcription first for a stable
DB/media snapshot, then use:

```sh
dc run --rm --no-deps -v "$PRIVATE_WORK:/work:rw,Z" api \
  python -m app.customer_data.cli export --owner "$OWNER" --contact "$CONTACT" \
  --output /work/customer.zip

dc run --rm --no-deps -v "$PRIVATE_WORK:/work:rw,Z" api \
  python -m app.customer_data.cli plan-erasure --owner "$OWNER" --contact "$CONTACT" \
  --output /work/approved-plan.json
```

The export includes scoped contact, conversations, messages, statuses, attachment
metadata and available private media, transcript records, derived intelligence,
assistance, labels assigned to the contact, projections and notifications.
Review before sending externally; it can include staff notes and provider
identifiers. The archive lists unavailable media. Account credentials, shared
resource originals, other contacts and quarantined bytes are excluded. Files
are created once with mode `0600`; do not use a shared support folder or upload
raw exports to an AI service. Unknown legacy tables block the scoped export and
erasure until there is a separate inventory and reconciliation plan.

**Apply only with explicit approval**, after reviewing the plan and any hold
with the data owner. Keep the plan in encrypted off-host storage independent
of application backups. Confirm you are targeting the intended Compose project.

```sh
dc run --rm --no-deps -e BI3LI_RETENTION_ALLOW_ERASURE=true \
  -v "$PRIVATE_WORK:/work:ro,Z" api python -m app.customer_data.cli \
  apply-erasure --plan /work/approved-plan.json --confirm
```

The database changes commit together. The command then unlinks approved
attachment and associated quarantine filenames; source library hard links
remain. If file cleanup is interrupted, reapply the same plan before restarting.
If the subject changed after planning, prepare a new plan for approval. Minimal
hashed inbound delivery IDs suppress Meta replays for eight days. The tool does
not block legitimate new messages from that sender. Expired suppression rows
and unassociated quarantine require operator review; there is no periodic purge.

Set and verify backup lifecycle rules at the storage provider; the preview
setting does not enforce them. Keep backups encrypted and access restricted.
After a restore, keep the webhook, API workers and outbound dispatch offline.
Bring the isolated database to the current schema, then reapply recorded erasures
before any restored data is accessible; use the
approved manifest with `--reconcile-restored` when the snapshot differs. If
the restored subject has additional attachment IDs, prepare a new approved
plan for those too. Verify no restored file/export remains reachable before
opening service. Out-of-band spreadsheets, external processors, Meta copies
and legacy stores require separate handling.

## Launch blockers

- Verify the intended Moroccan controller/processor responsibilities, basis
  and notice, retention periods, processor contracts and lawful transfer for
  hosting, backups and Meta. If external AI is later proposed, include its
  data location and terms in that review. Confirm whether the treatment
  requires CNDP declaration or prior authorization and whether a cross-border
  transfer filing such as F-118 is required under Law 09-08.
  See [CNDP treatment notification](https://www.cndp.ma/notifier-un-traitement)
  and [foreign transfer procedure](https://www.cndp.ma/notifier-une-demande-de-transfert-a-letranger).
- Verify public certificate issuance and the actual host firewall; only
  loopback TLS is exercised here. Complete a coordinated backup restore and
  reconciliation drill before admitting customer data.
- Finish a legacy data inventory before an existing database is imported.
  Pilot document processing stays out of scope. Media validation and
  quarantine do not certify files as malware-free.

## Verification

The backend unit suite passed **1,250 tests**. Scoped Ruff checks, both
Compose configurations, and Caddy's public TLS configuration passed local
validation. A negative startup check rejected malformed production settings
without printing the supplied values. The existing loopback database was
read-only and remained at `9bb3e6e417a1`; the staging schema migrated to
`58ba5c41f92a` with a clean `alembic check`.

The [isolated Docker smoke test](deployment.md#repeatable-synthetic-smoke-test)
uses two synthetic owners, the public fihrIA sample, and a private read-only
Meta simulator. Final run `bi3li-smoke-2f6cca70` passed on December 31, 2026.
It exercises the normal inbox and notification flows over
HTTPS as well as direct cross-owner record requests, session revocation,
forged forwarding headers, uploads, quarantine and configured admission limits.
It rotates the synthetic application DB credential and checks that the running
app, session, media and queued transcription recover after recreation. It also
runs an operator export and erases a fixture only after setting the one-off
approval switch, then replays the erased delivery.
Sampled logs before and after recreation contained none of the synthetic
database or Meta credentials, customer text, phone number, transcript,
malformed input marker, or WebSocket query marker.

No public deployment, live AI validation, customer data deletion, or real
WhatsApp delivery was part of this verification. Public ACME issuance, a
production firewall, encrypted backup restoration, Meta/MFA secret rotation
and legal clearance remain outside the verified staging scope.
