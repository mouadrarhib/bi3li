# Milestone 12.4 — Backup, monitoring and recovery

## Backup policy

Use PostgreSQL 18 physical base backups and PostgreSQL WAL archiving for PITR.
Each completed backup set also contains a versioned private media tar and a
configuration tar, encrypted with GnuPG AES-256. PostgreSQL ships completed
WAL segments to the encrypted archive from its own `archive_command`. The
backup holds web/API/transcription briefly for the media capture and a matching
named PostgreSQL restore point. Tar preserves numeric ownership, modes and hard
links. Temporary upload/lock files are omitted; quarantine remains private in
the encrypted archive.

The database archive preserves database roles, inbox and workflow history,
idempotency keys, transcriptions, projections, notification state and MFA
ciphertext. The separate config archive contains the selected Compose env file,
DB role passwords, MFA key, Meta credentials and the DeepSeek key file when present.
Preserve the release source
and image tags independently. ASR weights can be recreated from the pinned
revision; node/build caches, the local Caddy CA and operational heartbeat files
are not backed up. A recovery project gets a new Caddy CA. Public certificates
must be provisioned separately after approval.

### Set up and schedule

1. Follow [Deployment](deployment.md) using a private loopback project first.
   On the host install GnuPG, rsync, curl and GNU coreutils. Choose a private
   backup directory separate from live PGDATA and media. Keep the key outside
   the repository and any mirrored directory. Generate a strong random
   passphrase offline. Give the key file mode `0444` **inside a `0700` parent**
   so the non-root Postgres user can read the Compose secret bind mount. The
   parent and host/Docker access must remain restricted. Do not put the key in
   Compose environment variables or pass its value on a command line.
2. Copy [`deploy/recovery.env.example`](../deploy/recovery.env.example) to a
   private host file, set paths, and load it with `set -a; . /path/to/private-env; set +a`.
   The examples below assume you work from the Bi3Li checkout. The split
   configuration chooses the source project's existing Compose file set. The
   deployment env needs `BI3LI_POSTGRES_RELEASE=18.7-bi3li2` (or a later image
   containing `bi3li-wal`) and the current application tag. Do not enable the
   archive overlay with the 12.3 database image.

   ```sh
   docker compose --env-file "$BI3LI_CONFIG_ENV" build db api web asr
   bash scripts/bi3li-recovery.sh prepare
   docker compose --env-file "$BI3LI_CONFIG_ENV" up -d --wait db
   docker compose --env-file "$BI3LI_CONFIG_ENV" run --rm --no-deps migrate
   docker compose --env-file "$BI3LI_CONFIG_ENV" up -d --wait
   bash scripts/bi3li-recovery.sh backup
   ```

   `prepare` creates the mounted WAL directory with the Postgres owner; the
   repository parent is private. Record and securely retain the completed set
   ID printed by `backup`. A failed set remains hidden and cannot be restored
   or mirrored as a completed set. If the host or backup command is killed
   during the write pause, use `compose ps` and restart the intended stopped
   services once the state is understood.
3. Schedule the `backup` command nightly in a maintenance window, and after
   critical configuration changes. WAL archiving runs continuously with a
   five-minute segment switch timeout when there is WAL activity. Schedule
   `check` every five minutes from cron or a systemd timer, using the same
   private environment and checkout. Route failures to the operator's
   existing alert channel. Only one backup/mirror/restore runs against a
   repository at a time. Health monitoring is lightweight; no additional
   daemon or paid service is required.
4. To mirror off-host, use an existing approved server or separate filesystem.
   Create the target directory and configure its restricted SSH account, host
   verification and destination ACLs. Set `BI3LI_BACKUP_REMOTE` to
   `operator@backup-host:/approved/bi3li` or an absolute mounted path and run
   `bash scripts/bi3li-recovery.sh mirror`. Schedule this independently at an
   interval matching the off-host recovery objective. WAL is copied first,
   then backup objects, then completion manifests. The mirror never copies
   encryption keys or deletes files from the destination. Off-host freshness
   is measured by the mirror job; the dashboard reports local backup markers.

**Retention:** Start with an approved 30-day target, adjusted for customer
retention, holds and the recovery objective. Keep at least two independently
restorable verified sets, and all WAL and timeline history needed from the
start of the oldest retained base through the newest eligible target. Do not
delete WAL by its modification time. The scripts do not prune backup sets or
WAL. Review an explicit retention plan before pruning either copy; mismatched
timelines and incomplete copy jobs must never remove the last working set.
Account for repository growth in monitoring. Document backups past their
expiry if a legal hold requires keeping them, and keep the independent
deletion reconciliation ledger for at least the longest retained backup.

