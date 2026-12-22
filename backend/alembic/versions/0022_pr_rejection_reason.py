"""Add rejection_reason column to purchase_requests.

Revision ID: 0022_pr_rejection_reason
Revises: 0021_sop_author_id
Create Date: 2026-12-22 12:20:00.000000

"""
from alembic import op
import sqlalchemy as sa


revision = "0022_pr_rejection_reason"
down_revision = "0021_sop_author_id"
branch_labels = None
depends_on = None


def upgrade() -> None:
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    if "purchase_requests" not in set(inspector.get_table_names()):
        return
    cols = {c["name"] for c in inspector.get_columns("purchase_requests")}
    if "rejection_reason" not in cols:
        op.add_column("purchase_requests", sa.Column("rejection_reason", sa.String(300), nullable=True, server_default=""))


def downgrade() -> None:
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    if "purchase_requests" not in set(inspector.get_table_names()):
        return
    cols = {c["name"] for c in inspector.get_columns("purchase_requests")}
    if "rejection_reason" in cols:
        op.drop_column("purchase_requests", "rejection_reason")
