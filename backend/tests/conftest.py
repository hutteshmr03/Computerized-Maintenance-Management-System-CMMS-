import os
import re
import sys
import tempfile
from urllib.parse import urlparse

# Ensure `from conftest import ...` and `from tests.conftest import ...` reuse the single loaded module.
sys.modules.setdefault("conftest", sys.modules[__name__])
sys.modules.setdefault("tests.conftest", sys.modules[__name__])

_TEST_PG_DB_RE = re.compile(r"^(.*_)?(test|ci)(_.*)?$")


def is_safe_test_db_name(db_name: str | None) -> bool:
    """Accept a non-SQLite database name only when 'test' or 'ci' appears as a whole underscore-delimited word."""
    clean = (db_name or "").strip().lower()
    return bool(clean and _TEST_PG_DB_RE.fullmatch(clean))


def _validate_non_cmms_db(url: str) -> None:
    parsed = urlparse(url)
    db_path = (parsed.path or "").replace("\\", "/")
    if os.path.basename(db_path).lower() == "cmms.db":
        raise RuntimeError(f"Aborting test run: resolved DATABASE_URL must never point to cmms.db ({url!r}).")


def resolve_test_database_url(raw_url: str | None, temp_dir: str) -> str:
    """Resolve an isolated test DATABASE_URL, allowing only test/ci PostgreSQL DBs or a temp SQLite file."""
    cleaned = (raw_url or "").strip()
    if cleaned.lower().startswith(("postgres://", "postgresql://", "postgresql+")):
        db_name = (urlparse(cleaned).path or "").lstrip("/").strip().lower()
        if not is_safe_test_db_name(db_name):
            raise RuntimeError(
                f"Refusing to run tests against non-test PostgreSQL database {db_name!r}; "
                "database name must match ^(.*_)?(test|ci)(_.*)?$."
            )
        resolved = cleaned
    else:
        resolved = f"sqlite:///{temp_dir}/test.db"
    _validate_non_cmms_db(resolved)
    return resolved


# Use a throwaway database, upload folder, strong JWT secret, and disable global auth rate limit for tests.
_tmp = tempfile.mkdtemp()
_resolved_database_url = resolve_test_database_url(os.environ.get("DATABASE_URL"), _tmp)
_validate_non_cmms_db(_resolved_database_url)
os.environ["DATABASE_URL"] = _resolved_database_url
os.environ["DATABASE_URL_MIGRATE"] = ""
os.environ["CMMS_UPLOADS"] = f"{_tmp}/uploads"
os.environ["CMMS_SECRET"] = "test-suite-strong-hmac-secret-minimum-32-chars"
os.environ["CMMS_RATE_LIMIT_DISABLED"] = "1"
os.environ["CMMS_PBKDF2_ITERATIONS"] = "1000"
os.environ["CMMS_PM_SCHEDULER_DISABLED"] = "1"

import logging
import pytest
from fastapi.testclient import TestClient

from sqlalchemy import text

from app.db import Base, IS_SQLITE, engine
from app.main import app

_conftest_logger = logging.getLogger("cmms.tests.conftest")


def cleanup_non_sqlite_test_db(target_engine, base_metadata) -> bool:
    """Truncate/delete non-SQLite test rows only when database name passes is_safe_test_db_name."""
    if target_engine.dialect.name == "sqlite":
        return False
    db_name = (target_engine.url.database or "").strip().lower()
    if not is_safe_test_db_name(db_name):
        _conftest_logger.warning(
            "Refusing post-test DB cleanup: database %r does not match ^(.*_)?(test|ci)(_.*)?$.",
            target_engine.url.database,
        )
        return False
    target_engine.dispose()
    preparer = target_engine.dialect.identifier_preparer
    table_names = ", ".join(preparer.quote(t.name) for t in reversed(base_metadata.sorted_tables))
    if table_names:
        with target_engine.begin() as conn:
            if target_engine.dialect.name == "postgresql":
                conn.execute(text(f"TRUNCATE TABLE {table_names} RESTART IDENTITY CASCADE"))
            else:
                for t in reversed(base_metadata.sorted_tables):
                    conn.execute(t.delete())
    return True


@pytest.fixture(scope="session")
def client():
    try:
        with TestClient(app) as c:
            yield c
    finally:
        # Clean test rows after a non-SQLite test session so consecutive runs
        # on the same Postgres/MySQL DB start from a clean slate while preserving schema.
        if os.getenv("CMMS_ENV") == "test" and not IS_SQLITE:
            cleanup_non_sqlite_test_db(engine, Base.metadata)


def login(client, email, password):
    r = client.post("/api/login", json={"email": email, "password": password})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['token']}"}


@pytest.fixture(scope="session")
def superadmin(client):
    return login(client, "superadmin@cmms.test", "SuperAdmin@123")


@pytest.fixture(scope="session")
def planthead(client):
    return login(client, "planthead@cmms.test", "PlantHead@123")


@pytest.fixture(scope="session")
def manager(client):
    return login(client, "manager@cmms.test", "Manager@123")


@pytest.fixture(scope="session")
def admin(client, superadmin):
    # Backward compatibility fixture alias pointing to Super Admin
    return superadmin


@pytest.fixture(scope="session")
def engineer(client):
    return login(client, "engineer@cmms.test", "Engineer@123")


@pytest.fixture(scope="session")
def planner(client, engineer):
    # Backward compatibility fixture alias pointing to Maintenance Engineer
    return engineer


@pytest.fixture(scope="session")
def tech(client):
    return login(client, "tech@cmms.test", "Tech@123")


@pytest.fixture(scope="session")
def ceo(client, planthead):
    # Backward compatibility fixture alias pointing to Plant Head
    return planthead


@pytest.fixture(scope="session")
def store(client):
    return login(client, "store@cmms.test", "Store@123")


@pytest.fixture(scope="session")
def production(client):
    return login(client, "production@cmms.test", "Prod@123")


@pytest.fixture(scope="session")
def purchase(client):
    return login(client, "purchase@cmms.test", "Purchase@123")


@pytest.fixture(scope="session")
def auditor(client):
    return login(client, "auditor@cmms.test", "Audit@123")
