"""PM engine enhancements, SOP revision snapshots, 21 CFR Part 11 e-signatures,
IoT alert deduplication columns, and per-tenant unique constraints for sensor_code and sop_code.

Revision ID: 0016_pm_sop_part11_esig
Revises: 0015_observability_indexes
Create Date: 2026-12-11 11:30:00.000000

"""
from alembic import op
import sqlalchemy as sa


revision = "0016_pm_sop_part11_esig"
down_revision = "0015_observability_indexes"
branch_labels = None
depends_on = None


def _replace_global_unique_with_org_unique(
    conn,
    inspector,
    dialect: str,
    tbl_name: str,
    target_col: str,
    uq_name: str,
) -> None:
    """Drop single-column UNIQUE on `target_col` and enforce UNIQUE (organization_id, target_col)."""
    conn.execute(sa.text(f"UPDATE {tbl_name} SET organization_id = 1 WHERE organization_id IS NULL"))

    meta = sa.MetaData()
    tbl_obj = sa.Table(tbl_name, meta, autoload_with=conn)
    for c in list(tbl_obj.constraints):
        if isinstance(c, sa.UniqueConstraint) and [col.name for col in c.columns] == [target_col]:
            tbl_obj.constraints.discard(c)
    for ix in list(tbl_obj.indexes):
        if ix.unique and [col.name for col in ix.columns] == [target_col]:
            tbl_obj.indexes.discard(ix)

    has_composite = any(
        isinstance(c, sa.UniqueConstraint) and [col.name for col in c.columns] == ["organization_id", target_col]
        for c in tbl_obj.constraints
    )

    if dialect == "sqlite":
        with op.batch_alter_table(tbl_name, copy_from=tbl_obj, recreate="always") as batch:
            if not has_composite:
                batch.create_unique_constraint(uq_name, ["organization_id", target_col])
    else:
        for uc in inspector.get_unique_constraints(tbl_name):
            if uc.get("column_names") == [target_col] and uc.get("name"):
                op.drop_constraint(uc["name"], tbl_name, type_="unique")
        for ix in inspector.get_indexes(tbl_name):
            if ix.get("unique") and ix.get("column_names") == [target_col] and ix.get("name"):
                op.drop_index(ix["name"], table_name=tbl_name)
        if not has_composite:
            op.create_unique_constraint(uq_name, tbl_name, ["organization_id", target_col])


