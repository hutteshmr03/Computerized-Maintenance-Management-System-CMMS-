"""Add revoked_defaults JSON column to custom_roles so Admin edits persist.

Revision ID: 0020_custom_role_revoked_defaults
Revises: 0019_asset_details_privilege
Create Date: 2026-12-21 15:00:00.000000

"""
from alembic import op
import sqlalchemy as sa


revision = "0020_custom_role_revoked_defaults"
down_revision = "0019_asset_details_privilege"
branch_labels = None
depends_on = None


def upgrade() -> None:
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    if "custom_roles" not in set(inspector.get_table_names()):
        return
    cols = {c["name"] for c in inspector.get_columns("custom_roles")}
    if "revoked_defaults" not in cols:
        op.add_column("custom_roles", sa.Column("revoked_defaults", sa.JSON(), nullable=True))
    conn.execute(sa.text("UPDATE custom_roles SET revoked_defaults = '[]' WHERE revoked_defaults IS NULL"))


def downgrade() -> None:
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    if "custom_roles" not in set(inspector.get_table_names()):
        return
    cols = {c["name"] for c in inspector.get_columns("custom_roles")}
    if "revoked_defaults" in cols:
        op.drop_column("custom_roles", "revoked_defaults")
