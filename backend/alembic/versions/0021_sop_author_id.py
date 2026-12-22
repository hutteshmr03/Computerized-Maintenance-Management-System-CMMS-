"""Add author_id column to sop_documents for SOP self-approval separation of duties.

Revision ID: 0021_sop_author_id
Revises: 0020_role_revoked_defaults
Create Date: 2026-12-22 11:10:00.000000

"""
from alembic import op
import sqlalchemy as sa


revision = "0021_sop_author_id"
down_revision = "0020_role_revoked_defaults"
branch_labels = None
depends_on = None


def upgrade() -> None:
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    if "sop_documents" not in set(inspector.get_table_names()):
        return
    cols = {c["name"] for c in inspector.get_columns("sop_documents")}
    if "author_id" not in cols:
        op.add_column("sop_documents", sa.Column("author_id", sa.Integer(), nullable=True))


def downgrade() -> None:
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    if "sop_documents" not in set(inspector.get_table_names()):
        return
    cols = {c["name"] for c in inspector.get_columns("sop_documents")}
    if "author_id" in cols:
        op.drop_column("sop_documents", "author_id")
