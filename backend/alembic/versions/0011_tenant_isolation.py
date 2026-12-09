"""Enforce multi-tenant organization_id & site_id across all business tables with backfill.

Revision ID: 0011_tenant_isolation
Revises: 0010_document_sop
Create Date: 2026-12-09 11:25:00.000000

"""
from alembic import op
import sqlalchemy as sa


revision = "0011_tenant_isolation"
down_revision = "0010_document_sop"
branch_labels = None
depends_on = None


# (table_name, needs_org_col, needs_site_col)
TENANT_TABLES = [
    ("sites", False, False),
    ("cost_centres", True, False),
    ("locations", True, False),
    ("assets", False, False),
    ("asset_documents", True, True),
    ("sop_documents", True, True),
    ("vendors", True, False),
    ("contracts", True, True),
    ("maintenance_plans", True, True),
    ("condition_readings", True, True),
    ("iot_sensors", True, True),
    ("sensor_alerts", True, True),
    ("utility_meter_readings", True, True),
    ("location_history", True, True),
    ("transfers", True, True),
    ("warehouses", True, False),
    ("spare_parts", True, False),
    ("inventory_stock", True, True),
    ("inventory_transactions", True, True),
    ("bom_items", True, False),
    ("purchase_requests", True, True),
    ("jobs", True, True),
    ("work_order_checklists", True, False),
    ("work_order_loto", True, False),
    ("work_order_assignments", True, False),
    ("shifts", True, False),
    ("technician_profiles", True, True),
    ("job_parts", True, False),
    ("job_photos", True, False),
    ("audit_log", True, False),
    ("notifications", True, False),
    ("calibrations", True, True),
    ("maintenance_requests", False, False),
]


def _col_names(inspector, table_name: str) -> set[str]:
    return {c["name"] for c in inspector.get_columns(table_name)}


def _idx_names(inspector, table_name: str) -> set[str]:
    return {i["name"] for i in inspector.get_indexes(table_name) if i.get("name")}


def _has_org_fk(inspector, table_name: str) -> bool:
    return any(
        fk.get("referred_table") == "organizations" and fk.get("constrained_columns") == ["organization_id"]
        for fk in inspector.get_foreign_keys(table_name)
    )


