import json
import logging
import os
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

from sqlalchemy.dialects import postgresql

from app.db import Base, get_migration_url
from tests.conftest import cleanup_non_sqlite_test_db


BACKEND_DIR = Path(__file__).resolve().parent.parent


def _run_prod_script(db_path: Path, uploads_dir: Path, extra_env: dict[str, str], code: str) -> subprocess.CompletedProcess:
    env = os.environ.copy()
    env.update({
        "DATABASE_URL": f"sqlite:///{db_path.as_posix()}",
        "CMMS_UPLOADS": str(uploads_dir),
        "CMMS_ENV": "production",
        "CMMS_SECRET": "prod-bootstrap-strong-secret-min-32-chars",
        "CORS_ORIGINS": "https://cmms.example.com",
        "CMMS_RATE_LIMIT_DISABLED": "1",
        "CMMS_PBKDF2_ITERATIONS": "1000",
        "CMMS_PM_SCHEDULER_DISABLED": "1",
    })
    for k in ("CMMS_SEED_DEMO", "CMMS_ADMIN_EMAIL", "CMMS_ADMIN_PASSWORD", "DATABASE_URL_MIGRATE"):
        env.pop(k, None)
    env.update(extra_env)
    return subprocess.run(
        [sys.executable, "-c", code],
        cwd=str(BACKEND_DIR),
        env=env,
        capture_output=True,
        text=True,
    )


def test_production_missing_admin_env_refuses_startup(tmp_path):
    db_path = tmp_path / "prod_missing.db"
    up_dir = tmp_path / "uploads"
    res = _run_prod_script(
        db_path,
        up_dir,
        {},
        "from fastapi.testclient import TestClient\nfrom app.main import app\nwith TestClient(app) as c:\n    pass\n",
    )
    assert res.returncode != 0
    combined = res.stdout + res.stderr
    assert "CMMS_ADMIN_EMAIL" in combined and "CMMS_ADMIN_PASSWORD" in combined


def test_production_weak_admin_password_refuses_and_not_logged(tmp_path):
    db_path = tmp_path / "prod_weak.db"
    up_dir = tmp_path / "uploads"
    secret_pw = "short99!"
    res = _run_prod_script(
        db_path,
        up_dir,
        {"CMMS_ADMIN_EMAIL": "boss@plant.example", "CMMS_ADMIN_PASSWORD": secret_pw},
        "from fastapi.testclient import TestClient\nfrom app.main import app\nwith TestClient(app) as c:\n    pass\n",
    )
    assert res.returncode != 0
    combined = res.stdout + res.stderr
    assert "password policy" in combined.lower()
    assert secret_pw not in combined


