"""Verify test database isolation and safety guards in conftest.py."""
from __future__ import annotations

import os
from urllib.parse import urlparse

import pytest

from app import db as app_db
from conftest import resolve_test_database_url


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
        db_name = (app_db.engine.url.database or "").strip().lower()
        assert "test" in db_name or "ci" in db_name

    # Pre-set SQLite URL (including cmms.db) is unconditionally overridden to temp test.db
    overridden = resolve_test_database_url("sqlite:///C:/repo/backend/cmms.db", "/tmp/pytest-safe")
    assert overridden == "sqlite:////tmp/pytest-safe/test.db"

    # Non-test PostgreSQL DB is rejected; test/ci PostgreSQL DBs are honoured
    with pytest.raises(RuntimeError, match="non-test PostgreSQL"):
        resolve_test_database_url("postgresql://user:pw@localhost:5432/cmms_prod", "/tmp/pytest-safe")
    assert (
        resolve_test_database_url("postgresql://cmms_owner:pw@127.0.0.1:5432/cmms_ci", "/tmp/pytest-safe")
        == "postgresql://cmms_owner:pw@127.0.0.1:5432/cmms_ci"
    )
    assert (
        resolve_test_database_url("postgresql://u:p@127.0.0.1:5432/cmms_test", "/tmp/pytest-safe")
        == "postgresql://u:p@127.0.0.1:5432/cmms_test"
    )
