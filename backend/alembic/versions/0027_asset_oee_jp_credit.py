"""Add per-asset OEE performance/quality overrides and job_part return credit flag.

Revision ID: 0027_asset_oee_jp_credit
Revises: 0026_sop_rev_job_part_res
Create Date: 2026-12-28 15:40:00.000000

"""
from alembic import op
import sqlalchemy as sa


revision = "0027_asset_oee_jp_credit"
down_revision = "0026_sop_rev_job_part_res"
branch_labels = None
depends_on = None


def upgrade() -> None:
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    existing_tables = set(inspector.get_table_names())

    if "assets" in existing_tables:
        asset_cols = {c["name"] for c in inspector.get_columns("assets")}
        with op.batch_alter_table("assets") as batch_op:
            if "oee_performance_pct" not in asset_cols:
                batch_op.add_column(sa.Column("oee_performance_pct", sa.Float(), nullable=True))
            if "oee_quality_pct" not in asset_cols:
                batch_op.add_column(sa.Column("oee_quality_pct", sa.Float(), nullable=True))

    if "job_parts" in existing_tables:
        jp_cols = {c["name"] for c in inspector.get_columns("job_parts")}
        with op.batch_alter_table("job_parts") as batch_op:
            if "budget_credited_on_return" not in jp_cols:
                batch_op.add_column(
                    sa.Column(
                        "budget_credited_on_return",
                        sa.Boolean(),
                        nullable=False,
                        server_default=sa.false(),
                    )
                )


def downgrade() -> None:
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    existing_tables = set(inspector.get_table_names())

    if "job_parts" in existing_tables:
        jp_cols = {c["name"] for c in inspector.get_columns("job_parts")}
        with op.batch_alter_table("job_parts") as batch_op:
            if "budget_credited_on_return" in jp_cols:
                batch_op.drop_column("budget_credited_on_return")

    if "assets" in existing_tables:
        asset_cols = {c["name"] for c in inspector.get_columns("assets")}
        with op.batch_alter_table("assets") as batch_op:
            if "oee_quality_pct" in asset_cols:
                batch_op.drop_column("oee_quality_pct")
            if "oee_performance_pct" in asset_cols:
                batch_op.drop_column("oee_performance_pct")
