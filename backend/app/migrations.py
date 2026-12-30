"""
Database Migration and Schema Synchronization Module.
Ensures zero-downtime, safe, idempotent migrations run on every startup
before any application models or superadmin initialization are accessed.
Supports SQLite, PostgreSQL, and MySQL/MariaDB (MilesWeb hosting ready).
"""
import logging
from pathlib import Path
from alembic.config import Config
from alembic import command
from sqlalchemy import inspect as sa_inspect, text as text_sql
from .db import get_migration_engine, get_migration_url

_logger = logging.getLogger("cmms.migrations")


def run_alembic_migrations():
    """Runs Alembic migrations programmatically to head."""
    try:
        backend_dir = Path(__file__).resolve().parent.parent
        ini_path = backend_dir / "alembic.ini"
        if ini_path.exists():
            alembic_cfg = Config(str(ini_path))
            alembic_cfg.set_main_option("script_location", str(backend_dir / "alembic"))
            alembic_cfg.set_main_option("sqlalchemy.url", get_migration_url())
            command.upgrade(alembic_cfg, "head")
            _logger.info("Alembic upgrade head executed successfully.")
    except Exception as e:
        _logger.warning("Note during alembic upgrade: %s", e)


def run_schema_self_heal():
    """
    Self-healing safety net using SQLAlchemy Inspector (SQLite, PostgreSQL, MySQL).
    Directly inspects existing tables and adds any newly introduced columns
    before any queries run, preserving all user, asset, and maintenance data.
    """
    mig_engine, should_dispose = get_migration_engine()
    try:
        _run_schema_self_heal_with_engine(mig_engine)
    finally:
        if should_dispose:
            mig_engine.dispose()


