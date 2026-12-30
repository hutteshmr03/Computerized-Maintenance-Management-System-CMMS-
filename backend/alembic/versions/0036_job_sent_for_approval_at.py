"""Add sent_for_approval_at timestamp column to jobs.

Revision ID: 0036_job_sent_for_approval_at
Revises: 0035_custom_role_review
Create Date: 2026-12-30 10:35:00.000000

"""
from alembic import op
import sqlalchemy as sa


revision = "0036_job_sent_for_approval_at"
down_revision = "0035_custom_role_review"
branch_labels = None
depends_on = None


def upgrade() -> None:
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    existing_tables = set(inspector.get_table_names())

    if "jobs" in existing_tables:
        cols = {c["name"] for c in inspector.get_columns("jobs")}
        if "sent_for_approval_at" not in cols:
            with op.batch_alter_table("jobs") as batch_op:
                batch_op.add_column(sa.Column("sent_for_approval_at", sa.DateTime(), nullable=True))


def downgrade() -> None:
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    existing_tables = set(inspector.get_table_names())

    if "jobs" in existing_tables:
        cols = {c["name"] for c in inspector.get_columns("jobs")}
        if "sent_for_approval_at" in cols:
            with op.batch_alter_table("jobs") as batch_op:
                batch_op.drop_column("sent_for_approval_at")
