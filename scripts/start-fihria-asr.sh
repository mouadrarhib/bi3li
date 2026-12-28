#!/usr/bin/env bash
set -euo pipefail

repo_root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
asr_dir="$repo_root/.local/fihria-asr"
model_dir="${FIHRIA_MODEL_DIR:-$asr_dir/model}"
server="${LLAMA_SERVER:-$asr_dir/server/llama-server}"
if [[ -z "${LLAMA_SERVER:-}" && ! -x "$server" ]]; then
    server=llama-server
fi

if ! command -v "$server" >/dev/null; then
    printf 'llama-server not found. Set LLAMA_SERVER or see the local fihrIA-ASR setup in README.md.\n' >&2
    exit 1
fi

if ! version=$("$server" --version 2>&1); then
    printf 'Could not run %s --version:\n%s\n' "$server" "$version" >&2
    exit 1
fi

# llama.cpp reports either "version: 9199 (...)" or "... (build 13171, ...)".
build_pattern='(version:[[:blank:]]+|\(build[[:blank:]]+)([0-9]+)([[:space:],]|$)'
if ! [[ "$version" =~ $build_pattern ]] || (( BASH_REMATCH[2] < 9199 )); then
    printf 'llama-server build 9199 or newer is required. Reported version:\n%s\n' "$version" >&2
    exit 1
fi

model="$model_dir/fihria-asr-0.6b-Q4_K_M.gguf"
projector="$model_dir/mmproj-fihria-asr-0.6b-BF16.gguf"
for file in "$model" "$projector"; do
    if [[ ! -f "$file" || ! -r "$file" || ! -s "$file" ]]; then
        printf 'Missing or unreadable model file: %s\nSet FIHRIA_MODEL_DIR or see README.md.\n' "$file" >&2
        exit 1
    fi
done

printf 'Starting fihrIA-ASR at http://127.0.0.1:8090 (PID %s)\n' "$$"
exec "$server" \
    --model "$model" --mmproj "$projector" \
    --device none --gpu-layers 0 --no-mmproj-offload \
    --jinja --ctx-size 8192 --parallel 1 \
    --cache-type-k f16 --cache-type-v f16 --batch-size 2048 --ubatch-size 512 \
    --temp 0 --n-predict 512 \
    --host 127.0.0.1 --port 8090 --no-webui --no-slots
