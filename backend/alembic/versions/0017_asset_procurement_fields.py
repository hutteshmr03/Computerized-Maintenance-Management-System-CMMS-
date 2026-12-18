"""Add procurement fields (purchase_date, purchased_from, purchase_cost) and widen utility_type on assets.

Revision ID: 0017_asset_procurement_fields
Revises: 0016_pm_sop_part11_esig
Create Date: 2026-12-18 13:35:00.000000

"""
from alembic import op
import sqlalchemy as sa


revision = "0017_asset_procurement_fields"
down_revision = "0016_pm_sop_part11_esig"
branch_labels = None
depends_on = None


def upgrade() -> None:
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    existing_tables = set(inspector.get_table_names())

    if "assets" in existing_tables:
        cols = {c["name"] for c in inspector.get_columns("assets")}
        with op.batch_alter_table("assets") as batch:
            if "purchase_date" not in cols:
                batch.add_column(sa.Column("purchase_date", sa.Date(), nullable=True))
            if "purchased_from" not in cols:
                batch.add_column(sa.Column("purchased_from", sa.String(length=140), server_default="", nullable=False))
            if "purchase_cost" not in cols:
                batch.add_column(sa.Column("purchase_cost", sa.Float(), server_default="0", nullable=False))
        if conn.dialect.name != "sqlite":
            with op.batch_alter_table("assets") as batch:
                batch.alter_column("utility_type", type_=sa.String(length=60), existing_type=sa.String(length=30), existing_nullable=True)


def downgrade() -> None:
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    existing_tables = set(inspector.get_table_names())

    if "assets" in existing_tables:
        cols = {c["name"] for c in inspector.get_columns("assets")}
        with op.batch_alter_table("assets") as batch:
            for col in ("purchase_cost", "purchased_from", "purchase_date"):
                if col in cols:
                    batch.drop_column(col)
