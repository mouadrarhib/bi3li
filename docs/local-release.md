# Local Docker release workflow

1. **Develop and test.** Keep local development separate from the Docker
   pilot. Run the affected tests and the required release gates. Save test
   inventories, results, timings and any limitations in a private release
   evidence directory. Keep secrets, customer data and raw provider records
   out of Git.
2. **Commit and tag.** Review the diff, commit the verified changes, and create
   a local version tag on that commit. Build from a clean checkout at the tag.
3. **Prepare and build.** Use the pilot's existing private recovery environment
   and Compose project. Save the old commit, image IDs, settings, volume names
   and Alembic revision. Compare available bytes with the retained images,
   build/cache growth, actual data sizes and anticipated migration work.
   The 25 GiB recommendation and 15% warning are advisory. Do not prune or
   remove volumes to make space.

   ```bash
   set -a
   source /path/to/private/recovery.env
   set +a
   dc() { docker compose --env-file "$BI3LI_CONFIG_ENV" "$@"; }

   # Use the current pilot release for the coordinated encrypted backup.
   dc config --quiet
   bash scripts/bi3li-recovery.sh backup
   ```

   Verify the encrypted backup manifest and the archived restore-point WAL.
   Keep the backup key outside the repository and retain the previous images.
   Build the new application, web and ASR images before changing the saved
   pilot release. Keep PostgreSQL pinned.

   ```bash
   release=vX.Y.Z   # The local Git tag you reviewed
   BI3LI_RELEASE="$release" dc config --quiet
   BI3LI_RELEASE="$release" dc build api web asr
   ```

4. **Deploy locally.** Recheck free bytes after the build. In the maintenance
   window, stop the old API, web and transcription services, leaving PostgreSQL
   available. Set `BI3LI_RELEASE` in the existing private pilot configuration,
   retaining the same project, overlays, credentials and volumes. Apply and
   verify the migration before opening traffic:

   ```bash
   dc stop web api transcription
   # Set BI3LI_RELEASE to the new tag in the private env file.
   dc config --quiet
   dc run --rm --no-deps migrate
   dc run --rm --no-deps ops python -m alembic current --check-heads
   dc up -d --no-build --wait --wait-timeout 180
   ```

   Follow the [rollback procedure](deployment.md#4-operate-and-release)
   if startup or migration fails. A schema-changing release may require a
   forward correction or a separately authorized restore.
5. **Smoke-test.** Verify HTTPS, frontend login and MFA, authenticated WebSocket,
   API and DB health, ASR and the transcription worker, Client Fiche, resources,
   labels, Pilotage, the pending-conversations control and private Operations.
   Use synthetic data; do not enable AI or sending to test a disabled control.
   Record version, commit, Alembic head, health, free bytes and login URL.

## Commercial intake is a separate decision

A healthy local release does not authorize commercial intake. Keep intake,
DeepSeek and automatic sending off by default. The operator can explicitly
accept unverified encryption and independent recovery for the loopback-only
installation and use the [local commercial configuration](gowa-production-replies.md).
That exception does not clear recovery holds or change customer-data requirements.
Leave existing GoWA sessions paired and do not import history. For other
environments, verify encryption and independent recovery before enabling intake.
See [Operational recovery](operational-recovery.md).
