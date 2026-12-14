-- Create a dedicated non-superuser role for the CMMS application so PostgreSQL RLS policies are enforced.
-- Superusers and roles with BYPASSRLS automatically bypass Row-Level Security.
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'cmms_app') THEN
        CREATE ROLE cmms_app LOGIN PASSWORD 'change-me-app-role-password' NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS;
    END IF;
END
$$;

GRANT USAGE ON SCHEMA public TO cmms_app;
ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO cmms_app;
ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT USAGE, SELECT ON SEQUENCES TO cmms_app;
