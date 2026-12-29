"""Add legacy_review_required and legacy_review_notes to SOP documents and revisions.

Revision ID: 0034_sop_legacy_review
Revises: 0033_custom_role_org_id
Create Date: 2026-12-29 16:40:00.000000

"""
from alembic import op
import sqlalchemy as sa


revision = "0034_sop_legacy_review"
down_revision = "0033_custom_role_org_id"
branch_labels = None
depends_on = None


def upgrade() -> None:
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    existing_tables = set(inspector.get_table_names())

    for table_name in ("sop_documents", "sop_revisions"):
        if table_name not in existing_tables:
            continue
        cols = {c["name"] for c in inspector.get_columns(table_name)}
        with op.batch_alter_table(table_name) as batch_op:
            if "legacy_review_required" not in cols:
                batch_op.add_column(
                    sa.Column(
                        "legacy_review_required",
                        sa.Boolean(),
                        nullable=False,
                        server_default=sa.false(),
                    )
                )
            if "legacy_review_notes" not in cols:
                batch_op.add_column(
                    sa.Column(
                        "legacy_review_notes",
                        sa.String(300),
                        nullable=False,
                        server_default="",
                    )
                )


def downgrade() -> None:
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    existing_tables = set(inspector.get_table_names())

    for table_name in ("sop_revisions", "sop_documents"):
        if table_name not in existing_tables:
            continue
        cols = {c["name"] for c in inspector.get_columns(table_name)}
        with op.batch_alter_table(table_name) as batch_op:
            if "legacy_review_notes" in cols:
                batch_op.drop_column("legacy_review_notes")
            if "legacy_review_required" in cols:
                batch_op.drop_column("legacy_review_required")
