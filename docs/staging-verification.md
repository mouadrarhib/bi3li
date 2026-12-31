# Milestone 12.2 — Local staging verification

**Passed locally.** Final run: `bi3li-smoke-c3aef218` on December 31, 2026.
Scope: Linux x86-64 (Intel i7-8550U), Docker 29.10.1 and Compose 5.8.1, a new
project-scoped PostgreSQL 18.7 volume, two synthetic operator accounts and the
publisher's 3.11-second ASR sample. The Meta fixture served HTTPS only on an
internal Docker network. DeepSeek and WhatsApp dispatch stayed disabled.

- **Backend unit suite:** 1,250 passed. The outbound guard test used mocked
  transport and verified that disabled outbound never attempts a provider POST
  while read-only requests remain available.
- **Images and configuration:** the backend, frontend/proxy, PostgreSQL and
  ASR images built with pinned inputs. The frontend build ran its TypeScript
  check; frontend lint also passed. Both Compose configurations and Caddy's
  public certificate configuration validated locally; no public certificate
  was requested. Only web ports were published, on loopback.
- **Database:** the isolated staging database migrated from empty to
  `9bb3e6e417a1`; Alembic found no new upgrade operations. The separate, existing
  loopback database was checked read-only, remained at `9bb3e6e417a1`, and
  still reports 12 legacy tables plus the existing constraint and index drift.
- **HTTPS and application:** HTTP redirected to HTTPS, Pilotage used SPA
  fallback, a built asset loaded, and unknown API routes stayed API errors.
  Both operators enrolled MFA over HTTPS. An authenticated WebSocket received
  inbox, transcription and commercial notification events. The API runtime
  role could neither create schema objects nor update `alembic_version`.
- **Media, workers and recovery:** the handshake succeeded and unsigned
  webhooks were rejected. Two signed synthetic voice events downloaded through
  the existing media worker; both produced completed local transcripts.
  The second job was queued with the transcription worker stopped and drained
  after all containers were recreated on retained volumes. Attachment access
  was owner-scoped, and the API and worker saw the same hard-linked inode.
  The session, original media and one commercial reminder survived recreation;
  replaying the second webhook left exactly two inbox messages and one
  reminder. The staging manual send returned `503` without creating an outbox
  record.
- **Early failures:** the first container run exposed restrictive permissions
  inherited from the checkout for Alembic files. The image now normalizes read
  permissions. Two subsequent runs exposed overlap with an existing Docker
  subnet and a collision between a dynamically allocated API IP and Caddy's
  fixed IP. The proxy network now uses a configurable separate subnet and fixed
  addresses for both containers.

## Measured resources

- **Fresh startup:** **40.98 s** from launching the fresh database to all
  services healthy, including the one-off migration and metadata check.
  **25.42 s** to recreate the full stack and reach healthy with volumes
  retained. Timings exclude image builds and model provisioning.
- **ASR:** peak cgroup memory **1.56 GiB** and cumulative CPU **6.61 core-seconds**
  from first startup through the first completed voice note, including model
  loading. This does not measure sustained throughput or transcription quality.
- **Persistent disk:** PostgreSQL **65 MiB**, private media **56 KiB**, model
  files **688 MiB** (`du -sh`). Docker reported image sizes of **744 MB** for
  API/transcription (one shared image), **648 MB** for PostgreSQL,
  **251 MB** for ASR and **94.6 MB** for web, before accounting for layer sharing.

`docker stats --no-stream` after the recovery checks:

| Container | CPU | RAM |
|---|---:|---:|
| API | 0.42% | 94.73 MiB |
| PostgreSQL | 15.14% | 40.82 MiB |
| ASR | 0.00% | 1.556 GiB |
| Transcription worker | 0.01% | 66.41 MiB |
| Web | 0.00% | 13.26 MiB |
| Test-only Meta fixture | 0.02% | 13.71 MiB |

The CPU percentages are a short snapshot, where 100% is one core. RAM totaled
about **1.78 GiB** in that sample. These measurements are for a fixture with
two messages and one reminder; they do not establish VPS capacity.

Reproduce with the [synthetic smoke test](deployment.md#repeatable-synthetic-smoke-test).
The test covered graceful shutdown and recreation with a queued job. It did
not test abrupt host loss, backup restoration, public ACME issuance, live AI
or observed WhatsApp delivery.
