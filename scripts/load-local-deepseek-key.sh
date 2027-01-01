#!/usr/bin/env bash
set -euo pipefail
umask 077
cd "$(dirname "$0")/.."

set -a
source "${1:-.private/local-pilot/recovery.env}"
set +a
[[ "$COMPOSE_PROJECT_NAME" == bi3li-local-pilot ]]
[[ ":$COMPOSE_FILE:" == *:compose.local-commercial.yaml:* ]]
dc() { docker compose --env-file "$BI3LI_CONFIG_ENV" "$@"; }

enabled=$(dc exec -T --user postgres db psql -XqAt -U postgres -d bi3li -v ON_ERROR_STOP=1 \
    -c 'SELECT enabled FROM ai_policy WHERE id = 1')
if [[ "$enabled" != f ]]; then
    printf 'Pause AI processing in Administration before loading a key.\n' >&2
    exit 1
fi

secret_dir=$(realpath "$BI3LI_CONFIG_SECRETS")
[[ -d "$secret_dir" && "$(stat -c %a "$secret_dir")" == 700 ]]
secret_file="$secret_dir/deepseek_key"
[[ ! -L "$secret_file" ]]
if ! git check-ignore -q "$secret_file" && [[ "$secret_file" == "$PWD/"* ]]; then
    printf 'The DeepSeek secret must be outside the repository or Git-ignored.\n' >&2
    exit 1
fi

IFS= read -r -s -p 'Paste your DeepSeek API key: ' api_key </dev/tty
printf '\n' >&2
if ! LC_ALL=C grep -qEx '[!-~]+' <<< "$api_key"; then
    unset api_key
    printf 'The key must be nonempty printable ASCII without spaces.\n' >&2
    exit 1
fi
staged_key=$(mktemp "$secret_dir/.deepseek-key.XXXXXX")
printf '%s' "$api_key" > "$staged_key"
unset api_key
# The container reads this through a file mount; the host directory remains private.
chmod 0444 "$staged_key"
mv -T -- "$staged_key" "$secret_file"
dc up -d --no-build --no-deps --force-recreate --wait --wait-timeout 120 api
printf 'Key loaded. AI processing remains off until you enable it in Administration.\n'