def upgrade() -> None:
    conn = op.get_bind()
    dialect = conn.dialect.name
    inspector = sa.inspect(conn)
    existing_tables = set(inspector.get_table_names())

    if "maintenance_plans" in existing_tables:
        mp_cols = {c["name"] for c in inspector.get_columns("maintenance_plans")}
        with op.batch_alter_table("maintenance_plans") as batch:
            if "condition_cooldown_hours" not in mp_cols:
                batch.add_column(sa.Column("condition_cooldown_hours", sa.Integer(), server_default="24", nullable=False))
            if "last_triggered_at" not in mp_cols:
                batch.add_column(sa.Column("last_triggered_at", sa.DateTime(), nullable=True))
            if "trigger_seq" not in mp_cols:
                batch.add_column(sa.Column("trigger_seq", sa.Integer(), server_default="0", nullable=False))
            if "requires_approval" not in mp_cols:
                batch.add_column(
                    sa.Column(
                        "requires_approval",
                        sa.Boolean(),
                        server_default=sa.text("false" if dialect == "postgresql" else "0"),
                        nullable=False,
                    )
                )

    if "security_settings" in existing_tables:
        ss_cols = {c["name"] for c in inspector.get_columns("security_settings")}
        if "require_part11_esig" not in ss_cols:
            with op.batch_alter_table("security_settings") as batch:
                batch.add_column(
                    sa.Column(
                        "require_part11_esig",
                        sa.Boolean(),
                        server_default=sa.text("true" if dialect == "postgresql" else "1"),
                        nullable=False,
                    )
                )

    if "sensor_alerts" in existing_tables:
        sa_cols = {c["name"] for c in inspector.get_columns("sensor_alerts")}
        with op.batch_alter_table("sensor_alerts") as batch:
            if "occurrence_count" not in sa_cols:
                batch.add_column(sa.Column("occurrence_count", sa.Integer(), server_default="1", nullable=False))
            if "last_seen_at" not in sa_cols:
                batch.add_column(sa.Column("last_seen_at", sa.DateTime(), nullable=True))
        conn.execute(sa.text("UPDATE sensor_alerts SET occurrence_count = 1 WHERE occurrence_count IS NULL"))
        conn.execute(sa.text("UPDATE sensor_alerts SET last_seen_at = created_at WHERE last_seen_at IS NULL"))

    if "iot_sensors" in existing_tables:
        _replace_global_unique_with_org_unique(
            conn, inspector, dialect, "iot_sensors", "sensor_code", "uq_iot_sensors_org_code"
        )

    if "sop_documents" in existing_tables:
        _replace_global_unique_with_org_unique(
            conn, inspector, dialect, "sop_documents", "sop_code", "uq_sop_documents_org_code"
        )

    if "work_order_sequences" not in existing_tables:
        op.create_table(
            "work_order_sequences",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("organization_id", sa.Integer(), sa.ForeignKey("organizations.id"), nullable=False, server_default="1"),
            sa.Column("year", sa.Integer(), nullable=False),
            sa.Column("last_number", sa.Integer(), nullable=False, server_default="0"),
            sa.UniqueConstraint("organization_id", "year", name="uq_wo_seq_org_year"),
        )
        op.create_index("ix_work_order_sequences_organization_id", "work_order_sequences", ["organization_id"])

    if "sop_versions" not in existing_tables:
        op.create_table(
            "sop_versions",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("organization_id", sa.Integer(), sa.ForeignKey("organizations.id"), nullable=False, server_default="1"),
            sa.Column("sop_id", sa.Integer(), sa.ForeignKey("sop_documents.id", ondelete="CASCADE"), nullable=False),
            sa.Column("version", sa.String(20), nullable=False),
            sa.Column("title", sa.String(180), nullable=False),
            sa.Column("category", sa.String(60), nullable=False, server_default="Maintenance"),
            sa.Column("purpose", sa.Text(), nullable=False, server_default=""),
            sa.Column("safety_precautions", sa.Text(), nullable=False, server_default=""),
            sa.Column("procedure_steps", sa.JSON(), nullable=False),
            sa.Column("status", sa.String(20), nullable=False, server_default="draft"),
            sa.Column("author_name", sa.String(100), nullable=False, server_default="Maintenance Engineer"),
            sa.Column("approved_by", sa.String(100), nullable=False, server_default=""),
            sa.Column("approved_at", sa.DateTime(), nullable=True),
            sa.Column("change_notes", sa.String(240), nullable=False, server_default=""),
            sa.Column("created_at", sa.DateTime(), nullable=False),
        )
        op.create_index("ix_sop_versions_org_sop", "sop_versions", ["organization_id", "sop_id"])

    if "electronic_signatures" not in existing_tables:
        op.create_table(
            "electronic_signatures",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("organization_id", sa.Integer(), sa.ForeignKey("organizations.id"), nullable=False, server_default="1"),
            sa.Column("entity_type", sa.String(40), nullable=False),
            sa.Column("entity_id", sa.Integer(), nullable=False),
            sa.Column("action", sa.String(40), nullable=False),
            sa.Column("meaning", sa.String(160), nullable=False),
            sa.Column("signer_user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
            sa.Column("signer_name", sa.String(120), nullable=False),
            sa.Column("signer_email", sa.String(120), nullable=False),
            sa.Column("signer_role", sa.String(50), nullable=False),
            sa.Column("auth_method", sa.String(30), nullable=False, server_default="password"),
            sa.Column("signature_hash", sa.String(64), nullable=False),
            sa.Column("notes", sa.String(240), nullable=False, server_default=""),
            sa.Column("signed_at", sa.DateTime(), nullable=False),
        )
        op.create_index("ix_esig_org_entity", "electronic_signatures", ["organization_id", "entity_type", "entity_id"])
        op.create_index("ix_esig_signed_at", "electronic_signatures", ["signed_at"])

    if dialect == "postgresql":
        for tbl in ("work_order_sequences", "sop_versions", "electronic_signatures"):
            conn.execute(sa.text(f'ALTER TABLE "{tbl}" ENABLE ROW LEVEL SECURITY'))
            conn.execute(sa.text(f'DROP POLICY IF EXISTS tenant_isolation_policy ON "{tbl}"'))
            conn.execute(
                sa.text(
                    f"""
                    CREATE POLICY tenant_isolation_policy ON "{tbl}"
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
    if conn.dialect.name == "postgresql":
        for tbl in ("electronic_signatures", "sop_versions", "work_order_sequences"):
            conn.execute(sa.text(f'DROP POLICY IF EXISTS tenant_isolation_policy ON "{tbl}"'))
    for tbl in ("electronic_signatures", "sop_versions", "work_order_sequences"):
        op.drop_table(tbl)
    with op.batch_alter_table("sensor_alerts") as batch:
        batch.drop_column("last_seen_at")
        batch.drop_column("occurrence_count")
    with op.batch_alter_table("security_settings") as batch:
        batch.drop_column("require_part11_esig")
    with op.batch_alter_table("maintenance_plans") as batch:
        batch.drop_column("requires_approval")
        batch.drop_column("trigger_seq")
        batch.drop_column("last_triggered_at")
        batch.drop_column("condition_cooldown_hours")