def test_production_bootstrap_no_demo_forced_reset_and_idempotent_restart(tmp_path):
    db_path = tmp_path / "prod_boot.db"
    up_dir = tmp_path / "uploads"
    init_pw = "ProdInitSecret99!"
    boot1_code = """
import json
from fastapi.testclient import TestClient
from sqlalchemy import select
from app.main import app
from app.db import SessionLocal
from app import models as m

with TestClient(app) as c:
    with SessionLocal() as db:
        emails = sorted(u.email for u in db.scalars(select(m.User)).all())
        assert emails == ["boss@plant.example"], f"Unexpected seeded users: {emails}"
        assert not any(e.endswith("@cmms.test") for e in emails)
        assert db.query(m.Asset).count() == 0
        assert db.query(m.FailureCode).count() >= 5
        assert db.query(m.CustomRole).count() >= 5
        assert db.query(m.SecuritySettings).count() == 1

    # Demo user and super@cmms.test alias must fail
    r_demo = c.post("/api/login", json={"email": "superadmin@cmms.test", "password": "SuperAdmin@123"})
    assert r_demo.status_code == 401
    r_alias = c.post("/api/login", json={"email": "super@cmms.test", "password": "ProdInitSecret99!"})
    assert r_alias.status_code == 401

    # Bootstrapped admin logs in and must reset password before accessing protected endpoints
    r_login = c.post("/api/login", json={"email": "boss@plant.example", "password": "ProdInitSecret99!"})
    assert r_login.status_code == 200, r_login.text
    body = r_login.json()
    assert body["user"].get("must_reset_password") is True
    assert body.get("reason") == "temp_password"
    headers = {"Authorization": f"Bearer {body['token']}"}

    r_blocked = c.get("/api/assets", headers=headers)
    assert r_blocked.status_code == 403
    assert r_blocked.json()["code"] == "password_reset_required"

    r_reset = c.post(
        "/api/auth/reset-password",
        headers=headers,
        json={"current_password": "ProdInitSecret99!", "new_password": "RotatedStrongPass2026!"},
    )
    assert r_reset.status_code == 200, r_reset.text

    r_ok = c.get("/api/assets", headers=headers)
    assert r_ok.status_code == 200
    print(json.dumps({"ok": True}))
"""
    res1 = _run_prod_script(
        db_path,
        up_dir,
        {"CMMS_ADMIN_EMAIL": "boss@plant.example", "CMMS_ADMIN_PASSWORD": init_pw},
        boot1_code,
    )
    assert res1.returncode == 0, res1.stderr + "\n" + res1.stdout
    assert init_pw not in (res1.stdout + res1.stderr)

    # Restart on existing DB WITHOUT CMMS_ADMIN_* (and even with different admin env if set):
    # must succeed, must NOT create a second admin, and must NOT re-add @cmms.test demo accounts.
    boot2_code = """
from fastapi.testclient import TestClient
from sqlalchemy import select
from app.main import app
from app.db import SessionLocal
from app import models as m

with TestClient(app) as c:
    with SessionLocal() as db:
        emails = [u.email for u in db.scalars(select(m.User)).all()]
        assert emails == ["boss@plant.example"], f"Restart altered users: {emails}"
    r = c.post("/api/login", json={"email": "boss@plant.example", "password": "RotatedStrongPass2026!"})
    assert r.status_code == 200
    assert not r.json()["user"].get("must_reset_password")
    assert c.post("/api/login", json={"email": "tech@cmms.test", "password": "Tech@123"}).status_code == 401
"""
    res2 = _run_prod_script(
        db_path,
        up_dir,
        {"CMMS_ADMIN_EMAIL": "second@plant.example", "CMMS_ADMIN_PASSWORD": "AnotherStrongPassword99"},
        boot2_code,
    )
    assert res2.returncode == 0, res2.stderr + "\n" + res2.stdout


def test_production_with_cmms_seed_demo_1_seeds_and_logs_warning(tmp_path):
    db_path = tmp_path / "prod_demo.db"
    up_dir = tmp_path / "uploads"
    code = """
from fastapi.testclient import TestClient
from app.main import app

with TestClient(app) as c:
    r = c.post("/api/login", json={"email": "superadmin@cmms.test", "password": "SuperAdmin@123"})
    assert r.status_code == 200, r.text
"""
    res = _run_prod_script(db_path, up_dir, {"CMMS_SEED_DEMO": "1"}, code)
    assert res.returncode == 0, res.stderr + "\n" + res.stdout
    combined = res.stdout + res.stderr
    assert "SECURITY WARNING" in combined and "CMMS_SEED_DEMO=1" in combined


def test_database_url_migrate_normalized(monkeypatch):
    monkeypatch.setenv("DATABASE_URL_MIGRATE", "postgres://cmms_owner:pw@db:5432/sumant_cmms")
    assert get_migration_url() == "postgresql+psycopg2://cmms_owner:pw@db:5432/sumant_cmms"

    monkeypatch.delenv("DATABASE_URL_MIGRATE", raising=False)
    monkeypatch.setenv("DATABASE_URL", "postgresql://cmms_app:pw@db:5432/sumant_cmms")
    assert get_migration_url() == "postgresql+psycopg2://cmms_app:pw@db:5432/sumant_cmms"


def test_conftest_cleanup_guard_refuses_non_test_database_and_allows_test_ci(caplog):
    executed: list[str] = []

    class _DummyConn:
        def execute(self, stmt):
            executed.append(str(stmt))

    class _DummyEngine:
        def __init__(self, db_name: str):
            self.dialect = postgresql.dialect()
            self.url = SimpleNamespace(database=db_name)
            self.disposed = False

        def dispose(self):
            self.disposed = True

        @contextmanager
        def begin(self):
            yield _DummyConn()

    prod_eng = _DummyEngine("sumant_cmms")
    with caplog.at_level(logging.WARNING):
        ran = cleanup_non_sqlite_test_db(prod_eng, Base.metadata)
    assert ran is False
    assert executed == []
    assert prod_eng.disposed is False
    assert any("sumant_cmms" in rec.message for rec in caplog.records)

    ci_eng = _DummyEngine("cmms_ci")
    ran_ci = cleanup_non_sqlite_test_db(ci_eng, Base.metadata)
    assert ran_ci is True
    assert ci_eng.disposed is True
    assert len(executed) == 1 and "TRUNCATE TABLE" in executed[0]