def _run_schema_self_heal_with_engine(target_engine):
    with target_engine.connect() as conn:
        inspector = sa_inspect(conn)
        existing_tables = set(inspector.get_table_names())
        dialect = conn.dialect.name  # 'sqlite', 'postgresql', 'mysql'

        json_type = "JSON" if dialect in ("sqlite", "postgresql", "mysql") else "TEXT"
        ts_type = "DATETIME" if dialect == "mysql" else "TIMESTAMP"
        bool_false_def = "BOOLEAN DEFAULT FALSE" if dialect == "postgresql" else "BOOLEAN DEFAULT 0"
        bool_true_def = "BOOLEAN DEFAULT TRUE" if dialect == "postgresql" else "BOOLEAN DEFAULT 1"

        def add_missing_columns(table_name: str, cols_spec: list[tuple[str, str]]):
            if table_name not in existing_tables:
                return
            existing_cols = {c["name"] for c in inspector.get_columns(table_name)}
            for col_name, col_def in cols_spec:
                if col_name not in existing_cols:
                    try:
                        conn.exec_driver_sql(f"ALTER TABLE {table_name} ADD COLUMN {col_name} {col_def}")
                        _logger.info("Added missing column %s.%s", table_name, col_name)
                    except Exception as ex:
                        _logger.warning("Notice adding %s.%s: %s", table_name, col_name, ex)

        add_missing_columns("users", [
            ("organization_id", "INTEGER"),
            ("site_id", "INTEGER"),
            ("username", "VARCHAR(60)"),
            ("full_name", "VARCHAR(120)"),
            ("locations", json_type),
            ("units", json_type),
            ("departments", json_type),
            ("contractor_company", "VARCHAR(120) DEFAULT ''"),
            ("phone", "VARCHAR(40) DEFAULT ''"),
            ("failed_logins", "INTEGER DEFAULT 0"),
            ("locked_until", ts_type),
            ("must_reset_password", bool_false_def),
            ("site_access_review_required", bool_false_def),
            ("last_activity_at", ts_type),
            ("password_changed_at", ts_type),
            ("created_at", ts_type),
        ])

        add_missing_columns("security_settings", [
            ("lockout_minutes", "INTEGER DEFAULT 30"),
            ("require_part11_esig", "BOOLEAN DEFAULT 1" if dialect != "postgresql" else "BOOLEAN DEFAULT TRUE"),
        ])

        add_missing_columns("custom_roles", [
            ("organization_id", "INTEGER"),
            ("revoked_defaults", json_type),
            ("is_global", bool_false_def),
            ("review_required", bool_false_def),
            ("review_notes", "VARCHAR(300) DEFAULT ''"),
        ])
        add_missing_columns("sop_documents", [
            ("author_id", "INTEGER"),
            ("last_edited_by_id", "INTEGER"),
            ("rejected_by", "VARCHAR(100) DEFAULT ''"),
            ("rejection_reason", "VARCHAR(300) DEFAULT ''"),
            ("content_rev", "INTEGER NOT NULL DEFAULT 1"),
            ("legacy_review_required", bool_false_def),
            ("legacy_review_notes", "VARCHAR(300) DEFAULT ''"),
        ])
        add_missing_columns("sop_revisions", [
            ("last_edited_by_id", "INTEGER"),
            ("content_rev", "INTEGER NOT NULL DEFAULT 1"),
            ("legacy_review_required", bool_false_def),
            ("legacy_review_notes", "VARCHAR(300) DEFAULT ''"),
        ])
        add_missing_columns("purchase_requests", [
            ("rejection_reason", "VARCHAR(300) DEFAULT ''"),
        ])
        if "custom_roles" in existing_tables:
            try:
                conn.exec_driver_sql("UPDATE custom_roles SET revoked_defaults = '[]' WHERE revoked_defaults IS NULL")
                builtin_names_sql = (
                    "'admin', 'super_admin', 'plant_head', 'maintenance_manager', 'maintenance_engineer', "
                    "'technician', 'store_manager', 'production_manager', 'purchase_manager', "
                    "'quality_manager', 'auditor', 'contractor'"
                )
                is_global_true = "TRUE" if dialect == "postgresql" else "1"
                conn.exec_driver_sql(
                    f"UPDATE custom_roles SET is_global = {is_global_true}, organization_id = NULL "
                    f"WHERE name IN ({builtin_names_sql})"
                )
            except Exception as ex:
                _logger.warning("Failed backfilling custom_roles defaults: %s", ex)

        if "users" in existing_tables:
            from .db import utcnow
            now_val = utcnow()
            try:
                conn.execute(
                    text_sql("UPDATE users SET last_activity_at = :now WHERE last_activity_at IS NULL"),
                    {"now": now_val},
                )
            except Exception as ex:
                _logger.warning("Failed backfilling users.last_activity_at: %s", ex)
            try:
                conn.execute(
                    text_sql("UPDATE users SET password_changed_at = :now WHERE password_changed_at IS NULL"),
                    {"now": now_val},
                )
            except Exception as ex:
                _logger.warning("Failed backfilling users.password_changed_at: %s", ex)
        if "security_settings" in existing_tables:
            try:
                conn.exec_driver_sql("UPDATE security_settings SET lockout_minutes = 30 WHERE lockout_minutes IS NULL")
            except Exception as ex:
                _logger.warning("Failed backfilling security_settings.lockout_minutes: %s", ex)
            try:
                conn.exec_driver_sql(
                    "UPDATE security_settings SET require_part11_esig = TRUE WHERE require_part11_esig IS NULL"
                    if dialect == "postgresql"
                    else "UPDATE security_settings SET require_part11_esig = 1 WHERE require_part11_esig IS NULL"
                )
            except Exception as ex:
                _logger.warning("Failed backfilling security_settings.require_part11_esig: %s", ex)

        add_missing_columns("assets", [
            ("organization_id", "INTEGER"),
            ("site_id", "INTEGER"),
            ("utility_type", "VARCHAR(60)"),
            ("purchase_date", "DATE"),
            ("purchased_from", "VARCHAR(140) DEFAULT ''"),
            ("purchase_cost", "FLOAT DEFAULT 0"),
            ("requires_calibration", bool_true_def),
            ("oee_performance_pct", "FLOAT"),
            ("oee_quality_pct", "FLOAT"),
        ])

        add_missing_columns("locations", [
            ("site_id", "INTEGER"),
        ])

        add_missing_columns("jobs", [
            ("breakdown_start_at", ts_type),
            ("breakdown_end_at", ts_type),
            ("downtime_minutes", "FLOAT DEFAULT 0"),
            ("downtime_type", "VARCHAR(30) DEFAULT 'unplanned'"),
            ("root_cause_analysis", "TEXT DEFAULT ''"),
            ("corrective_action", "TEXT DEFAULT ''"),
            ("preventive_action", "TEXT DEFAULT ''"),
            ("production_confirmed_by", "VARCHAR(100) DEFAULT ''"),
            ("production_confirmed_at", ts_type),
            ("assigned_by_id", "INTEGER"),
            ("sent_for_approval_at", ts_type),
        ])

        add_missing_columns("maintenance_plans", [
            ("frequency_preset", "VARCHAR(20) DEFAULT 'monthly'"),
            ("condition_operator", "VARCHAR(10) DEFAULT '>='"),
            ("condition_cooldown_hours", "INTEGER DEFAULT 24"),
            ("event_trigger", "VARCHAR(60) DEFAULT ''"),
            ("last_triggered_at", ts_type),
            ("last_escalated_at", ts_type),
            ("escalation_count", "INTEGER DEFAULT 0"),
            ("trigger_seq", "INTEGER DEFAULT 0"),
            ("requires_approval", bool_false_def),
        ])

        add_missing_columns("spare_parts", [
            ("category", "VARCHAR(60) DEFAULT 'General'"),
        ])

        add_missing_columns("job_parts", [
            ("warehouse_id", "INTEGER"),
            ("reserved_stock_id", "INTEGER"),
            ("reserved_qty", "INTEGER DEFAULT 0"),
            ("is_stock_reserved", bool_false_def),
            ("reservation_source", "VARCHAR(30) DEFAULT 'bom_recommended'"),
            ("status", "VARCHAR(20) DEFAULT 'recommended'"),
            ("budget_charged_amount", "FLOAT"),
            ("budget_credited_on_return", bool_false_def),
        ])

        add_missing_columns("contracts", [
            ("organization_id", "INTEGER DEFAULT 1"),
            ("site_id", "INTEGER"),
            ("contract_number", "VARCHAR(40) DEFAULT ''"),
            ("vendor_id", "INTEGER"),
            ("visit_frequency", "VARCHAR(30) DEFAULT 'quarterly'"),
            ("auto_renew", bool_false_def),
            ("last_alert_sent_at", ts_type),
        ])

        add_missing_columns("sensor_alerts", [
            ("occurrence_count", "INTEGER DEFAULT 1"),
            ("last_seen_at", ts_type),
        ])
        if "sensor_alerts" in existing_tables:
            try:
                conn.exec_driver_sql("UPDATE sensor_alerts SET occurrence_count = 1 WHERE occurrence_count IS NULL")
                conn.exec_driver_sql("UPDATE sensor_alerts SET last_seen_at = created_at WHERE last_seen_at IS NULL")
            except Exception as ex:
                _logger.warning("Failed backfilling sensor_alerts occurrence/last_seen_at: %s", ex)

        for tbl_with_org_site in (
            "asset_documents",
            "sop_documents",
            "maintenance_plans",
            "condition_readings",
            "iot_sensors",
            "sensor_alerts",
            "utility_meter_readings",
            "location_history",
            "transfers",
            "inventory_stock",
            "inventory_transactions",
            "purchase_requests",
            "jobs",
            "technician_profiles",
            "calibrations",
        ):
            add_missing_columns(tbl_with_org_site, [
                ("organization_id", "INTEGER DEFAULT 1"),
                ("site_id", "INTEGER"),
            ])

        for tbl_with_org_only in (
            "cost_centres",
            "locations",
            "vendors",
            "warehouses",
            "spare_parts",
            "bom_items",
            "work_order_checklists",
            "work_order_loto",
            "work_order_assignments",
            "shifts",
            "job_parts",
            "job_photos",
            "audit_log",
            "notifications",
            "report_schedules",
            "sop_revisions",
            "sop_contributors",
            "user_access_scopes",
        ):
            add_missing_columns(tbl_with_org_only, [
                ("organization_id", "INTEGER DEFAULT 1"),
            ])

        if "sop_contributors" not in existing_tables and {"organizations", "sop_documents", "sop_revisions", "users"}.issubset(existing_tables):
            from . import models as m
            m.SOPContributor.__table__.create(bind=conn, checkfirst=True)
            existing_tables.add("sop_contributors")

        if "user_access_scopes" not in existing_tables and {"organizations", "users", "sites", "locations"}.issubset(existing_tables):
            from . import models as m
            m.UserAccessScope.__table__.create(bind=conn, checkfirst=True)
            existing_tables.add("user_access_scopes")

        add_missing_columns("report_schedules", [
            ("last_sent_at", ts_type),
        ])

        add_missing_columns("transfers", [
            ("from_location_id", "INTEGER"),
            ("from_location_name", "VARCHAR(100)"),
            ("to_location_name", "VARCHAR(100)"),
        ])
        reconcile_legacy_transfers(conn)

        conn.commit()


