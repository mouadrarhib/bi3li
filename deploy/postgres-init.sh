#!/bin/sh
set -eu

export BI3LI_APP_PASSWORD="$(cat /run/secrets/BI3LI_DB_PASSWORD)"
export BI3LI_MIGRATION_PASSWORD="$(cat /run/secrets/BI3LI_MIGRATION_PASSWORD)"
: "${BI3LI_APP_PASSWORD:?Application database password must not be empty}"
: "${BI3LI_MIGRATION_PASSWORD:?Migration database password must not be empty}"

psql --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" --set ON_ERROR_STOP=1 <<'SQL'
\getenv app_password BI3LI_APP_PASSWORD
\getenv migration_password BI3LI_MIGRATION_PASSWORD

BEGIN;
CREATE ROLE bi3li_app LOGIN PASSWORD :'app_password';
CREATE ROLE bi3li_migrator LOGIN PASSWORD :'migration_password';
REVOKE CONNECT, TEMPORARY ON DATABASE bi3li FROM PUBLIC;
GRANT CONNECT ON DATABASE bi3li TO bi3li_app, bi3li_migrator;
GRANT USAGE, CREATE ON SCHEMA public TO bi3li_migrator;
GRANT USAGE ON SCHEMA public TO bi3li_app;
ALTER DEFAULT PRIVILEGES FOR ROLE bi3li_migrator IN SCHEMA public
    GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO bi3li_app;
ALTER DEFAULT PRIVILEGES FOR ROLE bi3li_migrator IN SCHEMA public
    GRANT USAGE, SELECT ON SEQUENCES TO bi3li_app;
COMMIT;
SQL
