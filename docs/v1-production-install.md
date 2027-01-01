# Bi3Li v1.0.0 — fresh production installation

Use the local release tag `v1.0.0` and Alembic head `60de6b4ab417`, starting
from empty PostgreSQL and media volumes. Do not import development data, media,
accounts, configuration, or keys. The initial launch is a personal, inbox-first
deployment using Meta. Keep all outbound, DeepSeek, GoWA, and Web Push off.

## Host, DNS, and storage

- Existing Linux x86-64 VPS: **4 vCPU, 8 GiB RAM, 80 GB SSD or larger for the
  stack**, plus separately sized space for the encrypted backup repository.
  Use a supported Linux release, Docker Engine with BuildKit and Compose
  v2.24+, Git, Bash, curl, CA certificates, OpenSSL, GnuPG, rsync and GNU
  coreutils. Use synchronized time for MFA. The default ASR configuration is
  three threads, a 3 GiB container limit and one inference slot.
- Use `/srv/bi3li` for the release and a dedicated Compose project `bi3li-v1`.
  Persist the PostgreSQL, private media, Operations, Caddy data and Caddy
  configuration volumes. Keep `.secrets` and private host configuration
  directories at `0700`; restrict SSH and Docker membership to the operator.
  Encrypt host storage for customer data at rest, including DB/media volumes
  and any host snapshots.
- Choose one public hostname. After approval, point its A record at the VPS
  and open TCP 80/443 for Caddy. Leave AAAA unset unless IPv6 is configured and
  verified. Use DNS directly to Caddy; do not add a CDN or proxy to this
  configuration. Keep SSH restricted and expose no DB, API, ASR or worker
  port. Caddy obtains and renews a publicly trusted certificate.
- Use `/srv/bi3li-backup` on private storage separate from the live Docker data
  filesystem. Set an **existing off-host** SSH destination such as
  `backup-user@backup.example.net:/private/bi3li-v1` or an independently
  mounted off-host filesystem. Verify the SSH host key and restrict the
  destination account and directory. Allow room for versioned encrypted
  DB/media/config sets and continuous WAL over the approved retention window.
  Keep the backup passphrase in `/srv/bi3li-key/backup-key` and escrow a copy
  outside both the VPS and backup repository. The mirror never copies the key.

## 1. Transfer and configure, with the firewall closed

Transfer the tagged source privately; a GitHub push is unnecessary:

```bash
git archive --format=tar.gz --prefix=bi3li/ -o bi3li-v1.0.0.tar.gz v1.0.0
sha256sum bi3li-v1.0.0.tar.gz
```

Verify the digest on the VPS and extract under `/srv` in a new directory owned by
the deployment operator. In `/srv/bi3li`, create `deploy/.env` from
[`deploy/.env.example`](../deploy/.env.example) with mode `0600`. Keep the
template's resource, media, rate-limit and proxy settings; if the proxy subnet
overlaps a host network, change `BI3LI_PROXY_SUBNET`, `BI3LI_PROXY_IP` and
`BI3LI_API_PROXY_IP` together. Set these release and initial loopback values:

```dotenv
BI3LI_RELEASE=v1.0.0
BI3LI_POSTGRES_RELEASE=18.7-bi3li2
BI3LI_HOST=localhost
BI3LI_ORIGIN=https://localhost:8443
BI3LI_BIND_IP=127.0.0.1
BI3LI_HTTP_PORT=8080
BI3LI_HTTPS_PORT=8443
BI3LI_ACME_EMAIL=
META_WABA_ID=
META_PHONE_NUMBER_ID=
META_DISPLAY_NUMBER=
META_AUTHORIZED_RECIPIENT=
META_API_VERSION=
META_OUTBOUND_ENABLED=false
DEEPSEEK_ENABLED=false
DEEPSEEK_MODEL=
```

