"""Add requires_calibration boolean column to assets.

Revision ID: 0018_asset_requires_calibration
Revises: 0017_asset_procurement_fields
Create Date: 2026-12-18 13:50:00.000000

"""
from alembic import op
import sqlalchemy as sa


revision = "0018_asset_requires_calibration"
down_revision = "0017_asset_procurement_fields"
branch_labels = None
depends_on = None


def upgrade() -> None:
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    existing_tables = set(inspector.get_table_names())

    if "assets" in existing_tables:
        cols = {c["name"] for c in inspector.get_columns("assets")}
        if "requires_calibration" not in cols:
            with op.batch_alter_table("assets") as batch:
                batch.add_column(sa.Column("requires_calibration", sa.Boolean(), server_default=sa.true(), nullable=False))


def downgrade() -> None:
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    existing_tables = set(inspector.get_table_names())

    if "assets" in existing_tables:
        cols = {c["name"] for c in inspector.get_columns("assets")}
        if "requires_calibration" in cols:
            with op.batch_alter_table("assets") as batch:
                batch.drop_column("requires_calibration")