**Encryption-key recovery:** Escrow the exact passphrase independently of
both the deployment and the replica repository, for example in an approved
password vault with a second authorized custodian and an offline sealed copy.
Test retrieving an independent copy on a fresh recovery host and decrypting
the manifest and config archive. Do not use Git or customer-facing storage.
When rotating, start a new archive/repository generation and retain the old
key until all retained archives under it expire. A lost key cannot be reset by
PostgreSQL or reconstructed from encrypted backups.

## Restore a fresh isolated project

1. On an isolated host, create an **unused Compose project name** and a fresh
   private working directory. Keep it on loopback, use an unused proxy subnet
   and ports, and do not attach the production egress overlay or Meta webhook.
   Use a **read-only copy of the encrypted repository** and the independently
   recovered key. Verify its completion manifest and recover config into an
   empty, protected directory (the archive is sensitive):

   ```sh
   umask 077
   set -o pipefail
   mkdir -m 0700 "$PRIVATE_CONFIG"
   gpg --batch --pinentry-mode loopback --no-symkey-cache \
     --passphrase-file "$BI3LI_BACKUP_KEY_FILE" \
     --decrypt "$BI3LI_BACKUP_REPOSITORY/sets/$SET/config.tar.gpg" \
     | tar -xf - -C "$PRIVATE_CONFIG"
   ```

   Put the recovered env and secrets into the recovery project; use the same
   PostgreSQL major version and roles, and keep the MFA key matching the
   restored ciphertext. For a time target after the paired snapshot, use the
   credential versions that match that target if a rotation occurred. Override
   the host, network, ports, paths and image tags appropriately. Do not point
   at live volumes. In the private env set:

   ```sh
   export COMPOSE_PROJECT_NAME=bi3li-recovery-UNIQUE
   export COMPOSE_FILE=compose.yaml:compose.backup.yaml:compose.recovery.yaml
   export BI3LI_CONFIRM_ISOLATED=YES
   bash scripts/bi3li-recovery.sh restore "$SET"
   ```

   With an explicit UTC target, append `2026-12-31T14:00:00Z` (or the actual
   timestamp). The target must be reachable from the selected base through
   archived WAL. Default restores the set's named point and matching media.
   A time target after that point can restore later message rows but cannot
   restore media files absent from the selected archive. The script refuses
   nonempty volumes, incompatible recovery configuration or unreadable
   archives. Recovery never writes to the source WAL archive.
