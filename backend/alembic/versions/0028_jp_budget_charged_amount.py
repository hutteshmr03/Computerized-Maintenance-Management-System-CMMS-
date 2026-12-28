"""Add budget_charged_amount to job_parts for return budget credit accuracy.

Revision ID: 0028_jp_budget_charged_amount
Revises: 0027_asset_oee_jp_credit
Create Date: 2026-12-28 16:20:00.000000

"""
from alembic import op
import sqlalchemy as sa


revision = "0028_jp_budget_charged_amount"
down_revision = "0027_asset_oee_jp_credit"
branch_labels = None
depends_on = None


def upgrade() -> None:
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    if "job_parts" in inspector.get_table_names():
        cols = {c["name"] for c in inspector.get_columns("job_parts")}
        if "budget_charged_amount" not in cols:
            with op.batch_alter_table("job_parts") as batch_op:
                batch_op.add_column(sa.Column("budget_charged_amount", sa.Float(), nullable=True))


def downgrade() -> None:
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    if "job_parts" in inspector.get_table_names():
        cols = {c["name"] for c in inspector.get_columns("job_parts")}
        if "budget_charged_amount" in cols:
            with op.batch_alter_table("job_parts") as batch_op:
                batch_op.drop_column("budget_charged_amount")
