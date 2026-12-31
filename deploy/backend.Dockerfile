FROM mwader/static-ffmpeg:8.0.1@sha256:252705ff88532fa338e7065c21792756552f8fe7c212f84bc503d3c340689594 AS media
FROM python:3.12-slim-bookworm@sha256:632b142d1919e68b62ff253ce73cec78dc0ea7ae7809f096f50e36311ac3d0b2

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /opt/bi3li/backend

COPY --from=media /ffmpeg /ffprobe /usr/local/bin/
COPY deploy/requirements.lock /tmp/requirements.lock
RUN pip install --no-cache-dir --only-binary=:all: --require-hashes -r /tmp/requirements.lock \
    && rm /tmp/requirements.lock \
    && groupadd --gid 10001 bi3li \
    && useradd --uid 10001 --gid 10001 --no-create-home bi3li \
    && install -d -m 0700 -o bi3li -g bi3li /var/lib/bi3li/media /var/lib/bi3li/operations

COPY backend/pyproject.toml backend/alembic.ini ./
COPY backend/app ./app
COPY backend/migrations ./migrations
COPY docs/ai/sales-playbook.md docs/ai/conversation-examples.md ../docs/ai/
COPY deploy/migrate.py deploy/check-transcription.py ../deploy/
COPY --chmod=755 deploy/container-entrypoint.sh /usr/local/bin/bi3li-entrypoint
RUN chmod -R a+rX /opt/bi3li \
    && pip install --no-cache-dir --no-build-isolation --no-deps . \
    && pip check

USER 10001:10001
EXPOSE 8000
ENTRYPOINT ["bi3li-entrypoint"]
CMD ["api"]
