"""Add immutable to_location_name snapshot to transfers.

Revision ID: 0032_transfer_destination_snapshot
Revises: 0031_transfer_from_location
Create Date: 2026-12-29 10:15:00.000000

"""
from alembic import op
import sqlalchemy as sa


revision = "0032_transfer_destination_snapshot"
down_revision = "0031_transfer_from_location"
branch_labels = None
depends_on = None


def upgrade() -> None:
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    existing_tables = set(inspector.get_table_names())

    if "transfers" in existing_tables:
        tr_cols = {c["name"] for c in inspector.get_columns("transfers")}
        with op.batch_alter_table("transfers") as batch_op:
            if "to_location_name" not in tr_cols:
                batch_op.add_column(sa.Column("to_location_name", sa.String(100), nullable=True))

        from app.migrations import reconcile_legacy_transfers
        reconcile_legacy_transfers(conn)


def downgrade() -> None:
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    existing_tables = set(inspector.get_table_names())

    if "transfers" in existing_tables:
        tr_cols = {c["name"] for c in inspector.get_columns("transfers")}
        with op.batch_alter_table("transfers") as batch_op:
            if "to_location_name" in tr_cols:
                batch_op.drop_column("to_location_name")
