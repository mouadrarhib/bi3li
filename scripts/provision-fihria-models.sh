#!/bin/sh
set -eu

directory="${1:-.local/deploy-models}"
base=https://huggingface.co/fihriaLab/fihrIA-ASR-0.6B-GGUF/resolve/9214202587e33a5d26772567df96ab529b5e5343
mkdir -p "$directory"

provision() (
    file="$1"
    checksum="$2"
    cd "$directory"

    if [ -e "$file" ]; then
        printf '%s  %s\n' "$checksum" "$file" | sha256sum -c -
        exit
    fi

    partial="$(mktemp "./$file.part.XXXXXXXX")"
    trap 'rm -f -- "$partial"' EXIT
    curl --fail --silent --show-error --location --proto '=https' --retry 2 \
        "$base/$file" --output "$partial"
    printf '%s  %s\n' "$checksum" "$partial" | sha256sum -c -
    chmod 0444 "$partial"
    # Do not replace a file provisioned by another process.
    ln -- "$partial" "$file"
)

provision fihria-asr-0.6b-Q4_K_M.gguf 1d73087f5eb6089dd232dcd4e5678871ea1344529b462e76b9d206c1f38b2e8d
provision mmproj-fihria-asr-0.6b-BF16.gguf 2391de296c0ae41d578a3eb9f946e81c245ea52043d9edbb0cb1075e5095ef35