def reconcile_legacy_job_parts(conn) -> dict:
    """
    Conservatively classify pre-existing job_parts rows (reservation_source = 'legacy_pending')
    using inventory_transactions + inventory_stock + bom_items provenance without modifying stock balances.
    """
    inspector = sa_inspect(conn)
    tables = set(inspector.get_table_names())
    if "job_parts" not in tables:
        return {"verified": 0, "bom_recommended": 0, "settled": 0, "ambiguous_ids": []}

    rows = conn.execute(
        text_sql(
            "SELECT id, organization_id, job_id, part_id, warehouse_id, qty, status "
            "FROM job_parts WHERE reservation_source = 'legacy_pending' ORDER BY id ASC"
        )
    ).fetchall()
    if not rows:
        return {"verified": 0, "bom_recommended": 0, "settled": 0, "ambiguous_ids": []}

    has_tx = "inventory_transactions" in tables
    has_stock = "inventory_stock" in tables
    has_bom = "bom_items" in tables and "jobs" in tables

    claimed_stock: dict[int, int] = {}
    claimed_tx: dict[tuple[int, int, int], int] = {}
    verified_cnt = 0
    bom_cnt = 0
    settled_cnt = 0
    ambiguous_ids: list[int] = []

    for jp_id, org_id, job_id, part_id, warehouse_id, qty, status in rows:
        st = (status or "reserved").strip()
        q = int(qty or 0)
        if st in ("issued", "returned"):
            conn.execute(
                text_sql(
                    "UPDATE job_parts SET reservation_source = 'legacy_settled', "
                    "is_stock_reserved = :f, reserved_qty = 0, reserved_stock_id = NULL WHERE id = :id"
                ),
                {"f": False, "id": jp_id},
            )
            settled_cnt += 1
            continue

        if st == "recommended":
            conn.execute(
                text_sql(
                    "UPDATE job_parts SET reservation_source = 'bom_recommended', "
                    "is_stock_reserved = :f, reserved_qty = 0, reserved_stock_id = NULL WHERE id = :id"
                ),
                {"f": False, "id": jp_id},
            )
            bom_cnt += 1
            continue

        if warehouse_id is None:
            has_any_res_tx = False
            if has_tx:
                tx_cnt = conn.execute(
                    text_sql(
                        "SELECT COUNT(*) FROM inventory_transactions "
                        "WHERE job_id = :jid AND part_id = :pid AND tx_type = 'reserve'"
                    ),
                    {"jid": job_id, "pid": part_id},
                ).scalar() or 0
                has_any_res_tx = tx_cnt > 0
            in_bom = False
            if not has_any_res_tx and has_bom:
                bom_cnt_row = conn.execute(
                    text_sql(
                        "SELECT COUNT(*) FROM bom_items b JOIN jobs j ON j.asset_id = b.asset_id "
                        "WHERE j.id = :jid AND b.part_id = :pid"
                    ),
                    {"jid": job_id, "pid": part_id},
                ).scalar() or 0
                in_bom = bom_cnt_row > 0
            if not has_any_res_tx and in_bom:
                conn.execute(
                    text_sql(
                        "UPDATE job_parts SET status = 'recommended', reservation_source = 'bom_recommended', "
                        "is_stock_reserved = :f, reserved_qty = 0, reserved_stock_id = NULL WHERE id = :id"
                    ),
                    {"f": False, "id": jp_id},
                )
                bom_cnt += 1
            else:
                conn.execute(
                    text_sql(
                        "UPDATE job_parts SET reservation_source = 'legacy_ambiguous', "
                        "is_stock_reserved = :f, reserved_qty = 0, reserved_stock_id = NULL WHERE id = :id"
                    ),
                    {"f": False, "id": jp_id},
                )
                ambiguous_ids.append(int(jp_id))
            continue

        # warehouse_id is NOT NULL and status == 'reserved': verify net tx & available stock.reserved_qty
        stock_row = None
        if has_stock:
            stock_row = conn.execute(
                text_sql(
                    "SELECT id, reserved_qty FROM inventory_stock "
                    "WHERE warehouse_id = :wid AND part_id = :pid AND organization_id = :oid"
                ),
                {"wid": warehouse_id, "pid": part_id, "oid": org_id},
            ).fetchone()

        net_tx = 0
        if has_tx:
            net_tx = int(
                conn.execute(
                    text_sql(
                        "SELECT COALESCE(SUM(CASE "
                        "WHEN tx_type = 'reserve' THEN qty "
                        "WHEN tx_type IN ('unreserve', 'issue', 'return') THEN -qty "
                        "ELSE 0 END), 0) "
                        "FROM inventory_transactions "
                        "WHERE job_id = :jid AND part_id = :pid AND warehouse_id = :wid"
                    ),
                    {"jid": job_id, "pid": part_id, "wid": warehouse_id},
                ).scalar()
                or 0
            )

        tx_key = (int(job_id), int(part_id), int(warehouse_id))
        avail_tx = net_tx - claimed_tx.get(tx_key, 0)
        if stock_row is not None and q > 0 and avail_tx >= q:
            st_id = int(stock_row[0])
            st_res = int(stock_row[1] or 0) - claimed_stock.get(st_id, 0)
            if st_res >= q:
                conn.execute(
                    text_sql(
                        "UPDATE job_parts SET reservation_source = 'warehouse_reservation', "
                        "is_stock_reserved = :t, reserved_stock_id = :sid, reserved_qty = :q WHERE id = :id"
                    ),
                    {"t": True, "sid": st_id, "q": q, "id": jp_id},
                )
                claimed_tx[tx_key] = claimed_tx.get(tx_key, 0) + q
                claimed_stock[st_id] = claimed_stock.get(st_id, 0) + q
                verified_cnt += 1
                continue

        conn.execute(
            text_sql(
                "UPDATE job_parts SET reservation_source = 'legacy_ambiguous', "
                "is_stock_reserved = :f, reserved_qty = 0, reserved_stock_id = NULL WHERE id = :id"
            ),
            {"f": False, "id": jp_id},
        )
        ambiguous_ids.append(int(jp_id))

    if ambiguous_ids:
        _logger.warning(
            "Inventory legacy reconciliation flagged %d ambiguous job_parts row(s) requiring manual review: %s",
            len(ambiguous_ids),
            ambiguous_ids,
        )
    return {
        "verified": verified_cnt,
        "bom_recommended": bom_cnt,
        "settled": settled_cnt,
        "ambiguous_ids": ambiguous_ids,
    }


