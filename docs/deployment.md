# Bi3Li deployment and staging

For the first production install of `v1.0.0`, use the
[fresh V1 production runbook](v1-production-install.md). The generic logical
import procedure below is outside that release.

The Compose stack targets **Linux x86-64** with Docker Engine, BuildKit and
Docker Compose v2.24 or newer. Allow about **4 vCPU, 8 GiB RAM and 80 GB of disk**
for staging and a small pilot. Use `deploy/.env` for non-secret Compose settings;
Compose does not read `backend/.env`. The repository's
[production and AI verification requirements](../AGENTS.md) still apply.

The `web` container serves the Vite build and routes `/api`, the WhatsApp webhook
and WebSockets through Caddy. `api` runs **one** Uvicorn process with its existing
media, commercial and PostgreSQL notification loops. Dossier and reply workers
remain disabled. `transcription` runs the existing polling worker against a
private fihrIA-ASR server. The `db`, `api`, `asr` and `transcription` services
publish no host ports. Only Caddy publishes HTTP and HTTPS.
Use one ASR slot, three ASR threads/CPU quota, and the default 3 GiB ASR
limit on the 4-vCPU/8-GiB VPS. The steady container limits total 6.25 GiB;
leave the remainder for the host, Docker, and one-off maintenance.
For encrypted backups, WAL retention, and outage procedures, follow
[Operational recovery](operational-recovery.md).

## 1. Prepare the host and configuration

