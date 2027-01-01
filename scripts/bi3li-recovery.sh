#!/bin/bash
set -euo pipefail
umask 077
cd "$(dirname "$0")/.."

: "${BI3LI_BACKUP_REPOSITORY:?Set an absolute private repository path}"
: "${BI3LI_BACKUP_KEY_FILE:?Set an absolute backup passphrase file path}"
: "${COMPOSE_PROJECT_NAME:?Select the Compose project explicitly}"
: "${BI3LI_CONFIG_ENV:?Set the source deployment env file}"
[[ "$BI3LI_BACKUP_REPOSITORY" = /* && "$BI3LI_BACKUP_KEY_FILE" = /* ]]
[[ -s "$BI3LI_BACKUP_KEY_FILE" ]]
repo=$BI3LI_BACKUP_REPOSITORY
[[ "$(realpath "$BI3LI_BACKUP_KEY_FILE")" != "$(realpath -m "$repo")/"* ]]
make_compose() { docker compose --env-file "$BI3LI_CONFIG_ENV" "$@"; }
db() { make_compose exec -T --user postgres db "$@"; }
sql() { db psql -X -qAt -U postgres -d bi3li -v ON_ERROR_STOP=1 -c "$1"; }
utility() { make_compose run --rm --no-deps -T ops python -m app.operations.cli "$@"; }
gpg=(gpg --no-options --batch --yes --quiet --pinentry-mode loopback --no-symkey-cache
     --passphrase-file "$BI3LI_BACKUP_KEY_FILE")

prepare() {
    mkdir -p "$repo/sets" "$repo/wal"
    chmod 0700 "$repo"
    # The database has access only to the WAL subdirectory. The host reads encrypted WAL.
    make_compose run --rm --no-deps -T --user root --entrypoint install db \
        -d -m 0755 -o postgres -g postgres /backup/wal
}

encrypt() {
    "${gpg[@]}" --cipher-algo AES256 --compress-algo zlib --symmetric --output "$1"
    sync "$1"
}

check_archive() {
    local at
    at=$(sql "SELECT floor(extract(epoch FROM last_archived_time))::bigint FROM pg_stat_archiver
              WHERE last_failed_time IS NULL OR last_archived_time >= last_failed_time")
    [[ "$at" =~ ^[0-9]+$ ]] || return 1
    utility mark-backup wal-archive --at "$at"
}

backup() {
    local id point wal pending
    [[ "$(sql 'SHOW archive_mode')" == on && "$(sql 'SELECT pg_is_in_recovery()')" == f ]]
    : "${BI3LI_CONFIG_SECRETS:?Set the directory of deployment secrets, excluding the backup key}"
    id=$(date -u +%Y%m%dT%H%M%SZ)
    point="bi3li_$id"
    pending="$repo/sets/.$id.incomplete"
    mkdir -- "$pending"
    local -a running=()
    local service
    for service in web api transcription; do
        if [[ -n "$(make_compose ps -q --status running "$service")" ]]; then
            running+=("$service")
        fi
    done

    # No plaintext base backup is written to the repository. WAL is kept separately.
    db pg_basebackup -U postgres --no-password --checkpoint=fast --format=tar \
        --wal-method=none --no-manifest --pgdata=- | encrypt "$pending/base.tar.gpg"

    # Freeze all Bi3Li writers while media and the named database point are paired.
    resume() {
        if ((${#running[@]})); then
            make_compose up -d --no-build --no-deps "${running[@]}"
        fi
    }
    trap resume EXIT
    make_compose stop web api transcription
    make_compose run --rm --no-deps -T --entrypoint tar ops -C /var/lib/bi3li/media \
        --exclude='./.partial-*' --exclude='./.asr-slot-*' --exclude='./.quota-lock' -cf - . \
        | encrypt "$pending/media.tar.gpg"
    wal=$(sql "SELECT pg_walfile_name(pg_create_restore_point('$point'))")
    sql "SELECT pg_switch_wal()" >/dev/null
    local -a config_secrets=(db_admin db_app db_migrate mfa meta_access meta_app meta_verify)
    if [[ -f "$BI3LI_CONFIG_SECRETS/deepseek_key" ]]; then
        config_secrets+=(deepseek_key)
    fi
    tar -cf - -C "$(dirname "$BI3LI_CONFIG_ENV")" "$(basename "$BI3LI_CONFIG_ENV")" \
        -C "$BI3LI_CONFIG_SECRETS" "${config_secrets[@]}" \
        | encrypt "$pending/config.tar.gpg"
    resume
    trap - EXIT

    # The set is published only after the checkpoint record is independently archived.
    for ((attempt=0; attempt<60; attempt++)); do
        [[ ! -s "$repo/wal/$wal.gpg" ]] || break
        sleep 1
    done
    [[ -s "$repo/wal/$wal.gpg" ]]
    (cd "$pending"; sha256sum base.tar.gpg media.tar.gpg config.tar.gpg) \
        | encrypt "$pending/manifest.gpg"
    [[ ! -e "$repo/sets/$id" ]]
    mv -- "$pending" "$repo/sets/$id"
    sync -f "$repo"
    for marker in base-backup media-backup config-backup; do
        utility mark-backup "$marker"
    done
    check_archive
    printf 'Completed backup set %s (restore point %s)\n' "$id" "$point"
}

restore() {
    local id=$1 target=${2:-} setting set running
    [[ "${BI3LI_CONFIRM_ISOLATED:-}" == YES && "$id" =~ ^[0-9]{8}T[0-9]{6}Z$ ]]
    running=$(make_compose ps -q --status running)
    [[ -z "$running" ]]
    set="$repo/sets/$id"
    "${gpg[@]}" --decrypt "$set/manifest.gpg" | (cd "$set"; sha256sum --quiet --strict --check -)
    # Refuse a public overlay or an archive-writing database.
    make_compose config --format json | python3 -c '
import json, sys
d = json.load(sys.stdin)
s = d["services"]
if not (
    s["api"]["environment"]["META_OUTBOUND_ENABLED"] == "false"
    and all(d["networks"][name].get("internal") for name in s["api"]["networks"])
    and "archive_mode=off" in s["db"]["command"]
    and any(v["target"] == "/backup/wal" and v.get("read_only") for v in s["db"]["volumes"])
    and all(p.get("host_ip") in ("127.0.0.1", "::1") for p in s["web"]["ports"])
):
    raise SystemExit("Refusing restoration without private networks, loopback HTTPS and dispatch disabled.")
'
    if [[ -n "$target" ]]; then
        [[ "$target" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(\.[0-9]{1,6})?Z$ ]]
        target=${target/T/ }
        setting="recovery_target_time = '${target%Z}+00'"
    else
        setting="recovery_target_name = 'bi3li_$id'"
    fi
    # GPG authenticates the stream; the isolated volumes are never started after a failed pipeline.
    "${gpg[@]}" --decrypt "$set/base.tar.gpg" | \
        make_compose run --rm --no-deps -T --user root --entrypoint bash db -ec '
            test -z "$(ls -A /var/lib/postgresql)"
            install -d -m 0700 "$PGDATA"
            tar --no-same-owner -xf - -C "$PGDATA"
            # A backup of a previously promoted cluster can still carry old recovery settings.
            sed -i -E "/^[[:space:]]*(restore_command|recovery_target(_[a-z_]+)?)[[:space:]]*=/d" \
                "$PGDATA/postgresql.auto.conf"
            printf "\n%s\n" \
                "restore_command = '\''bi3li-wal restore \"%f\" \"%p\"'\''" \
                "$1" "recovery_target_action = '\''promote'\''" >> "$PGDATA/postgresql.auto.conf"
            touch "$PGDATA/recovery.signal"
            chown -R postgres:postgres /var/lib/postgresql
        ' recovery "$setting"
    "${gpg[@]}" --decrypt "$set/media.tar.gpg" | \
        make_compose run --rm --no-deps -T --entrypoint sh ops -ec '
            cd /var/lib/bi3li/media
            test -z "$(ls -A .)"
            tar --no-same-owner -xf -
        '
    if ! make_compose up -d --no-build --wait --wait-timeout 180 db; then
        make_compose logs --tail 40 db >&2
        return 1
    fi
    for ((attempt=0; attempt<180; attempt++)); do
        [[ "$(sql 'SELECT pg_is_in_recovery()' 2>/dev/null || true)" != f ]] || break
        sleep 1
    done
    [[ "$(sql 'SELECT pg_is_in_recovery()')" == f ]]
    make_compose run --rm --no-deps -T migrate
    utility hold-after-restore --confirm-isolated
    # Hold and auth revocation are durable before any recovery-mode API starts.
    printf 'Database replay completed. Reconcile recorded deletions and audit media before starting the API.\n'
}

case "${1:-}" in
    prepare) prepare ;;
    backup|mirror|restore)
        exec 9>"$repo/.operation-lock"
        flock -n 9
        case "$1" in
            backup) backup ;;
            mirror)
                : "${BI3LI_BACKUP_REMOTE:?Set an authorized rsync destination}"
                remote=${BI3LI_BACKUP_REMOTE%/}
                rsync -a --protect-args --delay-updates --exclude='.*' -- "$repo/wal" "$remote/"
                rsync -a --protect-args --delay-updates --exclude='.*' --exclude=manifest.gpg -- \
                    "$repo/sets" "$remote/"
                rsync -a --protect-args --delay-updates --exclude='.*' --include='*/' \
                    --include=manifest.gpg --exclude='*' -- "$repo/sets" "$remote/"
                ;;
            restore) restore "${2:?Pass a completed backup set ID}" "${3:-}" ;;
        esac
        ;;
    check)
        healthy=0
        if ! check_archive; then
            printf 'WAL archiving probe failed.\n' >&2
            healthy=1
        fi
        disk_metrics() {
            awk 'END {sub(/%$/, "", $5); if ($4 !~ /^[0-9]+$/ || $5 !~ /^[0-9]+$/) exit 1;
                      printf "%s %.0f\n", $5, $4 * 1024}'
        }
        if db_disk=$(db sh -c 'df -Pk "$PGDATA"' | disk_metrics) \
            && backup_disk=$(df -Pk "$repo" | disk_metrics); then
            read -r db_used db_available <<< "$db_disk"
            read -r backup_used backup_available <<< "$backup_disk"
            utility mark-storage "$db_used" "$backup_used" --database-available-bytes "$db_available" \
                --backup-available-bytes "$backup_available" || healthy=1
        else
            printf 'Filesystem probe failed.\n' >&2
            healthy=1
        fi
        if [[ -n "${BI3LI_HEALTH_ORIGIN:-}" ]]; then
            curl_args=(--fail --silent --show-error --max-time 5 --proto '=https')
            if [[ -n "${BI3LI_HEALTH_CA_FILE:-}" ]]; then
                curl_args+=(--cacert "$BI3LI_HEALTH_CA_FILE")
            fi
            for path in health health/db; do
                curl "${curl_args[@]}" -o /dev/null "$BI3LI_HEALTH_ORIGIN/api/v1/$path" || healthy=1
            done
        fi
        utility check || healthy=1
        exit "$healthy"
        ;;
    audit-media) utility audit-media ;;
    *) printf 'Usage: bash scripts/bi3li-recovery.sh prepare|backup|mirror|check|audit-media|restore SET [UTC_TIMESTAMP]\n' >&2; exit 2 ;;
esac
