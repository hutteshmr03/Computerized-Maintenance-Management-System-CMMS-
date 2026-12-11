"""add composite query-performance indexes safely across SQLite and PostgreSQL

Revision ID: 0015_observability_indexes
Revises: 0014_session_password_policy
Create Date: 2026-12-11 10:35:00.000000

"""
from alembic import op
import sqlalchemy as sa


revision = "0015_observability_indexes"
down_revision = "0014_session_password_policy"
branch_labels = None
depends_on = None


# Composite indexes checked dynamically against actual table columns (audit_log lacks created_at;
# notifications uses 'read' rather than 'is_read', so nonexistent column tuples are skipped safely).
COMPOSITE_INDEXES = [
    ("ix_jobs_org_status", "jobs", ("organization_id", "status")),
    ("ix_maintenance_requests_org_status", "maintenance_requests", ("organization_id", "status")),
    ("ix_jobs_org_created_at", "jobs", ("organization_id", "created_at")),
    ("ix_audit_log_org_created_at", "audit_log", ("organization_id", "created_at")),
    ("ix_notifications_org_created_at", "notifications", ("organization_id", "created_at")),
    ("ix_maintenance_requests_org_created_at", "maintenance_requests", ("organization_id", "created_at")),
    ("ix_assets_org_code", "assets", ("organization_id", "code")),
    ("ix_maintenance_plans_org_asset", "maintenance_plans", ("organization_id", "asset_id")),
    ("ix_notifications_user_is_read", "notifications", ("user_id", "is_read")),
]


def upgrade() -> None:
    conn = op.get_bind()
    if conn.dialect.name not in ("sqlite", "postgresql"):
        return
    inspector = sa.inspect(conn)
    existing_tables = set(inspector.get_table_names())

    for idx_name, tbl_name, cols in COMPOSITE_INDEXES:
        if tbl_name not in existing_tables:
            continue
        tbl_cols = {c["name"] for c in inspector.get_columns(tbl_name)}
        if not all(col in tbl_cols for col in cols):
            continue
        col_list = ", ".join(cols)
        conn.execute(sa.text(f"CREATE INDEX IF NOT EXISTS {idx_name} ON {tbl_name} ({col_list})"))


def downgrade() -> None:
    conn = op.get_bind()
    if conn.dialect.name not in ("sqlite", "postgresql"):
        return
    for idx_name, _tbl_name, _cols in reversed(COMPOSITE_INDEXES):
        conn.execute(sa.text(f"DROP INDEX IF EXISTS {idx_name}"))
