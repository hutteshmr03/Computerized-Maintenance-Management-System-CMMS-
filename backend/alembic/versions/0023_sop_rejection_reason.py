"""Add rejected_by and rejection_reason columns to sop_documents.

Revision ID: 0023_sop_rejection_reason
Revises: 0022_pr_rejection_reason
Create Date: 2026-12-22 12:30:00.000000

"""
from alembic import op
import sqlalchemy as sa


revision = "0023_sop_rejection_reason"
down_revision = "0022_pr_rejection_reason"
branch_labels = None
depends_on = None


def upgrade() -> None:
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    if "sop_documents" not in set(inspector.get_table_names()):
        return
    cols = {c["name"] for c in inspector.get_columns("sop_documents")}
    if "rejected_by" not in cols:
        op.add_column("sop_documents", sa.Column("rejected_by", sa.String(100), nullable=True, server_default=""))
    if "rejection_reason" not in cols:
        op.add_column("sop_documents", sa.Column("rejection_reason", sa.String(300), nullable=True, server_default=""))


def downgrade() -> None:
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    if "sop_documents" not in set(inspector.get_table_names()):
        return
    cols = {c["name"] for c in inspector.get_columns("sop_documents")}
    if "rejection_reason" in cols:
        op.drop_column("sop_documents", "rejection_reason")
    if "rejected_by" in cols:
        op.drop_column("sop_documents", "rejected_by")
