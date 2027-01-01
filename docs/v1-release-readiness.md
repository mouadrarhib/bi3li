# Milestone 12.8 — V1 release readiness

**Release decision:** `v1.0.0` is frozen for a fresh, inbox-first installation.
Follow the [V1 production runbook](v1-production-install.md). Public deployment
and Meta onboarding still require owner approval and verification on the VPS.
Meta remains the default provider. Keep GoWA, DeepSeek
and all automatic sending disabled for the initial cutover. The existing Meta
outbound policy permits only one explicitly configured recipient, including
manual sends. If replying to arbitrary customers from Bi3Li is required for
launch, the current candidate cannot meet that requirement.

## Ready for personal production use

| Area | Release audit |
| --- | --- |
| Authentication and owner isolation | CLI account provisioning; browser MFA enrollment and recovery codes; secure cookies, trusted-origin checks and admin-only Operations/AI policy. Synthetic cross-owner checks cover conversations, transcripts, Client Fiche, labels, resources and attachments. Caddy uses the same-origin referrer policy from the iPhone staging fix so WebKit can send the origin required for sign-in. |
| Messaging | Meta signature/verification, deduplication, media intake and owner routing tested with fixtures. Outbound stays blocked by configuration; the existing account, authorized-recipient, service-window, idempotency and recovery-hold checks still apply. GoWA remains experimental and out of the deployment stack. |
| Transcription and Client Fiche | The private ASR service and PostgreSQL queue can process inbound voice automatically. Client Fiche supports manual edits and actions, and displays derived AI facts when available; with DeepSeek off, do not expect fresh AI extraction. Treat machine transcripts and derived insights as reviewable. |
| Resources, labels and Pilotage | Owner-scoped catalog and resource administration, labels and filtering, commercial projections, reminders and reporting remain available with AI off. In-app notifications are available; a reminder does not initiate a send or a call. Production keeps customer WhatsApp document transfer disabled; PDFs can still be managed in Resources. |
| AI assistance and budgets | **Offline verified**, using reconstructed DeepSeek output and simulated WhatsApp: 46/46 overall, 27/27 eligible responses and resource selections, 26/27 eligible without retry; 0 unauthorized or duplicate dispatches. The 15-case holdout fixture group passed 15/15 (12/12 eligible responses and resource selections). One expected legacy extraction was rejected and one injected retry recovered. These are offline fixture results, not new first-attempt live evidence. No V1 live reliability or provider billing claim. Platform/account caps, price, reserve/settle and pause are covered by isolated workflow tests. |
| Persistence and recovery | A private logical copy of the existing database upgraded from `9bb3e6e417a1` to `60de6b4ab417`; row counts matched in all 44 pre-existing tables in `public` (678 rows), and both push tables were created. A second PostgreSQL 18 copy verified the migration/runtime role split after temporarily granting the migrator `CREATE` for import of the private legacy schema. The source remained at `9bb3e6e417a1`. On fresh V1 schemas, customer export/erasure includes the current schema inventory and customer-linked push deliveries. Device subscriptions and keys stay outside customer exports. |
| Service health and errors | Preserve the existing production error redaction, health endpoints and Operations checks. Age alarms for queued AI work are disabled when the provider is intentionally off. Media, transcription and reminder age checks remain active. |
| Milestone 12.7 | Implementation preserved, including session-bound push and the install shell. Docker now includes the pinned Web Push dependencies and frontend public assets. Physical acceptance stays pending; see [smartphone acceptance](mobile-push-acceptance.md). |

### What can be set up in the browser

| Task | Browser workflow | Manual configuration |
| --- | --- | --- |
| First account | Sign in, enroll an authenticator, save recovery codes. **Account settings** manages recovery codes, trusted browsers, session and reply preferences. Profile name/email are displayed. | Provision the first user with `python -m app.cli create-admin` in the API container; use `create-salesperson` for a non-admin. No browser sign-up or provisioning. Retain the matching server-side MFA key for a migrated account. |
| WhatsApp | The Inbox lists associated accounts and filters messages by account. | Configure Meta IDs/version and the mounted secrets, check and associate with the CLI, then register and subscribe the webhook in the Meta console. Pairing, secrets and provider changes are outside the Bi3Li UI. |
| Catalog and resources | **Resources → Vehicles** creates, edits, archives/restores models and manages covers. **Resources → Library** creates and edits collections and text/media items, associates vehicle models, and manages availability and use of each item. | Enter actual inventory and approved customer-facing material. No seed file is required. |
| Labels and Pilotage | Manage labels from the Inbox and assign them from **Étiquettes du client**. Use Pilotage for the queue and activity reporting. | Check the imported projections and run the bounded backfill command if needed. |
| AI | **Administration** sets platform/account limits, prices and availability with recent MFA. **Account settings → Reply assistance** controls background drafts and the guarded test-recipient automatic-send setting. | The API token lives in `.secrets/deepseek_key`; the model and provider switch live in `deploy/.env`. Leave the provider switch and automatic sending off for V1. A browser toggle cannot override any server-side sending or budget gate. |

## Blocking deployment — launch in this order