2. Keep the API and workers stopped while reconciling known data erasures
   using the approved independent manifests. Apply the
   [restored-data procedure](production-security.md#retention-and-data-requests),
   then run `bash scripts/bi3li-recovery.sh audit-media`. Missing/non-regular
   files, attachment references and incorrect lengths fail the check. Recover
   the matching private blobs from a verified version or document exceptions
   before making the restored workspace available. Verify checksums of
   representative user attachments; the archive manifest authenticates the
   encrypted objects. Run `app.commercial.refresh` in bounded batches if
   needed for a large dataset. Leave commercial sources and the notification
   occurrence ledger intact so already published reminders do not duplicate.
3. The restore command revokes restored sessions, trusted browsers, login
   challenges and unused recovery codes. Enrolled authenticators still work
   with the escrowed MFA key. After fresh authentication, regenerate recovery
   codes; use the approved identity recovery procedure for an inaccessible
   authenticator. Start the isolated stack with `up -d --no-build --wait`.
   Verify attachment playback, dashboard state, and notifications that became
   due while the worker was stopped. Keep the recovery overlay while testing.
4. As an administrator, open `/operations` and reconcile the uncertain send
   list with signed provider callbacks and provider records. Existing pending
   reservations and idempotency keys are retained up to the database target.
   The list distinguishes unknown provider acceptance from confirmed acceptance
   without a delivery receipt. In normal operation a two-minute grace period
   allows for in-flight requests and callbacks; during recovery all such sends
   are shown immediately.
   A review leaves the underlying delivery status untouched. For anything
   still uncertain, record **do not resend**. Look outside Bi3Li for dispatches
   between the restore cutoff and failure: a reservation absent from the
   recovered database cannot be discovered by scanning restored rows.
   Compare operator records and the provider's authorized delivery history.
   The service will not automatically replay an ambiguous send.
5. Only after the above checks and explicit authorization, sign in with
   recent MFA and type `RECONCILED` on Operations. Every unconfirmed send
   must have a review or a definitive provider outcome first. Approval
   records who released the durable database hold; it does not enable
   WhatsApp in configuration. Keep the recovery overlay's sending switch off
   until the separately approved production cutover. Never open two writers
   against the same WABA or mirror a promoted recovery timeline into the
   source archive directory without a new archive plan.

## Monitoring and response

`/api/v1/health` and `/api/v1/health/db` are suitable for an external HTTPS
probe (configure an authorized destination and the proper CA). `/operations`
uses admin authentication and recent MFA for reviews and recovery release. It
provides worker heartbeat and queue age, ASR probing, commercial projection
freshness, reminder lag, failure counts, media filesystem free space, backup
freshness and pending-send outcomes. Webhook counters are API-process totals
and reset on restart; proxy-rejected requests and unreachable API instances are
outside those counters. The last persistence failure is also visible to the
separate host monitor through a private timestamp. A stale heartbeat detects a
stopped or stuck worker; it does not prove every job succeeded. Investigate
oldest age and failure counts together. An inactive installation can have no newly archived WAL until
database writes advance the segment; distinguish inactivity from archive
failure in `pg_stat_archiver`.

Operations shows available GiB and usage for media, plus PostgreSQL and backup
storage when the host probe is recent. The **25 GiB** target is advisory and
`BI3LI_OPS_DISK_MIN_FREE_PERCENT` (default **15%**) is a warning. Neither
affects startup, authentication, inbox access, or transcription workers.
`BI3LI_OPS_DISK_CRITICAL_FREE_BYTES` (default **1 GiB**) pauses bulk approval,
new bulk AI work, and automatic attachment downloads when media or the last
observed database filesystem is critically low. Pending jobs and attachments
stay queued; normal eligibility, leases, and approval expiry still apply.
Already-running operations can settle. Backup capacity warnings do not pause
live work. The host `check` command can return nonzero to alert an operator;
do not use it as a startup or shutdown condition.

Database and media storage failures emit sanitized error logs immediately and
are surfaced in private Operations. Inbound webhook persistence failures return
`503` for provider retry; acknowledged message writes use a committed PostgreSQL
transaction. Low disk space never triggers automatic cleanup. These controls
do not replace encrypted storage or verified backup and recovery.

Start with database RPO ≤1 hour, media RPO ≤24 hours, and combined RTO ≤4
hours. The host probe records database and backup filesystem free space even when
they use separate mounts; the API probes its own media filesystem. A
weekly restore or agreed equivalent drill is stronger evidence than a green
backup-age indicator. See the staging evidence below for fixture scope.

## Reproduce the staging drill

Build the four `v1-rc-final` images, provision the pinned ASR models, and
supply the publisher's short local WAV (or a synthetic WAV). The drill creates
two disposable loopback projects and uses only a private Meta simulator. The
simulator injects an ambiguous response and records opaque callback IDs so
duplicate provider submissions can be counted. `--browser` exercises the
protected view in local Chrome; omit it when only API and worker checks are
available.

```sh
backend/.venv/bin/python deploy/recovery-drill.py \
  --release v1-rc-final --sample /path/to/sample.wav --browser
```

Backend unit regression: **1,250 passed**. Targeted isolated PostgreSQL
regression (notifications, projections, operations dispatch guard and prepared
replies): **34 passed** in the normal suite order. An initial out-of-order run
exposed an existing reminder test's assumption about the global due queue.
Frontend lint, type check, production build and **21 frontend tests** passed.
The existing Docker security and staging smoke suite also passed against the
new schema.
The configured legacy database was inspected read-only and stayed at
`9bb3e6e417a1`; migration `d74cbca14621` is used on isolated staging only.

The December 31, 2026 Docker recovery drill replayed to an explicit UTC cutoff
from an encrypted repository mirrored to a separate local directory. On this
machine, PostgreSQL replay and restore initialization took **51.21 s**; the API
was healthy after erasure and media reconciliation in **91.24 s**; end-to-end
verification finished in **121.96 s**. The drill checked both retention of an
inbound committed after the base backup but before the target and exclusion of
one acknowledged inbound committed after the target. The final measured
source write was **0.301 s after the target**. No tested pre-target record was
lost outside the separately approved synthetic erasure. The restored media
bytes and shared inode matched; deliberately removing one attachment made
the media audit fail before it was repaired.

The drill also revoked the restored session, reapplied the post-backup erasure,
rejected its delayed webhook replay, killed and restarted the transcription
container, recovered an injected expired lease, resumed a bounded projection
backfill, and published the due reminder without duplicating the existing one.
Two simulated WhatsApp requests reached the provider fixture. The restored
review queue distinguished one unknown provider outcome from one provider
acceptance without a delivery receipt. Replaying the same idempotency key,
restoring the state, processing signed statuses, and recording an operator
review produced no additional provider requests. The
admin view was checked at **360, 390, 430, 768 and 1440 px**.

These timings are for small synthetic data on one host. They demonstrate the
target and recovery procedure, not a production RPO or RTO. The timer starts
after the mirror is available and the images are built; it excludes moving the
backup across a network, provisioning, and DNS cutover. A remote SSH mirror,
external alert delivery, host-loss drill, and production-sized restore remain
unverified.
