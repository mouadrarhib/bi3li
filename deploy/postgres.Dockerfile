FROM postgres:18-bookworm@sha256:d010eedf02d9fddccef1645e12d6ea4154b2b412606e130bc2149740613fcbc0
COPY --chmod=755 deploy/postgres-init.sh /docker-entrypoint-initdb.d/10-bi3li.sh
COPY --chmod=755 deploy/wal-archive.sh /usr/local/bin/bi3li-wal
