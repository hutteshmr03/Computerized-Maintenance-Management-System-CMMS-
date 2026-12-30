"""Migrate an existing CMMS SQLite database to PostgreSQL with verification and sequence sync.

Usage:
    # 1. Back up source SQLite first:
    python scripts/backup_cmms.py --database-url "sqlite:///./backend/cmms.db" --uploads-dir ./backend/uploads --output-dir ./backups

    # 2. Migrate SQLite -> PostgreSQL (using owner/migration credentials):
    python scripts/migrate_sqlite_to_postgres.py ^
        --source-sqlite ./backups/<timestamp>/database.sqlite3 ^
        --target-postgres "postgresql://cmms_owner:<password>@<host>:5432/<dbname>"

    # 3. Verify record counts & FK integrity without writing:
    python scripts/migrate_sqlite_to_postgres.py ^
        --source-sqlite ./backups/<timestamp>/database.sqlite3 ^
        --target-postgres "postgresql://cmms_owner:<password>@<host>:5432/<dbname>" ^
        --verify-only
"""
from __future__ import annotations

import argparse
from pathlib import Path
import sys

from sqlalchemy import create_engine, inspect as sa_inspect, select, text

REPO_ROOT = Path(__file__).resolve().parent.parent
BACKEND_DIR = REPO_ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.db import Base, normalize_database_url  # noqa: E402
from app import models  # noqa: F401, E402  (register all ORM tables on Base.metadata)
from app.migrations import run_schema_self_heal  # noqa: E402


def _normalize_sqlite_url(source: str) -> str:
    if source.startswith("sqlite:///"):
        return source
    return f"sqlite:///{Path(source).resolve().as_posix()}"


def verify_counts_and_fks(src_engine, dst_engine) -> tuple[dict[str, tuple[int, int]], list[str]]:
    """Compare source and target row counts and verify all declared FK references exist in target."""
    src_insp = sa_inspect(src_engine)
    dst_insp = sa_inspect(dst_engine)
    src_tables = set(src_insp.get_table_names())
    dst_tables = set(dst_insp.get_table_names())

    counts: dict[str, tuple[int, int]] = {}
    mismatches: list[str] = []
    fk_violations: list[str] = []

    with src_engine.connect() as s_conn, dst_engine.connect() as d_conn:
        for table in Base.metadata.sorted_tables:
            s_cnt = s_conn.execute(text(f'SELECT COUNT(*) FROM "{table.name}"')).scalar() if table.name in src_tables else 0
            d_cnt = d_conn.execute(text(f'SELECT COUNT(*) FROM "{table.name}"')).scalar() if table.name in dst_tables else 0
            counts[table.name] = (int(s_cnt or 0), int(d_cnt or 0))
            if counts[table.name][0] != counts[table.name][1]:
                mismatches.append(f"{table.name}: source={counts[table.name][0]} target={counts[table.name][1]}")

            if table.name not in dst_tables:
                continue
            for fk in table.foreign_keys:
                parent_tbl = fk.column.table.name
                parent_col = fk.column.name
                child_col = fk.parent.name
                if parent_tbl not in dst_tables:
                    continue
                orphan_count = d_conn.execute(
                    text(
                        f'SELECT COUNT(*) FROM "{table.name}" c '
                        f'WHERE c."{child_col}" IS NOT NULL '
                        f'AND NOT EXISTS (SELECT 1 FROM "{parent_tbl}" p WHERE p."{parent_col}" = c."{child_col}")'
                    )
                ).scalar()
                if int(orphan_count or 0) > 0:
                    fk_violations.append(
                        f"{table.name}.{child_col} -> {parent_tbl}.{parent_col}: {orphan_count} orphan row(s)"
                    )

    errors = []
    if mismatches:
        errors.append("Row-count mismatch(es): " + "; ".join(mismatches))
    if fk_violations:
        errors.append("Foreign-key violation(s): " + "; ".join(fk_violations))
    return counts, errors


