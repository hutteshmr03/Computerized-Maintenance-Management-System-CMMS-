"""Add last_edited_by_id and content_rev to sop_documents and sop_revisions.

Revision ID: 0029_sop_editor_content_rev
Revises: 0028_jp_budget_charged_amount
Create Date: 2026-12-28 16:45:00.000000

"""
from alembic import op
import sqlalchemy as sa


revision = "0029_sop_editor_content_rev"
down_revision = "0028_jp_budget_charged_amount"
branch_labels = None
depends_on = None


def upgrade() -> None:
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    existing_tables = set(inspector.get_table_names())

    for tbl in ("sop_documents", "sop_revisions"):
        if tbl in existing_tables:
            cols = {c["name"] for c in inspector.get_columns(tbl)}
            with op.batch_alter_table(tbl) as batch_op:
                if "last_edited_by_id" not in cols:
                    batch_op.add_column(sa.Column("last_edited_by_id", sa.Integer(), nullable=True))
                if "content_rev" not in cols:
                    batch_op.add_column(
                        sa.Column("content_rev", sa.Integer(), nullable=False, server_default="1")
                    )


def downgrade() -> None:
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    existing_tables = set(inspector.get_table_names())

    for tbl in ("sop_revisions", "sop_documents"):
        if tbl in existing_tables:
            cols = {c["name"] for c in inspector.get_columns(tbl)}
            with op.batch_alter_table(tbl) as batch_op:
                if "content_rev" in cols:
                    batch_op.drop_column("content_rev")
                if "last_edited_by_id" in cols:
                    batch_op.drop_column("last_edited_by_id")