def reconcile_legacy_transfers(conn) -> dict:
    """
    Backfill immutable source location fields on pre-existing transfers rows ONLY where
    an unambiguous 1-to-1 LocationHistory match exists. Ambiguous or unrecorded rows stay NULL
    (displayed as 'Unknown') and their count is logged.
    """
    inspector = sa_inspect(conn)
    tables = set(inspector.get_table_names())
    if "transfers" not in tables:
        return {"resolved": 0, "unresolved_count": 0, "unresolved_ids": []}
    tr_cols = {c["name"] for c in inspector.get_columns("transfers")}
    if "from_location_name" not in tr_cols:
        return {"resolved": 0, "unresolved_count": 0, "unresolved_ids": []}

    has_to_snap = "to_location_name" in tr_cols
    to_select = ", to_location_name" if has_to_snap else ", NULL AS to_location_name"
    where_clause = (
        "(from_location_id IS NULL AND from_location_name IS NULL) OR to_location_name IS NULL"
        if has_to_snap
        else "from_location_id IS NULL AND from_location_name IS NULL"
    )

    rows = conn.execute(
        text_sql(
            f"SELECT id, organization_id, asset_id, from_location_id, from_location_name, to_location_id, status, created_at{to_select} "
            f"FROM transfers WHERE {where_clause} ORDER BY id ASC"
        )
    ).fetchall()
    if not rows:
        return {"resolved": 0, "unresolved_count": 0, "unresolved_ids": []}

    has_lh = "location_history" in tables
    has_loc = "locations" in tables
    claimed_lh_ids: set[int] = set()
    resolved_cnt = 0
    unresolved_ids: list[int] = []

    for tr_id, org_id, asset_id, cur_fid, cur_fname, to_location_id, status, created_at, cur_tname in rows:
        st = (status or "pending").strip().lower()
        live_to_name = None
        if has_loc and to_location_id is not None:
            live_to_name = conn.execute(
                text_sql("SELECT name FROM locations WHERE id = :lid"),
                {"lid": to_location_id},
            ).scalar()

        need_from = cur_fid is None and cur_fname is None
        need_to = has_to_snap and cur_tname is None
        matched = False

        if st == "approved" and has_lh:
            lh_rows = conn.execute(
                text_sql(
                    "SELECT id, from_location, to_location FROM location_history "
                    "WHERE asset_id = :aid AND moved_at >= :cat "
                    "ORDER BY moved_at ASC, id ASC"
                ),
                {"aid": asset_id, "cat": created_at},
            ).fetchall()
            avail = [
                (int(lid), (floc or "").strip(), (tloc or "").strip())
                for lid, floc, tloc in lh_rows
                if int(lid) not in claimed_lh_ids and (floc or "").strip() and (tloc or "").strip()
            ]
            if cur_fname:
                by_from = [r for r in avail if r[1] == cur_fname.strip()]
                if by_from:
                    avail = by_from
            if live_to_name:
                by_to = [r for r in avail if r[2] == live_to_name.strip()]
                if len(by_to) == 1:
                    avail = by_to

            if len(avail) == 1:
                lh_id, fname, tname = avail[0]
                new_fid = cur_fid
                new_fname = cur_fname or fname
                new_tname = cur_tname or tname
                if need_from and has_loc and new_fid is None:
                    loc_matches = conn.execute(
                        text_sql("SELECT id FROM locations WHERE organization_id = :oid AND name = :nm"),
                        {"oid": org_id, "nm": fname},
                    ).fetchall()
                    if len(loc_matches) == 1:
                        new_fid = int(loc_matches[0][0])

                set_parts = []
                params = {"tid": tr_id}
                if need_from:
                    set_parts.extend(["from_location_id = :fid", "from_location_name = :fname"])
                    params["fid"] = new_fid
                    params["fname"] = new_fname
                if need_to and has_to_snap:
                    set_parts.append("to_location_name = :tname")
                    params["tname"] = new_tname
                if set_parts:
                    conn.execute(
                        text_sql(f"UPDATE transfers SET {', '.join(set_parts)} WHERE id = :tid"),
                        params,
                    )
                    resolved_cnt += 1
                claimed_lh_ids.add(lh_id)
                matched = True

        if not matched and (need_from or need_to):
            unresolved_ids.append(int(tr_id))

    if unresolved_ids:
        _logger.warning(
            "Transfer history reconciliation left %d ambiguous/unrecorded legacy transfer(s) unresolved (displayed as 'Unknown'): %s",
            len(unresolved_ids),
            unresolved_ids,
        )
    return {
        "resolved": resolved_cnt,
        "unresolved_count": len(unresolved_ids),
        "unresolved_ids": unresolved_ids,
    }


def run_all_migrations():
    """Runs Alembic migrations followed by the dialect-neutral self-healing schema check."""
    run_alembic_migrations()
    run_schema_self_heal()
