"""Add sop_contributors table (with PostgreSQL RLS) to track all SOP/revision editors.

Revision ID: 0030_sop_contributors
Revises: 0029_sop_editor_content_rev
Create Date: 2026-12-28 17:00:00.000000

"""
from alembic import op
import sqlalchemy as sa


revision = "0030_sop_contributors"
down_revision = "0029_sop_editor_content_rev"
branch_labels = None
depends_on = None


def upgrade() -> None:
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    existing_tables = set(inspector.get_table_names())

    if "sop_contributors" not in existing_tables:
        op.create_table(
            "sop_contributors",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("organization_id", sa.Integer(), sa.ForeignKey("organizations.id"), nullable=False, server_default="1"),
            sa.Column("sop_id", sa.Integer(), sa.ForeignKey("sop_documents.id", ondelete="CASCADE"), nullable=True),
            sa.Column("revision_id", sa.Integer(), sa.ForeignKey("sop_revisions.id", ondelete="CASCADE"), nullable=True),
            sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
            sa.Column("first_edited_at", sa.DateTime(), nullable=True),
        )
        op.create_index("ix_sop_contributors_organization_id", "sop_contributors", ["organization_id"])
        op.create_index("ix_sop_contributors_sop_id", "sop_contributors", ["sop_id"])
        op.create_index("ix_sop_contributors_revision_id", "sop_contributors", ["revision_id"])
        op.create_index("ix_sop_contributors_user_id", "sop_contributors", ["user_id"])
        op.create_index("ix_sop_contributors_org_sop", "sop_contributors", ["organization_id", "sop_id"])

    conn.execute(
        sa.text(
            "CREATE UNIQUE INDEX IF NOT EXISTS uq_sop_contributors_sop_user "
            "ON sop_contributors (sop_id, user_id) WHERE sop_id IS NOT NULL AND revision_id IS NULL"
        )
    )
    conn.execute(
        sa.text(
            "CREATE UNIQUE INDEX IF NOT EXISTS uq_sop_contributors_rev_user "
            "ON sop_contributors (revision_id, user_id) WHERE revision_id IS NOT NULL"
        )
    )

    if conn.dialect.name == "postgresql":
        conn.execute(sa.text('ALTER TABLE "sop_contributors" ENABLE ROW LEVEL SECURITY'))
        conn.execute(sa.text('DROP POLICY IF EXISTS tenant_isolation_policy ON "sop_contributors"'))
        conn.execute(
            sa.text(
                """
                CREATE POLICY tenant_isolation_policy ON "sop_contributors"
                USING (
                    organization_id = NULLIF(current_setting('app.current_org', true), '')::int
                    OR current_setting('app.is_admin', true) = 'true'
                )
                WITH CHECK (
                    organization_id = NULLIF(current_setting('app.current_org', true), '')::int
                    OR current_setting('app.is_admin', true) = 'true'
                )
                """
            )
        )


def downgrade() -> None:
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    existing_tables = set(inspector.get_table_names())

    if "sop_contributors" in existing_tables:
        if conn.dialect.name == "postgresql":
            conn.execute(sa.text('DROP POLICY IF EXISTS tenant_isolation_policy ON "sop_contributors"'))
            conn.execute(sa.text('ALTER TABLE "sop_contributors" DISABLE ROW LEVEL SECURITY'))
        conn.execute(sa.text("DROP INDEX IF EXISTS uq_sop_contributors_rev_user"))
        conn.execute(sa.text("DROP INDEX IF EXISTS uq_sop_contributors_sop_user"))
        op.drop_table("sop_contributors")
