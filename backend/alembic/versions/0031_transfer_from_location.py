"""Add immutable from_location_id and from_location_name to transfers.

Revision ID: 0031_transfer_from_location
Revises: 0030_sop_contributors
Create Date: 2026-12-28 18:45:00.000000

"""
from alembic import op
import sqlalchemy as sa


revision = "0031_transfer_from_location"
down_revision = "0030_sop_contributors"
branch_labels = None
depends_on = None


def upgrade() -> None:
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    existing_tables = set(inspector.get_table_names())

    if "transfers" in existing_tables:
        tr_cols = {c["name"] for c in inspector.get_columns("transfers")}
        with op.batch_alter_table("transfers") as batch_op:
            if "from_location_id" not in tr_cols:
                batch_op.add_column(sa.Column("from_location_id", sa.Integer(), nullable=True))
                batch_op.create_foreign_key(
                    "fk_transfers_from_location_id_locations",
                    "locations",
                    ["from_location_id"],
                    ["id"],
                )
            if "from_location_name" not in tr_cols:
                batch_op.add_column(sa.Column("from_location_name", sa.String(100), nullable=True))

        from app.migrations import reconcile_legacy_transfers
        reconcile_legacy_transfers(conn)


def downgrade() -> None:
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    existing_tables = set(inspector.get_table_names())

    if "transfers" in existing_tables:
        tr_cols = {c["name"] for c in inspector.get_columns("transfers")}
        fk_names = {fk.get("name") for fk in inspector.get_foreign_keys("transfers") if fk.get("name")}
        with op.batch_alter_table("transfers") as batch_op:
            if "fk_transfers_from_location_id_locations" in fk_names:
                batch_op.drop_constraint("fk_transfers_from_location_id_locations", type_="foreignkey")
            if "from_location_name" in tr_cols:
                batch_op.drop_column("from_location_name")
            if "from_location_id" in tr_cols:
                batch_op.drop_column("from_location_id")