Generate fresh `.secrets/db_admin`, `db_app`, `db_migrate` and `mfa` with the
[secret setup commands](deployment.md#1-prepare-the-host-and-configuration).
Create empty `meta_access`, `meta_app`, `meta_verify` and `deepseek_key` files
as those commands show. Keep mounted files container-readable (`0444` inside a
`0700` directory). Keep the production MFA key in encrypted off-host escrow.
Leave VAPID unconfigured. The Compose stack supplies an empty automatic-send
test-recipient setting and keeps customer document transfer disabled.

Create `/srv/bi3li-config/recovery.env` (`0600`) outside the checkout. Make
`/srv/bi3li-config`, `/srv/bi3li-key`, and the local backup repository private
and writable by the deployment operator. Generate a strong unique passphrase
in `/srv/bi3li-key/backup-key` without printing it, set the file to `0444`
inside the `0700` key directory, and verify independent escrow. Configure:

```bash
COMPOSE_PROJECT_NAME=bi3li-v1
COMPOSE_FILE=compose.yaml:compose.backup.yaml
BI3LI_CONFIG_ENV=/srv/bi3li/deploy/.env
BI3LI_CONFIG_SECRETS=/srv/bi3li/.secrets
BI3LI_BACKUP_REPOSITORY=/srv/bi3li-backup
BI3LI_BACKUP_KEY_FILE=/srv/bi3li-key/backup-key
BI3LI_BACKUP_REMOTE=backup-user@backup.example.net:/private/bi3li-v1
BI3LI_HEALTH_ORIGIN=https://localhost:8443
BI3LI_HEALTH_CA_FILE=/srv/bi3li-config/staging-root.crt
```

Replace the example remote with the approved destination. For a new project,
verify the following container and volume listings are empty **before**
starting. Stop if a command fails or the project already contains data.

```bash
cd /srv/bi3li
set -a
source /srv/bi3li-config/recovery.env
set +a
dc() { docker compose --env-file "$BI3LI_CONFIG_ENV" "$@"; }
docker ps -aq --filter "label=com.docker.compose.project=$COMPOSE_PROJECT_NAME"
docker volume ls -q --filter "label=com.docker.compose.project=$COMPOSE_PROJECT_NAME"

sh scripts/provision-fihria-models.sh .local/deploy-models
dc config --quiet
dc build api web asr db
bash scripts/bi3li-recovery.sh prepare
dc up -d --no-build --wait db
dc run --rm --no-deps migrate
dc run --rm --no-deps migrate python -m alembic current --check-heads
dc run --rm --no-deps migrate python -m alembic check
```

Require `60de6b4ab417 (head)` and no new Alembic operations. Check all four
counts are zero before creating the owner:

```bash
dc exec -T --user postgres db psql -X -U postgres -d bi3li -v ON_ERROR_STOP=1 \
  -c 'SELECT (SELECT count(*) FROM users) AS users,
             (SELECT count(*) FROM contacts) AS contacts,
             (SELECT count(*) FROM messages) AS messages,
             (SELECT count(*) FROM whatsapp_accounts) AS whatsapp_accounts;'
dc up -d --no-build --wait --wait-timeout 120
dc exec api bi3li-entrypoint python -m app.cli create-admin
dc exec -T web cat /data/caddy/pki/authorities/local/root.crt > "$BI3LI_HEALTH_CA_FILE"
curl --fail --cacert "$BI3LI_HEALTH_CA_FILE" "$BI3LI_HEALTH_ORIGIN/api/v1/health/db"
```

Use an SSH tunnel and a staging profile that trusts only the exported public
CA as described in [loopback staging](deployment.md#2-build-and-run-loopback-staging).
Enroll the intended owner in MFA and save recovery codes securely. Use a separate
isolated project for synthetic customers and a second test owner.

## 2. Verify recovery before accepting customer traffic

```bash
bash scripts/bi3li-recovery.sh backup
bash scripts/bi3li-recovery.sh mirror
bash scripts/bi3li-recovery.sh check
```

Record the completed backup set. Verify a restore **from the off-host copy**
using an unused loopback project, the independently recovered passphrase, and
the [restore procedure](operational-recovery.md#restore-a-fresh-isolated-project).
Check DB, media, the MFA key, recovery hold and any erasure manifests. Schedule
`backup` nightly, `check` every five minutes, and `mirror` at the agreed
off-host recovery interval, each loading the same private environment. Route
failures to the operator. The scripts do not prune archives; approve retention
and WAL coverage before removing anything.

## 3. Public HTTPS and Meta, only after approval

In `deploy/.env`, set the approved hostname, exact origin and ACME contact
(`bi3li.example.com` and `operator@example.com` below are placeholders):

```dotenv
BI3LI_HOST=bi3li.example.com
BI3LI_ORIGIN=https://bi3li.example.com
BI3LI_ACME_EMAIL=operator@example.com
BI3LI_BIND_IP=0.0.0.0
BI3LI_HTTP_PORT=80
BI3LI_HTTPS_PORT=443
```

Update `/srv/bi3li-config/recovery.env` with
`COMPOSE_FILE=compose.yaml:compose.production.yaml:compose.backup.yaml`,
`BI3LI_HEALTH_ORIGIN=https://bi3li.example.com` (using the real hostname), and
`BI3LI_HEALTH_CA_FILE=`. Apply approved DNS and firewall changes. Reload
the private environment and validate trusted HTTPS from a separate client:

```bash
set -a
source /srv/bi3li-config/recovery.env
set +a
dc config --quiet
dc up -d --no-build --wait --wait-timeout 120
curl --fail --show-error "$BI3LI_HEALTH_ORIGIN/api/v1/health"
curl --fail --show-error "$BI3LI_HEALTH_ORIGIN/api/v1/health/db"
```

After Meta onboarding approval, put the scoped access token, app signing
secret, and webhook verify token in `.secrets/meta_access`, `.secrets/meta_app`
and `.secrets/meta_verify`. Set `META_WABA_ID`, `META_PHONE_NUMBER_ID`,
`META_DISPLAY_NUMBER`, `META_API_VERSION`, and `META_AUTHORIZED_RECIPIENT` in
`deploy/.env`; use the explicitly approved operator/test number even for
inbound-only use. Keep `META_OUTBOUND_ENABLED=false`.

```bash
dc up -d --no-build --force-recreate --wait api
dc exec api bi3li-entrypoint python -m app.cli check-whatsapp
dc exec api bi3li-entrypoint python -m app.cli associate-whatsapp --email "$OWNER_EMAIL"
```

Set `OWNER_EMAIL` to the provisioned owner's email before association. In the
Meta console, verify `https://<approved-hostname>/api/v1/whatsapp/webhook` and
subscribe the WABA to `messages`. Refresh and mirror the encrypted backup after
installing the credentials.

## Production acceptance before admitting customer data

- [ ] Verify public certificate trust, HTTP-to-HTTPS redirect, only the intended
  network exposure, health endpoints, Alembic head, disk/worker/WAL health and
  the independent encrypted restore. Confirm unauthenticated API/private media
  access is rejected and operational logs omit secrets and customer content.
- [ ] Confirm fresh MFA, recovery codes, secure sessions, owner isolation,
  authenticated WebSocket updates and private media. With separately approved
  inbound test traffic, verify signed Meta text/voice intake, duplicate
  suppression, ASR, Client Fiche, and Pilotage. Check that no outbound send was
  attempted. Physical smartphone and Web Push acceptance remains deferred.
- [ ] Record the controller/operator, approved processing purpose, customer
  notice, retention and erasure/access process, and hosting, backup and Meta
  processor locations. Confirm applicable Moroccan Law 09-08/CNDP notification,
  authorization and cross-border transfer requirements where applicable
  ([customer data protection runbook](production-security.md#launch-blockers)).
  Keep identity, bank and financing documents out of V1. Review retention
  targets for messages, recordings, transcripts, derived data, quarantine and
  backups; they are review thresholds, not automatic deletion. Verify
  scoped export and approval-gated erasure with synthetic records on an
  isolated copy. Keep an encrypted erasure ledger separate from backups and
  reconcile erasures before any restored data is reopened.

If any acceptance gate fails, keep the webhook and dispatch closed to customer
traffic. Follow [deployment rollback](deployment.md#4-operate-and-release) and
[operational recovery](operational-recovery.md); preserve the volumes and do
not downgrade the schema as a routine rollback.
