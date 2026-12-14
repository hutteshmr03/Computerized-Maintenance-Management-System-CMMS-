"""Step 13 verification tests: automated backup/restore, retention pruning, checksum verification,
and deployment config integrity (render.yaml, Docker, docker-compose, GitHub Actions CI).
"""
import importlib.util
import json
import os
from pathlib import Path
import sqlite3
import time

import pytest


REPO_ROOT = Path(__file__).resolve().parent.parent.parent


def _load_script(name: str):
    path = REPO_ROOT / "scripts" / name
    spec = importlib.util.spec_from_file_location(name.replace(".py", ""), path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_backup_and_restore_sqlite_with_checksum_and_retention(tmp_path):
    backup_mod = _load_script("backup_cmms.py")
    restore_mod = _load_script("restore_cmms.py")

    db_path = tmp_path / "source.db"
    conn = sqlite3.connect(str(db_path))
    conn.execute("CREATE TABLE assets (id INTEGER PRIMARY KEY, code TEXT)")
    conn.execute("INSERT INTO assets (id, code) VALUES (1, 'AST-BAK-001')")
    conn.commit()
    conn.close()

    uploads = tmp_path / "uploads"
    uploads.mkdir()
    (uploads / "wo_1_test.txt").write_text("photo-bytes", encoding="utf-8")

    backup_out = tmp_path / "backups"
    stale_dir = backup_out / "cmms_backup_20200101T000000Z"
    stale_dir.mkdir(parents=True)
    old_ts = time.time() - (45 * 86400)
    os.utime(stale_dir, (old_ts, old_ts))

    snap = backup_mod.create_backup(
        database_url=f"sqlite:///{db_path.as_posix()}",
        uploads_dir=uploads,
        output_dir=backup_out,
        keep_days=30,
    )
    assert snap.exists()
    assert not stale_dir.exists(), "Stale backup older than keep_days should be pruned"

    manifest = json.loads((snap / "backup_manifest.json").read_text(encoding="utf-8"))
    assert manifest["dialect"] == "sqlite"
    assert manifest["uploads_file_count"] == 1
    assert "database.sqlite3" in manifest["artifacts"]
    assert "uploads.tar.gz" in manifest["artifacts"]

    # Restore into fresh location and confirm data + uploads match
    target_db = tmp_path / "restored.db"
    target_uploads = tmp_path / "restored_uploads"
    restore_mod.restore_backup(snap, f"sqlite:///{target_db.as_posix()}", target_uploads)

    rconn = sqlite3.connect(str(target_db))
    rows = rconn.execute("SELECT code FROM assets").fetchall()
    rconn.close()
    assert rows == [("AST-BAK-001",)]
    assert (target_uploads / "wo_1_test.txt").read_text(encoding="utf-8") == "photo-bytes"

    # Tampered backup artifact fails checksum validation
    (snap / "database.sqlite3").write_bytes(b"corrupted")
    with pytest.raises(ValueError, match="Checksum mismatch"):
        restore_mod.verify_backup_manifest(snap)


def test_step13_deployment_files_and_render_env_vars():
    render_txt = (REPO_ROOT / "render.yaml").read_text(encoding="utf-8")
    assert "CMMS_ENV" in render_txt
    assert "CMMS_SECRET" in render_txt
    assert "CORS_ORIGINS" in render_txt
    assert "TRUSTED_PROXY" in render_txt
    assert "TRUSTED_PROXY_HOPS" in render_txt
    assert "--no-access-log" in render_txt
    assert "CMMS_SEED_DEMO" in render_txt

    compose_txt = (REPO_ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    assert "postgres:16-alpine" in compose_txt
    assert "postgres-init-rls.sh" in compose_txt
    assert "CMMS_SECRET" in compose_txt
    assert "CMMS_ADMIN_EMAIL: ${CMMS_ADMIN_EMAIL:?" in compose_txt
    assert "CMMS_ADMIN_PASSWORD: ${CMMS_ADMIN_PASSWORD:?" in compose_txt
    assert "CMMS_APP_DB_PASSWORD: ${CMMS_APP_DB_PASSWORD:?" in compose_txt
    assert "DATABASE_URL_MIGRATE" in compose_txt
    assert "CMMS_SEED_DEMO" in compose_txt

    rls_sh = (REPO_ROOT / "deploy" / "postgres-init-rls.sh").read_bytes()
    assert b"\r" not in rls_sh
    assert b"CMMS_APP_DB_PASSWORD" in rls_sh
    assert b"set -eu" in rls_sh or b"set -e" in rls_sh
    assert b"NOBYPASSRLS" in rls_sh

    gitattrs = (REPO_ROOT / ".gitattributes").read_text(encoding="utf-8")
    assert "*.sh text eol=lf" in gitattrs

    be_df = (REPO_ROOT / "backend" / "Dockerfile").read_text(encoding="utf-8")
    assert "USER cmms" in be_df
    assert "/api/health/ready" in be_df
    assert "--no-access-log" in be_df

    fe_df = (REPO_ROOT / "frontend" / "Dockerfile").read_text(encoding="utf-8")
    assert "npm run build" in fe_df
    assert "nginx" in fe_df

    nginx_conf = (REPO_ROOT / "frontend" / "nginx.conf").read_text(encoding="utf-8")
    assert "X-Content-Type-Options" in nginx_conf
    assert "X-Frame-Options" in nginx_conf
    assert "proxy_pass http://backend:8000/api/" in nginx_conf

    ci_txt = (REPO_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert "backend-sqlite" in ci_txt
    assert "backend-postgres" in ci_txt
    assert "postgres:16-alpine" in ci_txt
    assert "npm run build" in ci_txt
    assert "cmms_app" in ci_txt
