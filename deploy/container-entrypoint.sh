#!/bin/sh
set -eu

# Compose mounts file-backed secrets; do not place their values in Compose environment metadata.
for name in BI3LI_DB_PASSWORD BI3LI_AUTH_MFA_ENCRYPTION_KEY \
    META_ACCESS_TOKEN META_APP_SECRET META_VERIFY_TOKEN DEEPSEEK_API_KEY
do
    if [ -r "/run/secrets/$name" ]; then
        export "$name=$(cat "/run/secrets/$name")"
    fi
done
: "${BI3LI_DB_PASSWORD:?Database password secret is missing or empty}"

case "$1" in
    api)
        : "${BI3LI_AUTH_MFA_ENCRYPTION_KEY:?MFA key secret is missing or empty}"
        python -m app.core.production
        python -m alembic current --check-heads
        test -w "$BI3LI_MEDIA_ROOT"
        exec python -m uvicorn app.main:app --host 0.0.0.0 --port 8000 \
            --workers 1 --proxy-headers --no-access-log --log-level warning --ws-max-size 65536 \
            --timeout-graceful-shutdown 100
        ;;
    transcription)
        python -m alembic current --check-heads
        test -w "$BI3LI_MEDIA_ROOT"
        exec python -m app.transcription.worker
        ;;
    *)
        exec "$@"
        ;;
esac
