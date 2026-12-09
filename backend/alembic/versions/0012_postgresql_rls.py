"""Enable PostgreSQL Row Level Security (RLS) policies on all tenant-scoped tables.

Revision ID: 0012_postgresql_rls
Revises: 0011_tenant_isolation
Create Date: 2026-12-09 11:26:00.000000

Note: On SQLite and MySQL/MariaDB this migration safely skips because PostgreSQL
RLS is specific to PostgreSQL. In PostgreSQL, application connections must use
a non-superuser DB role (since superusers and roles with BYPASSRLS bypass RLS).
"""
from alembic import op
import sqlalchemy as sa


revision = "0012_postgresql_rls"
down_revision = "0011_tenant_isolation"
branch_labels = None
depends_on = None


RLS_TABLES = [
    "sites",
    "cost_centres",
    "locations",
    "assets",
    "asset_documents",
    "sop_documents",
    "vendors",
    "contracts",
    "maintenance_plans",
    "condition_readings",
    "iot_sensors",
    "sensor_alerts",
    "utility_meter_readings",
    "location_history",
    "transfers",
    "warehouses",
    "spare_parts",
    "inventory_stock",
    "inventory_transactions",
    "bom_items",
    "purchase_requests",
    "jobs",
    "work_order_checklists",
    "work_order_loto",
    "work_order_assignments",
    "shifts",
    "technician_profiles",
    "job_parts",
    "job_photos",
    "audit_log",
    "notifications",
    "calibrations",
    "maintenance_requests",
]


def upgrade() -> None:
    conn = op.get_bind()
    if conn.dialect.name != "postgresql":
        # SQLite / MySQL do not support PostgreSQL RLS policies; skip cleanly.
        return

    existing_tables = set(sa.inspect(conn).get_table_names())
    for tbl in RLS_TABLES:
        if tbl not in existing_tables:
            continue
        conn.execute(sa.text(f'ALTER TABLE "{tbl}" ENABLE ROW LEVEL SECURITY'))
        conn.execute(sa.text(f'DROP POLICY IF EXISTS tenant_isolation_policy ON "{tbl}"'))
        conn.execute(
            sa.text(
                f"""
                CREATE POLICY tenant_isolation_policy ON "{tbl}"
                USING (
                    organization_id = NULLIF(current_setting('app.current_org', true), '')::int
                    OR current_setting('app.is_admin', true) = 'true'
                )
                WITH CHECK (
                    organization_id = NULLIF(current_setting('app.current_org', true), '')::int
                    OR current_setting('app.is_admin', true) = 'true'
                )
                """
            )
        )


def downgrade() -> None:
    conn = op.get_bind()
    if conn.dialect.name != "postgresql":
        return

    existing_tables = set(sa.inspect(conn).get_table_names())
    for tbl in RLS_TABLES:
        if tbl not in existing_tables:
            continue
        conn.execute(sa.text(f'DROP POLICY IF EXISTS tenant_isolation_policy ON "{tbl}"'))
        conn.execute(sa.text(f'ALTER TABLE "{tbl}" DISABLE ROW LEVEL SECURITY'))
