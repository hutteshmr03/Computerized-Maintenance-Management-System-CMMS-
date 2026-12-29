"""Add nullable organization_id to custom_roles for per-tenant custom role scoping.

Revision ID: 0033_custom_role_org_id
Revises: 0032_transfer_dest_snapshot
Create Date: 2026-12-29 15:35:00.000000

"""
from alembic import op
import sqlalchemy as sa


revision = "0033_custom_role_org_id"
down_revision = "0032_transfer_dest_snapshot"
branch_labels = None
depends_on = None


def upgrade() -> None:
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    existing_tables = set(inspector.get_table_names())

    if "custom_roles" in existing_tables:
        cols = {c["name"] for c in inspector.get_columns("custom_roles")}
        idxs = {i["name"] for i in inspector.get_indexes("custom_roles") if i.get("name")}
        with op.batch_alter_table("custom_roles") as batch_op:
            if "organization_id" not in cols:
                batch_op.add_column(sa.Column("organization_id", sa.Integer(), nullable=True))
            if "ix_custom_roles_organization_id" not in idxs:
                batch_op.create_index("ix_custom_roles_organization_id", ["organization_id"], unique=False)


def downgrade() -> None:
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    existing_tables = set(inspector.get_table_names())

    if "custom_roles" in existing_tables:
        cols = {c["name"] for c in inspector.get_columns("custom_roles")}
        idxs = {i["name"] for i in inspector.get_indexes("custom_roles") if i.get("name")}
        with op.batch_alter_table("custom_roles") as batch_op:
            if "ix_custom_roles_organization_id" in idxs:
                batch_op.drop_index("ix_custom_roles_organization_id")
            if "organization_id" in cols:
                batch_op.drop_column("organization_id")