1. [ ] **Approve scope and host.** Select an existing Linux x86-64 VPS with 4 vCPU,
   8 GiB RAM and about 80 GB of disk plus room for the backup repository. Confirm
   the hostname, ACME contact, and an existing private off-host backup destination.
   Transfer the reviewed source (including Milestone 12.7's new files) and build
   distinct release-tagged images. Restrict SSH/Docker access. Follow
   [Deployment §§1–2](deployment.md) with loopback HTTPS and synthetic data first.
2. [ ] **Initialize the fresh release.** Use new production volumes, migrate
   from empty to `60de6b4ab417`, and create the owner. Do not import development
   data, media, accounts, settings or secrets. The earlier legacy copy was
   migration evidence only; it is not an input to this installation.
3. [ ] **Enable recovery on the target before customer traffic.** Configure the
   private env, backup repository and independently escrowed passphrase in
   [Operational recovery](operational-recovery.md). Use `compose.backup.yaml`
   during private staging; for public production use
   `COMPOSE_FILE=compose.yaml:compose.production.yaml:compose.backup.yaml`
   and the same production project in the operator and monitor environments.
   Use `prepare` before starting the archive-enabled database. Take an encrypted
   paired backup, mirror it off-host, and verify an isolated restore. Schedule
   nightly backup, five-minute `check`, and mirroring to the approved destination.
   Check `/operations` and the host monitor for disk, worker heartbeat, oldest
   job, backup/WAL freshness, and the dispatch hold.
4. [ ] **Approve and open trusted HTTPS.** Set the exact `https://` origin and public
   hostname in `deploy/.env`; point DNS at the VPS and open only TCP 80/443 for
   Bi3Li. Publish an AAAA record only if IPv6 reaches this Caddy instance.
   Use the [production startup commands](deployment.md#3-prepare-public-https-after-staging-approval)
   with the backup overlay. Confirm real certificate trust, HTTP redirect,
   `/api/v1/health`, `/api/v1/health/db`, MFA, WebSocket updates and private media
   from a separate client. Check the target image tags, Alembic head and service
   health. Verify `META_OUTBOUND_ENABLED=false`, `DEEPSEEK_ENABLED=false`,
   no GoWA service, and **Automatic sending** off for the owner.
5. [ ] **Approve and onboard Meta inbound.** Install the scoped credentials and
   identifiers, run `check-whatsapp` and `associate-whatsapp`, and register the
   HTTPS webhook and subscribe to `messages` in Meta. Confirm an approved inbound
   text and voice note route only to the intended owner, deduplicate, and
   transcribe. Check the Client Fiche, resource CRUD, labels, Pilotage and
   operations health in the browser. Refresh and mirror the encrypted backup
   after installing the credentials. A provider submission is not delivered
   evidence. If a manual send is required, get separate approval for one named
   authorized recipient, keep automatic sending off, and confirm the provider
   receipt and handset delivery before accepting outbound.

**Stop/rollback:** If trust, MFA, owner isolation, data/media, queue progress or
backup checks fail, pause onboarding and keep dispatch off. Use
[application rollback](deployment.md#4-operate-and-release) only when the previous
release accepts the current schema. After a schema change, use a forward fix or
an explicitly authorized coordinated restore; identify the write-loss window,
reconcile unknown sends and release the recovery hold with recent MFA only
after review. Keep the retained volumes, release images and recovery credentials.

## Deferred improvements

- Physical iPhone/Android installation, OS permission and lock-screen push
  acceptance after trusted HTTPS; keep VAPID unconfigured in the V1 launch.
- GoWA rollout, DeepSeek live reliability certification, automatic sending and
  any broader outbound scope. Existing narrowly scoped provider evidence does
  not certify the full current suite. No automatic follow-ups are part of V1.

## Local verification

- 1,288 backend unit tests, 21 frontend unit tests and 84 Chromium browser tests
  passed. The full isolated PostgreSQL run passed 257/258; the remaining case
  passed on focused retest after its notification listener was pointed at the
  same isolated database as its worker. The final targeted PostgreSQL retest
  passed 31/31.
- The browser against the Compose API created a vehicle and linked resource,
  reloaded the saved resource, saved and reloaded an AI budget, and verified that
  both DeepSeek and automatic sending were off. No external API calls were used.
- The final loopback Compose smoke passed. It covered trusted local TLS, MFA,
  owner isolation, signed Meta fixture intake, ASR, replay, retained volumes,
  credential rotation, customer export/erasure and log redaction.
- The final encrypted recovery drill passed. It mirrored to a separate local
  repository, replayed WAL to the chosen UTC point, reconciled media and
  erasure, recovered an interrupted ASR job and due reminders, and verified the
  dispatch hold in Chromium. Full post-restore verification took about 82
  seconds on the local fixture. No off-host production restore was tested.
- The first offline AI run passed 20/46: the release test's outbound-off setting
  blocked expected simulated submissions. The retest passed 46/46 after the
  mock transport fixture set its own switch. Production remains off by default.
- Production Compose (including the backup layer) and public Caddy configuration
  validated locally. Public DNS, ACME issuance, real Meta intake and delivery are
  target-host checks; none were exercised by the loopback stack.

### Repeat the checks

Run these against local Docker only. Use the publisher's short WAV or a
synthetic speech sample. The Meta endpoint is a private simulator, and the
recovery drill copies encrypted files between local repositories.

```bash
BI3LI_RELEASE=v1-rc-final docker compose build api web asr db
backend/.venv/bin/python deploy/staging-smoke.py \
  --release v1-rc-final --sample /path/to/sample.wav
backend/.venv/bin/python deploy/recovery-drill.py \
  --release v1-rc-final --sample /path/to/sample.wav --browser
```

Run `npm run lint`, `npm test`, and `npm run test:browser` from `frontend/`.
From `backend/`, run `python -m pytest -q tests/unit` and the isolated
`python -m pytest -q tests/integration` with PostgreSQL tools on `PATH`;
set `BI3LI_COMMERCIAL_BROWSER=1` after building the frontend to include
the integrated browser workflow. For AI, use only the `--offline` or replay
commands in the [evaluation runbook](../backend/evaluation/README.md).
