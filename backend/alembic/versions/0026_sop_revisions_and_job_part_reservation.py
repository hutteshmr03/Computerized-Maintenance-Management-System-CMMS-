"""Add sop_revisions table (with PostgreSQL RLS) and job_parts reservation provenance columns.

Revision ID: 0026_sop_rev_job_part_res
Revises: 0025_job_assigned_by_id
Create Date: 2026-12-28 12:30:00.000000

"""
from alembic import op
import sqlalchemy as sa


revision = "0026_sop_rev_job_part_res"
down_revision = "0025_job_assigned_by_id"
branch_labels = None
depends_on = None


def upgrade() -> None:
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    existing_tables = set(inspector.get_table_names())

    if "sop_revisions" not in existing_tables:
        op.create_table(
            "sop_revisions",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("organization_id", sa.Integer(), sa.ForeignKey("organizations.id"), nullable=False, server_default="1"),
            sa.Column("sop_id", sa.Integer(), sa.ForeignKey("sop_documents.id", ondelete="CASCADE"), nullable=False),
            sa.Column("version", sa.String(20), nullable=False),
            sa.Column("title", sa.String(180), nullable=False),
            sa.Column("category", sa.String(60), nullable=False, server_default="Maintenance"),
            sa.Column("asset_id", sa.Integer(), sa.ForeignKey("assets.id"), nullable=True),
            sa.Column("purpose", sa.Text(), nullable=False, server_default=""),
            sa.Column("safety_precautions", sa.Text(), nullable=False, server_default=""),
            sa.Column("procedure_steps", sa.JSON(), nullable=False, server_default="[]"),
            sa.Column("status", sa.String(20), nullable=False, server_default="draft"),
            sa.Column("author_id", sa.Integer(), nullable=True),
            sa.Column("author_name", sa.String(100), nullable=False, server_default="Maintenance Engineer"),
            sa.Column("rejected_by", sa.String(100), nullable=False, server_default=""),
            sa.Column("rejection_reason", sa.String(300), nullable=False, server_default=""),
            sa.Column("review_due_date", sa.Date(), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=True),
            sa.Column("updated_at", sa.DateTime(), nullable=True),
        )
        op.create_index("ix_sop_revisions_organization_id", "sop_revisions", ["organization_id"])
        op.create_index("ix_sop_revisions_sop_id", "sop_revisions", ["sop_id"])
        op.create_index("ix_sop_revisions_org_sop", "sop_revisions", ["organization_id", "sop_id"])

    conn.execute(
        sa.text(
            "CREATE UNIQUE INDEX IF NOT EXISTS uq_sop_revisions_active_draft "
            "ON sop_revisions (sop_id) WHERE status = 'draft'"
        )
    )

    if conn.dialect.name == "postgresql":
        conn.execute(sa.text('ALTER TABLE "sop_revisions" ENABLE ROW LEVEL SECURITY'))
        conn.execute(sa.text('DROP POLICY IF EXISTS tenant_isolation_policy ON "sop_revisions"'))
        conn.execute(
            sa.text(
                """
                CREATE POLICY tenant_isolation_policy ON "sop_revisions"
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

    if "job_parts" in existing_tables:
        cols = {c["name"] for c in inspector.get_columns("job_parts")}
        added_reservation_cols = False
        if "reserved_stock_id" not in cols:
            op.add_column("job_parts", sa.Column("reserved_stock_id", sa.Integer(), nullable=True))
        if "reserved_qty" not in cols:
            op.add_column("job_parts", sa.Column("reserved_qty", sa.Integer(), nullable=False, server_default="0"))
        if "is_stock_reserved" not in cols:
            op.add_column("job_parts", sa.Column("is_stock_reserved", sa.Boolean(), nullable=False, server_default=sa.false()))
            added_reservation_cols = True
        if "reservation_source" not in cols:
            op.add_column(
                "job_parts",
                sa.Column("reservation_source", sa.String(30), nullable=False, server_default="legacy_pending"),
            )
            added_reservation_cols = True

        if added_reservation_cols:
            from app.migrations import reconcile_legacy_job_parts

            reconcile_legacy_job_parts(conn)
            if conn.dialect.name == "postgresql":
                op.alter_column("job_parts", "reservation_source", server_default="bom_recommended")


def downgrade() -> None:
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    existing_tables = set(inspector.get_table_names())

    if "job_parts" in existing_tables:
        cols = {c["name"] for c in inspector.get_columns("job_parts")}
        for col in ("reservation_source", "is_stock_reserved", "reserved_qty", "reserved_stock_id"):
            if col in cols:
                op.drop_column("job_parts", col)

    if "sop_revisions" in existing_tables:
        if conn.dialect.name == "postgresql":
            conn.execute(sa.text('DROP POLICY IF EXISTS tenant_isolation_policy ON "sop_revisions"'))
            conn.execute(sa.text('ALTER TABLE "sop_revisions" DISABLE ROW LEVEL SECURITY'))
        conn.execute(sa.text("DROP INDEX IF EXISTS uq_sop_revisions_active_draft"))
        op.drop_table("sop_revisions")
