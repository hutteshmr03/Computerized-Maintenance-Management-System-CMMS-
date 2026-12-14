import os
import tempfile

# Use a throwaway database, upload folder, strong JWT secret, and disable global auth rate limit for tests.
_tmp = tempfile.mkdtemp()
os.environ.setdefault("DATABASE_URL", f"sqlite:///{_tmp}/test.db")
os.environ.setdefault("CMMS_UPLOADS", f"{_tmp}/uploads")
os.environ.setdefault("CMMS_SECRET", "test-suite-strong-hmac-secret-minimum-32-chars")
os.environ.setdefault("CMMS_RATE_LIMIT_DISABLED", "1")
os.environ.setdefault("CMMS_PBKDF2_ITERATIONS", "1000")
os.environ.setdefault("CMMS_PM_SCHEDULER_DISABLED", "1")

import logging
import pytest
from fastapi.testclient import TestClient

from sqlalchemy import text

from app.db import Base, IS_SQLITE, engine
from app.main import app

_conftest_logger = logging.getLogger("cmms.tests.conftest")


def cleanup_non_sqlite_test_db(target_engine, base_metadata) -> bool:
    """Truncate/delete non-SQLite test rows only when database name contains 'test' or 'ci'."""
    if target_engine.dialect.name == "sqlite":
        return False
    db_name = (target_engine.url.database or "").strip().lower()
    if "test" not in db_name and "ci" not in db_name:
        _conftest_logger.warning(
            "Refusing post-test DB cleanup: database %r does not contain 'test' or 'ci'.",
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
