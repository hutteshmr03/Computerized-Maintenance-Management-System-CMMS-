"""Automated CMMS database + uploaded files backup tool with SHA-256 verification and retention pruning.

Supports SQLite (online sqlite3.backup), PostgreSQL (pg_dump custom format), and MySQL/MariaDB (mysqldump).
Example:
    python scripts/backup_cmms.py --database-url "$DATABASE_URL" --uploads-dir ./backend/uploads --output-dir ./backups --keep-days 30
"""
from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tarfile
from urllib.parse import urlparse


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _normalize_url(url: str) -> str:
    if url.startswith("postgres://"):
        return url.replace("postgres://", "postgresql://", 1)
    if url.startswith("mysql://"):
        return url.replace("mysql://", "mysql+pymysql://", 1)
    return url


def _backup_sqlite(db_url: str, target_dir: Path) -> tuple[Path, str]:
    raw_path = db_url.replace("sqlite:///", "", 1)
    src_path = Path(raw_path).resolve()
    if not src_path.exists():
        raise FileNotFoundError(f"SQLite database not found: {src_path}")
    dest_path = target_dir / "database.sqlite3"
    src_conn = sqlite3.connect(str(src_path))
    dst_conn = sqlite3.connect(str(dest_path))
    try:
        src_conn.backup(dst_conn)
    finally:
        dst_conn.close()
        src_conn.close()
    return dest_path, "sqlite"


def _backup_postgres(db_url: str, target_dir: Path) -> tuple[Path, str]:
    dest_path = target_dir / "database.pgdump"
    pg_dump_bin = shutil.which("pg_dump")
    if not pg_dump_bin:
        raise RuntimeError("pg_dump is not installed on PATH.")
    cmd = [pg_dump_bin, "--format=custom", "--no-owner", "--no-privileges", f"--file={dest_path}", db_url]
    subprocess.run(cmd, check=True)
    return dest_path, "postgresql"


def _backup_mysql(db_url: str, target_dir: Path) -> tuple[Path, str]:
    dest_path = target_dir / "database.sql"
    mysqldump_bin = shutil.which("mysqldump")
    if not mysqldump_bin:
        raise RuntimeError("mysqldump is not installed on PATH.")
    parsed = urlparse(db_url)
    env = os.environ.copy()
    if parsed.password:
        env["MYSQL_PWD"] = parsed.password
    db_name = parsed.path.lstrip("/")
    cmd = [
        mysqldump_bin,
        "--single-transaction",
        "--routines",
        "--triggers",
        "-h",
        parsed.hostname or "localhost",
        "-P",
        str(parsed.port or 3306),
        "-u",
        parsed.username or "root",
        db_name,
    ]
    with dest_path.open("wb") as out_fh:
        subprocess.run(cmd, env=env, stdout=out_fh, check=True)
    return dest_path, "mysql"


def _archive_uploads(uploads_dir: Path, target_dir: Path) -> tuple[Path, int]:
    archive_path = target_dir / "uploads.tar.gz"
    file_count = 0
    with tarfile.open(archive_path, "w:gz") as tf:
        if uploads_dir.exists() and uploads_dir.is_dir():
            for item in sorted(uploads_dir.rglob("*")):
                if item.is_file():
                    file_count += 1
                    tf.add(item, arcname=item.relative_to(uploads_dir).as_posix())
    return archive_path, file_count


def _prune_old_backups(output_dir: Path, keep_days: int, current_dir: Path) -> list[str]:
    if keep_days <= 0:
        return []
    cutoff = datetime.now(timezone.utc) - timedelta(days=keep_days)
    removed: list[str] = []
    for child in sorted(output_dir.iterdir()):
        if not child.is_dir() or child.resolve() == current_dir.resolve():
            continue
        if not child.name.startswith("cmms_backup_"):
            continue
        mtime = datetime.fromtimestamp(child.stat().st_mtime, tz=timezone.utc)
        if mtime < cutoff:
            shutil.rmtree(child)
            removed.append(child.name)
    return removed


def create_backup(
    database_url: str,
    uploads_dir: Path,
    output_dir: Path,
    keep_days: int = 30,
) -> Path:
    db_url = _normalize_url(database_url.strip())
    output_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    snap_dir = output_dir / f"cmms_backup_{stamp}"
    suffix_idx = 1
    while snap_dir.exists():
        snap_dir = output_dir / f"cmms_backup_{stamp}_{suffix_idx}"
        suffix_idx += 1
    snap_dir.mkdir(parents=True, exist_ok=False)

    if db_url.startswith("sqlite:///"):
        db_file, dialect = _backup_sqlite(db_url, snap_dir)
    elif db_url.startswith("postgresql://") or db_url.startswith("postgresql+"):
        db_file, dialect = _backup_postgres(db_url.replace("postgresql+psycopg2://", "postgresql://", 1), snap_dir)
    elif db_url.startswith("mysql+pymysql://"):
        db_file, dialect = _backup_mysql(db_url, snap_dir)
    else:
        raise ValueError(f"Unsupported DATABASE_URL scheme: {db_url}")

    uploads_archive, uploads_count = _archive_uploads(uploads_dir, snap_dir)
    manifest = {
        "created_at": datetime.now(timezone.utc).isoformat(),
        "dialect": dialect,
        "uploads_file_count": uploads_count,
        "artifacts": {
            db_file.name: {
                "size_bytes": db_file.stat().st_size,
                "sha256": _sha256_file(db_file),
            },
            uploads_archive.name: {
                "size_bytes": uploads_archive.stat().st_size,
                "sha256": _sha256_file(uploads_archive),
            },
        },
    }
    manifest_path = snap_dir / "backup_manifest.json"
    manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")

    _prune_old_backups(output_dir, keep_days, snap_dir)
    return snap_dir


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Back up CMMS database and uploads safely.")
    parser.add_argument("--database-url", default=os.getenv("DATABASE_URL", "sqlite:///./backend/cmms.db"))
    parser.add_argument("--uploads-dir", default=os.getenv("CMMS_UPLOADS", "./backend/uploads"))
    parser.add_argument("--output-dir", default=os.getenv("CMMS_BACKUP_DIR", "./backups"))
    parser.add_argument("--keep-days", type=int, default=30)
    args = parser.parse_args(argv)

    snap_dir = create_backup(
        database_url=args.database_url,
        uploads_dir=Path(args.uploads_dir),
        output_dir=Path(args.output_dir),
        keep_days=args.keep_days,
    )
    print(f"Backup created successfully: {snap_dir}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
