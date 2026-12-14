#!/bin/sh
# Create/update the dedicated non-superuser role for PostgreSQL RLS enforcement.
# Superusers and roles with BYPASSRLS automatically bypass Row-Level Security.
set -eu

if [ -z "${CMMS_APP_DB_PASSWORD:-}" ]; then
    echo "ERROR: CMMS_APP_DB_PASSWORD environment variable is required." >&2
    exit 1
fi

psql -v ON_ERROR_STOP=1 --username "${POSTGRES_USER:-cmms_owner}" --dbname "${POSTGRES_DB:-sumant_cmms}" \
    -v app_pw="$CMMS_APP_DB_PASSWORD" <<'EOSQL'
SELECT CASE
    WHEN EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'cmms_app')
        THEN format('ALTER ROLE cmms_app WITH LOGIN PASSWORD %L NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS', :'app_pw')
    ELSE format('CREATE ROLE cmms_app LOGIN PASSWORD %L NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS', :'app_pw')
END \gexec

GRANT USAGE ON SCHEMA public TO cmms_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO cmms_app;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO cmms_app;
ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO cmms_app;
ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT USAGE, SELECT ON SEQUENCES TO cmms_app;
EOSQL
