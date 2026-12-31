#!/bin/bash
set -euo pipefail
umask 077

action=$1
name=$2
file=$3
[[ "$name" =~ ^[0-9A-F]{24}(\.[0-9A-F]{8}\.backup|\.partial)?$ || "$name" =~ ^[0-9A-F]{8}\.history$ ]]
destination="/backup/wal/$name.gpg"
export GNUPGHOME=/var/run/postgresql/bi3li-archive-gpg
mkdir -p "$GNUPGHOME"
chmod 0700 "$GNUPGHOME"
gpg=(gpg --no-options --batch --yes --quiet --pinentry-mode loopback --no-symkey-cache
     --passphrase-file /run/secrets/backup_key)

case "$action" in
    archive)
        if [[ -f "$destination" ]]; then
            "${gpg[@]}" --decrypt "$destination" | cmp -s - "$file"
        else
            partial=$(mktemp /backup/wal/.partial.XXXXXXXX)
            trap 'rm -f -- "$partial"' EXIT
            "${gpg[@]}" --cipher-algo AES256 --compress-algo zlib --symmetric \
                --output "$partial" "$file"
            chmod 0644 "$partial" # Only encrypted bytes are readable by the backup operator.
            sync "$partial"
            ln -- "$partial" "$destination"
            sync -f /backup/wal
        fi
        ;;
    restore)
        [[ -f "$destination" ]]
        partial=$(mktemp "$file.tmp.XXXXXXXX")
        trap 'rm -f -- "$partial"' EXIT
        "${gpg[@]}" --decrypt --output "$partial" "$destination"
        mv -- "$partial" "$file"
        ;;
    *) exit 2 ;;
esac
