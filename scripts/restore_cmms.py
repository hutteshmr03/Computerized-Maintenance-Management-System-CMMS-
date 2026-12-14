"""Verify SHA-256 checksums and restore a CMMS database + uploads backup snapshot."""
from __future__ import annotations

import argparse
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


def verify_backup_manifest(backup_dir: Path) -> dict:
    manifest_path = backup_dir / "backup_manifest.json"
    if not manifest_path.exists():
        raise FileNotFoundError(f"Missing backup_manifest.json in {backup_dir}")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    for fname, meta in manifest.get("artifacts", {}).items():
        fpath = backup_dir / fname
        if not fpath.exists():
            raise FileNotFoundError(f"Missing backup artifact: {fpath}")
        actual = _sha256_file(fpath)
        if actual != meta["sha256"]:
            raise ValueError(f"Checksum mismatch for {fname}: expected {meta['sha256']}, got {actual}")
    return manifest


def restore_backup(backup_dir: Path, database_url: str, uploads_dir: Path) -> dict:
    manifest = verify_backup_manifest(backup_dir)
    dialect = manifest["dialect"]
    db_url = database_url.strip()
    if db_url.startswith("postgres://"):
        db_url = db_url.replace("postgres://", "postgresql://", 1)
    if db_url.startswith("mysql://"):
        db_url = db_url.replace("mysql://", "mysql+pymysql://", 1)

    if dialect == "sqlite":
        if not db_url.startswith("sqlite:///"):
            raise ValueError("Target database_url must be sqlite:/// when restoring a SQLite backup.")
        dest_path = Path(db_url.replace("sqlite:///", "", 1)).resolve()
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        src_conn = sqlite3.connect(str(backup_dir / "database.sqlite3"))
        dst_conn = sqlite3.connect(str(dest_path))
        try:
            src_conn.backup(dst_conn)
        finally:
            dst_conn.close()
            src_conn.close()
    elif dialect == "postgresql":
        pg_restore_bin = shutil.which("pg_restore")
        if not pg_restore_bin:
            raise RuntimeError("pg_restore is not installed on PATH.")
        clean_url = db_url.replace("postgresql+psycopg2://", "postgresql://", 1)
        subprocess.run(
            [pg_restore_bin, "--clean", "--if-exists", "--no-owner", "--no-privileges", f"--dbname={clean_url}", str(backup_dir / "database.pgdump")],
            check=True,
        )
    elif dialect == "mysql":
        mysql_bin = shutil.which("mysql")
        if not mysql_bin:
            raise RuntimeError("mysql client is not installed on PATH.")
        parsed = urlparse(db_url)
        env = os.environ.copy()
        if parsed.password:
            env["MYSQL_PWD"] = parsed.password
        db_name = parsed.path.lstrip("/")
        with (backup_dir / "database.sql").open("rb") as in_fh:
            subprocess.run(
                [
                    mysql_bin,
                    "-h",
                    parsed.hostname or "localhost",
                    "-P",
                    str(parsed.port or 3306),
                    "-u",
                    parsed.username or "root",
                    db_name,
                ],
                env=env,
                stdin=in_fh,
                check=True,
            )
    else:
        raise ValueError(f"Unsupported backup dialect: {dialect}")

    uploads_dir.mkdir(parents=True, exist_ok=True)
    archive_path = backup_dir / "uploads.tar.gz"
    with tarfile.open(archive_path, "r:gz") as tf:
        for member in tf.getmembers():
            member_path = (uploads_dir / member.name).resolve()
            if uploads_dir.resolve() not in member_path.parents and member_path != uploads_dir.resolve():
                raise ValueError(f"Unsafe tar member path rejected: {member.name}")
        if hasattr(tarfile, "data_filter"):
            tf.extractall(uploads_dir, filter="data")
        else:
            tf.extractall(uploads_dir)

    return manifest


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Verify checksums and restore CMMS backup snapshot.")
    parser.add_argument("--backup-dir", required=True)
    parser.add_argument("--database-url", required=True)
    parser.add_argument("--uploads-dir", required=True)
    args = parser.parse_args(argv)

    manifest = restore_backup(Path(args.backup_dir), args.database_url, Path(args.uploads_dir))
    print(f"Restored {manifest['dialect']} backup from {args.backup_dir}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
