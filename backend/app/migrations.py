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
            ("last_activity_at", ts_type),
            ("password_changed_at", ts_type),
            ("created_at", ts_type),
        ])

        add_missing_columns("security_settings", [
            ("lockout_minutes", "INTEGER DEFAULT 30"),
            ("require_part11_esig", "BOOLEAN DEFAULT 1" if dialect != "postgresql" else "BOOLEAN DEFAULT TRUE"),
        ])

        add_missing_columns("custom_roles", [
            ("revoked_defaults", json_type),
        ])
        add_missing_columns("sop_documents", [
            ("author_id", "INTEGER"),
            ("rejected_by", "VARCHAR(100) DEFAULT ''"),
            ("rejection_reason", "VARCHAR(300) DEFAULT ''"),
        ])
        add_missing_columns("purchase_requests", [
            ("rejection_reason", "VARCHAR(300) DEFAULT ''"),
        ])
        if "custom_roles" in existing_tables:
            try:
                conn.exec_driver_sql("UPDATE custom_roles SET revoked_defaults = '[]' WHERE revoked_defaults IS NULL")
            except Exception as ex:
                _logger.warning("Failed backfilling custom_roles.revoked_defaults: %s", ex)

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
            ("status", "VARCHAR(20) DEFAULT 'reserved'"),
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
        ):
            add_missing_columns(tbl_with_org_only, [
                ("organization_id", "INTEGER DEFAULT 1"),
            ])

        add_missing_columns("report_schedules", [
            ("last_sent_at", ts_type),
        ])

        conn.commit()


def run_all_migrations():
    """Runs Alembic migrations followed by the dialect-neutral self-healing schema check."""
    run_alembic_migrations()
    run_schema_self_heal()
