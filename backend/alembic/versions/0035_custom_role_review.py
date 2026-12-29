"""Add is_global, review_required, and review_notes to custom_roles and mark built-ins global.

Revision ID: 0035_custom_role_review
Revises: 0034_sop_legacy_review
Create Date: 2026-12-29 16:50:00.000000

"""
from alembic import op
import sqlalchemy as sa


revision = "0035_custom_role_review"
down_revision = "0034_sop_legacy_review"
branch_labels = None
depends_on = None

_BUILTIN_ROLE_NAMES = (
    "admin",
    "super_admin",
    "plant_head",
    "maintenance_manager",
    "maintenance_engineer",
    "technician",
    "store_manager",
    "production_manager",
    "purchase_manager",
    "quality_manager",
    "auditor",
    "contractor",
)


def upgrade() -> None:
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    existing_tables = set(inspector.get_table_names())

    if "custom_roles" in existing_tables:
        cols = {c["name"] for c in inspector.get_columns("custom_roles")}
        with op.batch_alter_table("custom_roles") as batch_op:
            if "is_global" not in cols:
                batch_op.add_column(
                    sa.Column(
                        "is_global",
                        sa.Boolean(),
                        nullable=False,
                        server_default=sa.false(),
                    )
                )
            if "review_required" not in cols:
                batch_op.add_column(
                    sa.Column(
                        "review_required",
                        sa.Boolean(),
                        nullable=False,
                        server_default=sa.false(),
                    )
                )
            if "review_notes" not in cols:
                batch_op.add_column(
                    sa.Column(
                        "review_notes",
                        sa.String(300),
                        nullable=False,
                        server_default="",
                    )
                )

        # Explicitly mark built-in roles global without assigning org ownership to custom roles.
        names_sql = ", ".join(f"'{n}'" for n in _BUILTIN_ROLE_NAMES)
        conn.exec_driver_sql(
            f"UPDATE custom_roles SET is_global = TRUE, organization_id = NULL WHERE name IN ({names_sql})"
            if conn.dialect.name == "postgresql"
            else f"UPDATE custom_roles SET is_global = 1, organization_id = NULL WHERE name IN ({names_sql})"
        )


def downgrade() -> None:
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    existing_tables = set(inspector.get_table_names())

    if "custom_roles" in existing_tables:
        cols = {c["name"] for c in inspector.get_columns("custom_roles")}
        with op.batch_alter_table("custom_roles") as batch_op:
            if "review_notes" in cols:
                batch_op.drop_column("review_notes")
            if "review_required" in cols:
                batch_op.drop_column("review_required")
            if "is_global" in cols:
                batch_op.drop_column("is_global")