1. On the VPS, install Git, CA certificates, OpenSSL, curl, GnuPG, rsync,
   GNU coreutils and the matching
   [official Docker Engine and Compose plugin](https://docs.docker.com/engine/install/).
   Check `docker version` and `docker compose version`. Docker access is
   privileged; restrict it and SSH to the release operators. Keep the public
   firewall closed to Bi3Li until staging has been accepted.
2. Check out the intended release in a dedicated directory. From the repository
   root, copy the Compose template and set a unique `BI3LI_RELEASE` for each
   release. Reuse the same Compose **project name** on this host for future
   upgrades; the project name scopes the named volumes.

   ```sh
   (umask 077; cp -n deploy/.env.example deploy/.env)
   ```

3. For a **new** installation, generate separate files for the database roles
   and MFA encryption key. The Meta and DeepSeek files are empty until needed. The command
   refuses to overwrite files. The directory is `0700`; the individual files
   need to be readable inside the non-root containers because local Compose
   mounts file-backed secrets without remapping their UID/GID.

   ```sh
   (
     umask 077
     mkdir -p .secrets
     chmod 0700 .secrets
     set -eC
     for name in db_admin db_app db_migrate; do
       openssl rand -hex 32 > ".secrets/$name"
     done
     openssl rand -base64 32 | tr '+/' '-_' > .secrets/mfa
      for name in meta_access meta_app meta_verify deepseek_key; do
       : > ".secrets/$name"
     done
     chmod 0444 .secrets/db_admin .secrets/db_app .secrets/db_migrate \
        .secrets/mfa .secrets/meta_access .secrets/meta_app .secrets/meta_verify \
        .secrets/deepseek_key
   )
   ```

   Keep the MFA key in encrypted off-host secret storage. It is required to
   decrypt existing users' TOTP factors after recovery. Restore files with the
   appropriate owner and permissions. Changing a database password file does
   not change the password of an already initialized PostgreSQL role; rotate
   the role and the file together in a planned window. On SELinux-enforcing
   hosts, if the Docker daemon uses SELinux container labeling, ensure mounted
   secret files have a container-readable label while retaining the private
   parent directory (for example `chcon -R -t container_file_t .secrets`).
4. Provision the pinned ASR files:

   ```sh
   sh scripts/provision-fihria-models.sh .local/deploy-models
   ```

   The script uses the publisher's [pinned Apache-2.0 model revision](https://huggingface.co/fihriaLab/fihrIA-ASR-0.6B-GGUF/blob/9214202587e33a5d26772567df96ab529b5e5343/README.md)
   and verifies both SHA-256 digests before accepting the files. To reuse an existing asset
   directory, point `BI3LI_ASR_MODEL_DIR` to it and run the same script against
   that directory for verification. The bind is read-only and must be readable
   by UID 10001. Do not add the weights or tokens to Git, a Docker build context
   or an image. The ASR image pins llama.cpp `b13171` and its archive hash.

## 2. Build and run loopback staging

The commands below use a shell function so every invocation uses the same env
file and project. Adjust ports in `deploy/.env` if needed and make
`BI3LI_ORIGIN` match the exact browser URL, including a nonstandard HTTPS port.
If `BI3LI_PROXY_SUBNET` overlaps another Docker or VPN network, change it,
`BI3LI_PROXY_IP` and `BI3LI_API_PROXY_IP` together. Uvicorn trusts forwarding
headers only from the fixed Caddy address on the isolated proxy network.

```sh
dc() { docker compose --env-file deploy/.env -p bi3li "$@"; }
dc config --quiet
dc build api web asr db
dc up -d --no-build --wait db
dc run --rm --no-deps migrate
dc run --rm --no-deps migrate python -m alembic current --check-heads
dc run --rm --no-deps migrate python -m alembic check
dc up -d --no-build --wait --wait-timeout 120
dc exec api bi3li-entrypoint python -m app.cli create-admin
```

`migrate` is a one-off service, not part of normal startup. It takes an
advisory lock and applies head using the migration role. API and transcription
startup check the schema revision and fail closed on mismatches. `alembic check`
should pass on a fresh database. On existing databases, inspect reported drift;
do not autogenerate or apply removal operations based on that check.

The PostgreSQL 18 volume is mounted at `/var/lib/postgresql`. First-time role
initialization applies only to an empty volume. It is not an import or migration
procedure for a laptop database. For an existing installation, see the
[logical import procedure](#import-an-existing-workspace). Do not point the new
stack at a legacy data directory. The API and transcription worker mount the **same** media
volume at `/var/lib/bi3li/media` with UID/GID 10001 and root mode `0700`.
Temporary files, atomic renames, and hard links therefore stay within one
filesystem.

Caddy uses its local CA in staging. To verify with curl without disabling TLS
verification:

```sh
dc exec -T web cat /data/caddy/pki/authorities/local/root.crt > staging-root.crt
curl --cacert staging-root.crt https://localhost:8443/api/v1/health/db
```

For access to VPS staging, forward the port with
`ssh -L 8443:127.0.0.1:8443 user@vps` and use the same `localhost` URL.
For browser testing, trust the exported root only in the dedicated staging
browser/profile or disposable machine. Do not copy the Caddy CA private key.
Stage with synthetic records and no live Meta credentials. The API has no public
egress, sends are rejected before reservation, and DeepSeek and automatic
dispatch are off. Empty Meta identifiers mean the media loop cannot run until a
configured fixture or authorized account exists.

### Repeatable synthetic smoke test

After building the four images, run from the repository root with the local
backend Python environment. Supply a **local public or synthetic speech WAV**
roughly 2–5 seconds long, such as the publisher's `sample.wav` documented in
the README.

```sh
backend/.venv/bin/python deploy/staging-smoke.py \
  --release v1-rc-final --sample /path/to/sample.wav
```

The test uses its own random Compose project, fresh PostgreSQL volume, synthetic
owner accounts and an internal HTTPS Meta fixture. It exercises signed webhook
intake, media downloads, worker inference, cross-owner security, limits and
explicit erasure of its own synthetic records. Only ports 18442/18443 on
loopback are used by default. The test stops
and removes its containers, retaining isolated synthetic named volumes. It does
not load secrets or connect to a laptop DB. See [security verification](production-security.md)
and the [Milestone 12.2 baseline](staging-verification.md).

### Import an existing workspace

Use private staging, a separate project name and an empty target volume. Shut
off provider dispatch and stop writers for the final source capture. Preserve
the matching media tree and MFA key in encrypted storage. Take a PostgreSQL
custom-format logical dump (`pg_dump -Fc --no-owner --no-privileges`) using the
source connection and a compatible client, and transfer it encrypted. Restore
before the first `migrate` on the target. Confirm `dc ps` shows only the intended
new project's database and confirm `public` has no application tables.

The rehearsed source also contains the private `bi3li_legacy_migrations` schema.
Grant database-level `CREATE` to the migration role only for the restore so it
can create that schema. Do not grant that role or legacy schema access to the
runtime role. In a Bash shell, with `DB_DUMP_GPG` pointing to the verified
encrypted custom dump and the surrounding deployment environment loaded:

```bash
(
  set -uo pipefail
  restore_grant() {
    dc exec -T --user postgres db psql -X -U postgres -d bi3li -v ON_ERROR_STOP=1 -c "$1"
  }
  gpg --decrypt "$DB_DUMP_GPG" >/dev/null || exit 1
  restore_grant 'GRANT CREATE ON DATABASE bi3li TO bi3li_migrator' || exit 1
  trap "restore_grant 'REVOKE CREATE ON DATABASE bi3li FROM bi3li_migrator'" EXIT
  gpg --decrypt "$DB_DUMP_GPG" |
    dc exec -T --user postgres db pg_restore -U postgres -d bi3li --role=bi3li_migrator \
      --no-owner --no-privileges --exit-on-error --single-transaction || exit 1
  restore_grant 'REVOKE CREATE ON DATABASE bi3li FROM bi3li_migrator' || exit 1
  trap - EXIT
) || exit 1
dc run --rm --no-deps migrate &&
  dc run --rm --no-deps migrate python -m alembic current --check-heads
```

Stop if the restore, privilege revocation or migration fails. Compare source
and target row counts and inspect `alembic check` drift before starting app
writers. Preserve any legacy tables. Restore the media tree with the original
blob names, hard links and UID/GID 10001 permissions, then run
`dc run --rm --no-deps ops python -m app.operations.cli audit-media`.
For a data cutover, run `dc run --rm --no-deps ops python -m app.operations.cli
hold-after-restore --confirm-isolated` on the **imported copy** before starting
its API; it revokes imported sessions, pauses AI and sets the dispatch hold.
Sign in again with MFA and follow the [reconciliation steps](operational-recovery.md#restore-a-fresh-isolated-project).

## 3. Prepare public HTTPS after staging approval

Keep the base Compose file and add `compose.production.yaml` explicitly. Set
`BI3LI_HOST` to the public hostname, `BI3LI_ORIGIN=https://<hostname>`,
`BI3LI_BIND_IP=0.0.0.0`, `BI3LI_HTTP_PORT=80`, `BI3LI_HTTPS_PORT=443`, and
`BI3LI_ACME_EMAIL` to the operator address. Create the corresponding DNS A
record. Open inbound TCP 80/443, leave the database and ASR private, and confirm
only the intended IPv4/IPv6 interfaces are reachable. Caddy uses public ACME in
this mode and persists certificates and renewal state in its named volume.
Prepare the encrypted backup repository and load its private environment first.
Use the same project and layer order for scheduled backups and monitoring.

```sh
dc() {
  docker compose --env-file deploy/.env -p bi3li \
    -f compose.yaml -f compose.production.yaml -f compose.backup.yaml "$@"
}
dc config --quiet
dc up -d --no-build --wait --wait-timeout 120
```

The override gives **only the API** provider egress. `META_OUTBOUND_ENABLED`
remains `false` unless explicitly approved in `deploy/.env`. The production
overlay expects `.secrets/deepseek_key` (empty at launch; create it with
the same protections if upgrading an existing secret directory).
Keep `DEEPSEEK_ENABLED=false` and automatic sending off for V1. To configure
DeepSeek after approval, put the token in that file, set `DEEPSEEK_MODEL`,
and finish the price, limits and activation steps in
[AI administration](ai-administration.md#configure-and-enable). Apply secret
changes by recreating the API.

For a separately authorized Meta setup,
install scoped Meta credentials in the mounted files, set the matching
identifiers in `deploy/.env`, then recreate `api` (this also refreshes rewritten
secret-file bind mounts). Use the existing CLI:

```sh
dc up -d --no-build --force-recreate --wait api
dc exec api bi3li-entrypoint python -m app.cli check-whatsapp
dc exec api bi3li-entrypoint python -m app.cli associate-whatsapp --email operator@example.com
```

Register `https://<hostname>/api/v1/whatsapp/webhook` with Meta only after
approval and subscribe the WABA's `messages` field. The Meta settings require
`META_AUTHORIZED_RECIPIENT` even with outbound disabled; use the explicitly
approved operator/test number. The send path still requires that single
recipient and the existing service-window checks. This procedure does not
onboard general customer recipients or authorize real messages.

## 4. Operate and release

```sh
dc ps
dc logs --tail 100 api transcription asr db web
dc exec api bi3li-entrypoint python -m app.commercial.refresh --batch-size 50 --max-batches 20
dc restart api transcription
dc up -d --no-build --wait --wait-timeout 120
```

The commercial worker normally backfills automatically. For a large import,
run the bounded command with API traffic closed (use
`dc run --rm --no-deps api python -m app.commercial.refresh ...` if the API is
stopped). Re-run until work is drained, then verify Pilotage and due reminders
before opening traffic. Do not treat a single zero batch as conclusive if a
live worker holds the backfill lock. A restart preserves media, sessions and
database queues. `restart` does not apply configuration or image changes; use
`up --no-build` with recreation for those. Docker health status checks
dependencies; it neither proves queue progress nor automatically restarts an
unhealthy process that stays alive.

**Upgrade:** save the current Compose files, env, image tags and schema revision.
Build the new immutable release tag before the maintenance window. Take and
verify a coordinated database/media backup, then stop `web`, `api` and
`transcription`. Keep `db` available; run `dc run --rm --no-deps migrate` once
with the new image. Check head and expected drift, backfill if needed, then
start the stack with `dc up -d --no-build --wait`. Run smoke checks. Keep
`BI3LI_POSTGRES_RELEASE` pinned during a normal application release; build and
schedule database image changes separately. Avoid combining application
migrations with a PostgreSQL major version upgrade.

**Roll back the application:** stop `web`, `api` and `transcription`, restore
the previous release's Compose files/configuration and image tag, and start those
services with `up --no-build`. This works when the previous release expects the
same Alembic head. If head changed, keep dispatch off and prefer a forward
correction. Restoring a coordinated DB/media backup is a separate, explicitly
authorized recovery procedure that can lose writes; reconcile any pending or
ambiguous sends before reopening. Do not downgrade schema or remove volumes as
part of a routine rollback.
