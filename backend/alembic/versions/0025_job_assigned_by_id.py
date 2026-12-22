"""Add assigned_by_id column to jobs for assigner approval separation of duties.

Revision ID: 0025_job_assigned_by_id
Revises: 0024_report_schedules
Create Date: 2026-12-22 16:30:00.000000

"""
from alembic import op
import sqlalchemy as sa


revision = "0025_job_assigned_by_id"
down_revision = "0024_report_schedules"
branch_labels = None
depends_on = None


def upgrade() -> None:
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    if "jobs" not in set(inspector.get_table_names()):
        return
    cols = {c["name"] for c in inspector.get_columns("jobs")}
    if "assigned_by_id" not in cols:
        op.add_column("jobs", sa.Column("assigned_by_id", sa.Integer(), nullable=True))


def downgrade() -> None:
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    if "jobs" not in set(inspector.get_table_names()):
        return
    cols = {c["name"] for c in inspector.get_columns("jobs")}
    if "assigned_by_id" in cols:
        op.drop_column("jobs", "assigned_by_id")