def migrate_sqlite_to_postgres(
    source_sqlite: str,
    target_postgres: str,
    truncate_target: bool = False,
    verify_only: bool = False,
) -> dict[str, tuple[int, int]]:
    src_url = _normalize_sqlite_url(source_sqlite)
    dst_url = normalize_database_url(target_postgres)
    if dst_url.startswith("sqlite"):
        raise ValueError("Target database must be PostgreSQL, not SQLite.")

    src_engine = create_engine(src_url)
    dst_engine = create_engine(dst_url)
    try:
        if verify_only:
            counts, errors = verify_counts_and_fks(src_engine, dst_engine)
            if errors:
                raise RuntimeError(" | ".join(errors))
            return counts

        # Ensure schema & self-healed columns exist on target PostgreSQL before copying rows
        Base.metadata.create_all(dst_engine)
        from app.migrations import _run_schema_self_heal_with_engine
        _run_schema_self_heal_with_engine(dst_engine)

        src_insp = sa_inspect(src_engine)
        src_tables = set(src_insp.get_table_names())
        dst_insp = sa_inspect(dst_engine)
        dst_tables = set(dst_insp.get_table_names())

        with dst_engine.connect() as d_conn:
            existing_rows = sum(
                int(d_conn.execute(text(f'SELECT COUNT(*) FROM "{t.name}"')).scalar() or 0)
                for t in Base.metadata.sorted_tables
                if t.name in dst_tables
            )
            if existing_rows > 0 and not truncate_target:
                raise RuntimeError(
                    f"Target PostgreSQL database is not empty ({existing_rows} existing rows). "
                    "Pass --truncate-target only on a disposable/staging database or start from an empty DB."
                )

        tables_to_copy = [t for t in Base.metadata.sorted_tables if t.name in src_tables and t.name in dst_tables]
        with src_engine.connect() as s_conn, dst_engine.begin() as d_conn:
            if dst_engine.dialect.name == "postgresql":
                d_conn.execute(text("SET LOCAL session_replication_role = 'replica'"))
                if truncate_target and tables_to_copy:
                    tbl_list = ", ".join(f'"{t.name}"' for t in reversed(tables_to_copy))
                    d_conn.execute(text(f"TRUNCATE TABLE {tbl_list} RESTART IDENTITY CASCADE"))

            for table in tables_to_copy:
                src_cols = {c["name"] for c in src_insp.get_columns(table.name)}
                col_objs = [c for c in table.columns if c.name in src_cols]
                if not col_objs:
                    continue
                rows = s_conn.execute(select(*col_objs)).mappings().all()
                if not rows:
                    continue
                bool_cols = {c.name for c in col_objs if c.type.__class__.__name__.lower() == "boolean"}
                payload = []
                for row in rows:
                    rec = dict(row)
                    for bcol in bool_cols:
                        if bcol in rec and rec[bcol] is not None:
                            rec[bcol] = bool(rec[bcol])
                    payload.append(rec)
                d_conn.execute(table.insert(), payload)

            # Reset PostgreSQL sequences to MAX(id)
            if dst_engine.dialect.name == "postgresql":
                for table in tables_to_copy:
                    if "id" in table.c:
                        seq_name = d_conn.execute(
                            text("SELECT pg_get_serial_sequence(:tbl, 'id')"),
                            {"tbl": table.name},
                        ).scalar()
                        if seq_name:
                            max_id = d_conn.execute(text(f'SELECT MAX(id) FROM "{table.name}"')).scalar()
                            if max_id is not None:
                                d_conn.execute(
                                    text("SELECT setval(:seq, :val, true)"),
                                    {"seq": seq_name, "val": int(max_id)},
                                )
                            else:
                                d_conn.execute(
                                    text("SELECT setval(:seq, 1, false)"),
                                    {"seq": seq_name},
                                )

            # Copy alembic_version if present so Alembic tracks the current revision
            if "alembic_version" in src_tables and "alembic_version" in dst_tables:
                ver = s_conn.execute(text("SELECT version_num FROM alembic_version LIMIT 1")).scalar()
                if ver:
                    d_conn.execute(text("DELETE FROM alembic_version"))
                    d_conn.execute(text("INSERT INTO alembic_version (version_num) VALUES (:v)"), {"v": ver})

        counts, errors = verify_counts_and_fks(src_engine, dst_engine)
        if errors:
            raise RuntimeError("Post-migration verification failed: " + " | ".join(errors))
        return counts
    finally:
        src_engine.dispose()
        dst_engine.dispose()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Migrate CMMS SQLite database to PostgreSQL.")
    parser.add_argument("--source-sqlite", required=True, help="Path or sqlite:/// URL for source SQLite DB")
    parser.add_argument("--target-postgres", required=True, help="PostgreSQL URL (owner/migration role)")
    parser.add_argument("--truncate-target", action="store_true", help="Truncate non-empty target tables before copy")
    parser.add_argument("--verify-only", action="store_true", help="Verify counts and FKs without writing")
    args = parser.parse_args(argv)

    counts = migrate_sqlite_to_postgres(
        source_sqlite=args.source_sqlite,
        target_postgres=args.target_postgres,
        truncate_target=args.truncate_target,
        verify_only=args.verify_only,
    )
    total_rows = sum(dst for _, dst in counts.values())
    print(f"Verified {len(counts)} tables ({total_rows} total rows) with 0 count mismatches and 0 FK violations.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
