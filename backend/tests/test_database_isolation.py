"""Verify test database isolation and safety guards in conftest.py."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
from urllib.parse import urlparse

import pytest

from app import db as app_db
from conftest import is_safe_test_db_name, resolve_test_database_url


def test_active_database_url_is_not_cmms_db():
    active_env_url = os.environ["DATABASE_URL"]
    active_engine_url = str(app_db.engine.url)

    for url in (active_env_url, app_db.DATABASE_URL, active_engine_url):
        db_path = (urlparse(url).path or "").replace("\\", "/")
        assert os.path.basename(db_path).lower() != "cmms.db", f"Active test DB pointed to cmms.db: {url!r}"

    if app_db.IS_SQLITE:
        assert app_db.engine.url.database != ""
        assert os.path.basename(str(app_db.engine.url.database).replace("\\", "/")).lower() == "test.db"
    else:
        assert is_safe_test_db_name(app_db.engine.url.database)

    # Pre-set SQLite URL (including cmms.db) is unconditionally overridden to temp test.db
    overridden = resolve_test_database_url("sqlite:///C:/repo/backend/cmms.db", "/tmp/pytest-safe")
    assert overridden == "sqlite:////tmp/pytest-safe/test.db"


@pytest.mark.parametrize("bad_name", ["facilities", "social", "special", "cmms_prod", "cmms_prod_clinic", ""])
def test_postgres_db_name_rejects_substring_false_positives(bad_name: str):
    assert is_safe_test_db_name(bad_name) is False
    with pytest.raises(RuntimeError, match="non-test PostgreSQL"):
        resolve_test_database_url(f"postgresql://user:pw@localhost:5432/{bad_name}", "/tmp/pytest-safe")


@pytest.mark.parametrize("good_name", ["cmms_ci", "cmms_test", "test_cmms", "ci", "test", "cmms_test_v2"])
def test_postgres_db_name_accepts_whole_word_test_or_ci(good_name: str):
    assert is_safe_test_db_name(good_name) is True
    url = f"postgresql://user:pw@localhost:5432/{good_name}"
    assert resolve_test_database_url(url, "/tmp/pytest-safe") == url


def test_dotenv_database_url_migrate_cannot_override_test_db(tmp_path):
    """Even when a fake .env contains DATABASE_URL_MIGRATE=postgresql://real/prod, app.db uses test DB."""
    fake_env = tmp_path / ".env"
    fake_env.write_text(
        "DATABASE_URL=postgresql://real/prod\nDATABASE_URL_MIGRATE=postgresql://real/prod\n",
        encoding="utf-8",
    )

    backend_dir = Path(__file__).resolve().parents[1]
    sub_env = os.environ.copy()
    sub_env.pop("DATABASE_URL", None)
    sub_env.pop("DATABASE_URL_MIGRATE", None)
    sub_env["PYTHONPATH"] = f"{backend_dir}{os.pathsep}{backend_dir / 'tests'}"

    script = "\n".join([
        "import json",
        "import conftest",
        "from dotenv import load_dotenv",
        "load_dotenv()",
        "from app import db as app_db",
        "print(json.dumps({",
        "    'DATABASE_URL': app_db.DATABASE_URL,",
        "    'DATABASE_URL_MIGRATE': app_db.DATABASE_URL_MIGRATE,",
        "    'get_migration_url': app_db.get_migration_url(),",
        "}))",
    ])
    proc = subprocess.run(
        [sys.executable, "-c", script],
        cwd=str(tmp_path),
        env=sub_env,
        capture_output=True,
        text=True,
        check=True,
    )
    info = json.loads(proc.stdout.strip().splitlines()[-1])
    assert info["DATABASE_URL"].startswith("sqlite:///")
    assert info["DATABASE_URL_MIGRATE"] == info["DATABASE_URL"]
    assert info["get_migration_url"] == info["DATABASE_URL"]
    assert "real/prod" not in info["DATABASE_URL_MIGRATE"]
    assert "real/prod" not in info["get_migration_url"]