def upgrade() -> None:
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    existing_tables = set(inspector.get_table_names())

    # 1. Add missing nullable organization_id / site_id columns first so backfill works cleanly
    for tbl, _, _ in TENANT_TABLES + [("users", False, False)]:
        if tbl not in existing_tables:
            continue
        cols = _col_names(inspector, tbl)
        add_org = "organization_id" not in cols
        add_site = tbl not in ("sites", "cost_centres", "locations", "vendors", "warehouses", "spare_parts", "bom_items",
                               "work_order_checklists", "work_order_loto", "work_order_assignments", "shifts",
                               "job_parts", "job_photos", "audit_log", "notifications") and "site_id" not in cols
        if add_org or add_site:
            with op.batch_alter_table(tbl, schema=None) as batch_op:
                if add_org:
                    batch_op.add_column(sa.Column("organization_id", sa.Integer(), nullable=True))
                if add_site:
                    batch_op.add_column(sa.Column("site_id", sa.Integer(), nullable=True))

    # 2. Parent-derived deterministic backfill
    default_org_sql = "COALESCE((SELECT MIN(id) FROM organizations), 1)"

    def run_backfill(tbl: str, sql: str):
        if tbl in existing_tables:
            conn.execute(sa.text(sql))

    run_backfill(
        "sites",
        f"UPDATE sites SET organization_id = {default_org_sql} WHERE organization_id IS NULL",
    )
    run_backfill(
        "locations",
        f"""
        UPDATE locations
        SET organization_id = COALESCE(
            (SELECT s.organization_id FROM sites s WHERE s.id = locations.site_id),
            {default_org_sql}
        )
        WHERE organization_id IS NULL
        """,
    )
    run_backfill(
        "assets",
        f"""
        UPDATE assets
        SET
            organization_id = COALESCE(
                organization_id,
                (SELECT s.organization_id FROM sites s WHERE s.id = assets.site_id),
                (SELECT l.organization_id FROM locations l WHERE l.id = assets.location_id),
                {default_org_sql}
            ),
            site_id = COALESCE(
                site_id,
                (SELECT l.site_id FROM locations l WHERE l.id = assets.location_id)
            )
        WHERE organization_id IS NULL OR site_id IS NULL
        """,
    )

    for tbl in (
        "jobs",
        "maintenance_plans",
        "calibrations",
        "condition_readings",
        "iot_sensors",
        "utility_meter_readings",
        "contracts",
        "asset_documents",
        "sop_documents",
        "location_history",
        "maintenance_requests",
    ):
        run_backfill(
            tbl,
            f"""
            UPDATE {tbl}
            SET
                organization_id = COALESCE(
                    organization_id,
                    (SELECT a.organization_id FROM assets a WHERE a.id = {tbl}.asset_id),
                    {default_org_sql}
                ),
                site_id = COALESCE(
                    site_id,
                    (SELECT a.site_id FROM assets a WHERE a.id = {tbl}.asset_id)
                )
            WHERE organization_id IS NULL
            """,
        )

    run_backfill(
        "bom_items",
        f"""
        UPDATE bom_items
        SET organization_id = COALESCE(
            (SELECT a.organization_id FROM assets a WHERE a.id = bom_items.asset_id),
            {default_org_sql}
        )
        WHERE organization_id IS NULL
        """,
    )
    run_backfill(
        "transfers",
        f"""
        UPDATE transfers
        SET
            organization_id = COALESCE(
                (SELECT a.organization_id FROM assets a WHERE a.id = transfers.asset_id),
                (SELECT u.organization_id FROM users u WHERE u.id = transfers.requested_by),
                {default_org_sql}
            ),
            site_id = COALESCE(
                site_id,
                (SELECT a.site_id FROM assets a WHERE a.id = transfers.asset_id)
            )
        WHERE organization_id IS NULL
        """,
    )
    run_backfill(
        "sensor_alerts",
        f"""
        UPDATE sensor_alerts
        SET
            organization_id = COALESCE(
                (SELECT a.organization_id FROM assets a WHERE a.id = sensor_alerts.asset_id),
                (SELECT s.organization_id FROM iot_sensors s WHERE s.id = sensor_alerts.sensor_id),
                {default_org_sql}
            ),
            site_id = COALESCE(
                site_id,
                (SELECT a.site_id FROM assets a WHERE a.id = sensor_alerts.asset_id)
            )
        WHERE organization_id IS NULL
        """,
    )
    for child_tbl in (
        "work_order_checklists",
        "work_order_loto",
        "work_order_assignments",
        "job_parts",
        "job_photos",
    ):
        run_backfill(
            child_tbl,
            f"""
            UPDATE {child_tbl}
            SET organization_id = COALESCE(
                (SELECT j.organization_id FROM jobs j WHERE j.id = {child_tbl}.job_id),
                {default_org_sql}
            )
            WHERE organization_id IS NULL
            """,
        )

    for site_tbl in ("shifts", "warehouses"):
        run_backfill(
            site_tbl,
            f"""
            UPDATE {site_tbl}
            SET organization_id = COALESCE(
                (SELECT s.organization_id FROM sites s WHERE s.id = {site_tbl}.site_id),
                {default_org_sql}
            )
            WHERE organization_id IS NULL
            """,
        )

    for wh_tbl in ("inventory_stock", "inventory_transactions"):
        run_backfill(
            wh_tbl,
            f"""
            UPDATE {wh_tbl}
            SET
                organization_id = COALESCE(
                    (SELECT w.organization_id FROM warehouses w WHERE w.id = {wh_tbl}.warehouse_id),
                    {default_org_sql}
                ),
                site_id = COALESCE(
                    site_id,
                    (SELECT w.site_id FROM warehouses w WHERE w.id = {wh_tbl}.warehouse_id)
                )
            WHERE organization_id IS NULL
            """,
        )

    run_backfill(
        "spare_parts",
        f"""
        UPDATE spare_parts
        SET organization_id = COALESCE(
            (
                SELECT w.organization_id
                FROM inventory_stock st
                JOIN warehouses w ON w.id = st.warehouse_id
                WHERE st.part_id = spare_parts.id
                LIMIT 1
            ),
            {default_org_sql}
        )
        WHERE organization_id IS NULL
        """,
    )
    run_backfill(
        "purchase_requests",
        f"""
        UPDATE purchase_requests
        SET
            organization_id = COALESCE(
                (SELECT u.organization_id FROM users u WHERE u.id = purchase_requests.requested_by),
                (SELECT p.organization_id FROM spare_parts p WHERE p.id = purchase_requests.part_id),
                {default_org_sql}
            ),
            site_id = COALESCE(
                site_id,
                (SELECT u.site_id FROM users u WHERE u.id = purchase_requests.requested_by)
            )
        WHERE organization_id IS NULL
        """,
    )
    run_backfill(
        "technician_profiles",
        f"""
        UPDATE technician_profiles
        SET
            organization_id = COALESCE(
                (SELECT u.organization_id FROM users u WHERE u.id = technician_profiles.user_id),
                {default_org_sql}
            ),
            site_id = COALESCE(
                site_id,
                (SELECT u.site_id FROM users u WHERE u.id = technician_profiles.user_id)
            )
        WHERE organization_id IS NULL
        """,
    )
    run_backfill(
        "notifications",
        f"""
        UPDATE notifications
        SET organization_id = COALESCE(
            (SELECT u.organization_id FROM users u WHERE u.id = notifications.user_id),
            {default_org_sql}
        )
        WHERE organization_id IS NULL
        """,
    )
    for flat_tbl in ("cost_centres", "vendors", "audit_log"):
        run_backfill(
            flat_tbl,
            f"UPDATE {flat_tbl} SET organization_id = {default_org_sql} WHERE organization_id IS NULL",
        )

    # 3. Enforce NOT NULL, FK to organizations.id, and index on all business tables
    inspector = sa.inspect(conn)
    for tbl, _, _ in TENANT_TABLES:
        if tbl not in existing_tables:
            continue
        idx_name = f"ix_{tbl}_organization_id"
        idxs = _idx_names(inspector, tbl)
        has_fk = _has_org_fk(inspector, tbl)
        with op.batch_alter_table(tbl, schema=None) as batch_op:
            batch_op.alter_column(
                "organization_id",
                existing_type=sa.Integer(),
                nullable=False,
                server_default=sa.text("1"),
            )
            if not has_fk:
                batch_op.create_foreign_key(f"fk_{tbl}_organization_id", "organizations", ["organization_id"], ["id"])
            if idx_name not in idxs:
                batch_op.create_index(idx_name, ["organization_id"], unique=False)


def downgrade() -> None:
    pass
