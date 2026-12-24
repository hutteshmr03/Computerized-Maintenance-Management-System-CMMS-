"""Add report_schedules table for recurring scheduled report emails.

Revision ID: 0024_report_schedules
Revises: 0023_sop_rejection_reason
Create Date: 2026-12-24 11:30:00.000000

"""
from alembic import op
import sqlalchemy as sa


revision = "0024_report_schedules"
down_revision = "0023_sop_rejection_reason"
branch_labels = None
depends_on = None


def upgrade() -> None:
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    if "report_schedules" not in set(inspector.get_table_names()):
        op.create_table(
            "report_schedules",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("organization_id", sa.Integer(), sa.ForeignKey("organizations.id"), nullable=False, server_default="1"),
            sa.Column("recipient_email", sa.String(160), nullable=False),
            sa.Column("frequency", sa.String(20), nullable=False, server_default="weekly"),
            sa.Column("report_type", sa.String(40), nullable=False, server_default="breakdown"),
            sa.Column("created_by", sa.Integer(), nullable=True),
            sa.Column("last_sent_at", sa.DateTime(), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=True),
        )
        op.create_index("ix_report_schedules_organization_id", "report_schedules", ["organization_id"])


def downgrade() -> None:
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    if "report_schedules" in set(inspector.get_table_names()):
        op.drop_table("report_schedules")
