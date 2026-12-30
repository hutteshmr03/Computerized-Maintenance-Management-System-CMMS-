"""Regression tests for Admin plant assignment defaults, persistence, restart safety, and org isolation."""
import os
import subprocess
import sys
import uuid
from pathlib import Path

import pytest
from sqlalchemy import create_engine, select

from app import models as m
from app.db import IS_SQLITE, SessionLocal
from app.seed import get_org_default_site_names
from tests.conftest import login

DEMO_ADMIN = ("superadmin@cmms.test", "SuperAdmin@123")


BACKEND_DIR = Path(__file__).resolve().parent.parent
BUILTIN_THREE_PLANTS = [
    "Plant A - Heavy Machinery & Power",
    "Plant B - Precision Assembly & Packaging",
    "Central Logistics Hub",
]


def _run_isolated_sqlite_script(db_path: Path, uploads_dir: Path, code: str, extra_env: dict[str, str] | None = None):
    env = os.environ.copy()
    env.update({
        "DATABASE_URL": f"sqlite:///{db_path.as_posix()}",
        "DATABASE_URL_MIGRATE": "",
        "CMMS_UPLOADS": str(uploads_dir),
        "CMMS_ENV": "production",
        "CMMS_SEED_DEMO": "1",
        "CMMS_SECRET": "admin-plant-persist-secret-min-32-chars",
        "CORS_ORIGINS": "https://cmms.example.com",
        "CMMS_RATE_LIMIT_DISABLED": "1",
        "CMMS_PBKDF2_ITERATIONS": "1000",
        "CMMS_PM_SCHEDULER_DISABLED": "1",
    })
    if extra_env:
        env.update(extra_env)
    res = subprocess.run(
        [sys.executable, "-c", code],
        cwd=str(BACKEND_DIR),
        env=env,
        capture_output=True,
        text=True,
    )
    assert res.returncode == 0, f"Subprocess failed:\nSTDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}"
    return res


def test_fresh_demo_admin_receives_all_three_built_in_plants_and_other_roles_unchanged(client):
    admin = login(client, *DEMO_ADMIN)
    me = client.get("/api/me", headers=admin).json()
    assert me["locations"] == BUILTIN_THREE_PLANTS

    users = client.get("/api/admin/users?limit=100", headers=admin).json()
    by_email = {u["email"]: u for u in users}
    assert by_email["superadmin@cmms.test"]["locations"] == BUILTIN_THREE_PLANTS
    assert by_email["planthead@cmms.test"]["locations"] == ["Plant A", "Plant B"]
    assert by_email["quality@cmms.test"]["locations"] == ["Plant A", "Plant B"]
    assert by_email["manager@cmms.test"]["locations"] == ["Plant A"]
    assert by_email["tech@cmms.test"]["locations"] == ["Plant A"]


def test_get_org_default_site_names_is_dynamic_and_org_scoped(client):
    with SessionLocal() as db:
        org2 = m.Organization(code=f"ORG-DYN-{uuid.uuid4().hex[:5]}", name="Dynamic Site Org", domain="dyn.test")
        db.add(org2)
        db.flush()
        s_active_1 = m.Site(organization_id=org2.id, code=f"DYN-01-{uuid.uuid4().hex[:4]}", name="Alpha Foundry", is_active=True)
        s_active_2 = m.Site(organization_id=org2.id, code=f"DYN-02-{uuid.uuid4().hex[:4]}", name="Beta Machining", is_active=True)
        s_inactive = m.Site(organization_id=org2.id, code=f"DYN-03-{uuid.uuid4().hex[:4]}", name="Closed Shed", is_active=False)
        db.add_all([s_active_1, s_active_2, s_inactive])
        db.flush()

        names = get_org_default_site_names(db, org2.id)
        assert names == ["Alpha Foundry", "Beta Machining"]
        assert "Closed Shed" not in names
        assert "Plant A - Heavy Machinery & Power" not in names
        db.rollback()


def test_admin_plant_selection_persists_across_relogin_and_subsets(client):
    admin_hdr = login(client, *DEMO_ADMIN)
    admin_id = client.get("/api/me", headers=admin_hdr).json()["id"]
    try:
        # 1. Select 1 plant and verify consistency across PUT, GET /api/admin/users, GET /api/me, and new login
        r1 = client.put(f"/api/admin/users/{admin_id}", headers=admin_hdr, json={"locations": ["Central Logistics Hub"]})
        assert r1.status_code == 200, r1.text
        assert r1.json()["locations"] == ["Central Logistics Hub"]

        admin_hdr2 = login(client, *DEMO_ADMIN)
        assert client.get("/api/me", headers=admin_hdr2).json()["locations"] == ["Central Logistics Hub"]
        listed1 = next(u for u in client.get("/api/admin/users?limit=100", headers=admin_hdr2).json() if u["id"] == admin_id)
        assert listed1["locations"] == ["Central Logistics Hub"]

        # 2. Select 2 plants
        two_plants = ["Plant A - Heavy Machinery & Power", "Central Logistics Hub"]
        r2 = client.put(f"/api/admin/users/{admin_id}", headers=admin_hdr2, json={"locations": two_plants})
        assert r2.status_code == 200, r2.text
        assert r2.json()["locations"] == two_plants

        admin_hdr3 = login(client, *DEMO_ADMIN)
        assert client.get("/api/me", headers=admin_hdr3).json()["locations"] == two_plants
        listed2 = next(u for u in client.get("/api/admin/users?limit=100", headers=admin_hdr3).json() if u["id"] == admin_id)
        assert listed2["locations"] == two_plants

        # 3. Select all 3 plants
        r3 = client.put(f"/api/admin/users/{admin_id}", headers=admin_hdr3, json={"locations": BUILTIN_THREE_PLANTS})
        assert r3.status_code == 200, r3.text
        admin_hdr4 = login(client, *DEMO_ADMIN)
        assert client.get("/api/me", headers=admin_hdr4).json()["locations"] == BUILTIN_THREE_PLANTS
    finally:
        client.put(f"/api/admin/users/{admin_id}", headers=admin_hdr, json={"locations": BUILTIN_THREE_PLANTS})


def test_cross_org_plant_assignment_blocked_and_custom_roles_preserved(client):
    admin_hdr = login(client, *DEMO_ADMIN)
    tag = uuid.uuid4().hex[:6]

    # Create a custom role with existing permissions
    role_name = f"plant_auditor_{tag}"
    cr_res = client.post(
        "/api/roles",
        headers=admin_hdr,
        json={"name": role_name, "display_name": f"Plant Auditor {tag}", "privileges": ["asset.view", "report.view"]},
    )
    assert cr_res.status_code == 201, cr_res.text

    # Create a second org with its own site
    org2 = client.post(
        "/api/organizations",
        headers=admin_hdr,
        json={"code": f"ORG2-{tag.upper()}", "name": f"Other Org {tag}"},
    ).json()
    other_site_name = f"Zzz External Plant {tag}"
    site2_res = client.post(
        "/api/sites",
        headers=admin_hdr,
        json={"organization_id": org2["id"], "code": f"EXT-{tag.upper()}", "name": other_site_name},
    )
    assert site2_res.status_code == 201, site2_res.text

    # Create user in org 1 with valid plant + custom role
    u_res = client.post(
        "/api/admin/users",
        headers=admin_hdr,
        json={
            "full_name": f"Plant User {tag}",
            "username": f"plantuser_{tag}",
            "email": f"plantuser_{tag}@cmms.test",
            "password": "PlantUserPass@123",
            "role": role_name,
            "locations": ["Plant A - Heavy Machinery & Power"],
        },
    )
    assert u_res.status_code == 201, u_res.text
    uid = u_res.json()["id"]

    try:
        # Cross-org site on update -> 403
        cross_put = client.put(
            f"/api/admin/users/{uid}",
            headers=admin_hdr,
            json={"locations": [other_site_name]},
        )
        assert cross_put.status_code == 403, cross_put.text

        # Cross-org site on create -> 403
        cross_post = client.post(
            "/api/admin/users",
            headers=admin_hdr,
            json={
                "full_name": f"Cross User {tag}",
                "username": f"cross_{tag}",
                "email": f"cross_{tag}@cmms.test",
                "password": "PlantUserPass@123",
                "role": "technician",
                "locations": [other_site_name],
            },
        )
        assert cross_post.status_code == 403, cross_post.text

        # Unknown plant -> 422
        bad_put = client.put(
            f"/api/admin/users/{uid}",
            headers=admin_hdr,
            json={"locations": ["Nonexistent Ghost Plant"]},
        )
        assert bad_put.status_code == 422, bad_put.text

        # Custom role & its permissions remain completely intact and original assignment unchanged
        roles = client.get("/api/roles", headers=admin_hdr).json()
        cr_loaded = next(r for r in roles if r["name"] == role_name)
        assert cr_loaded["privileges"] == ["asset.view", "report.view"]
        u_loaded = next(u for u in client.get("/api/admin/users?limit=100", headers=admin_hdr).json() if u["id"] == uid)
        assert u_loaded["locations"] == ["Plant A - Heavy Machinery & Power"]
    finally:
        client.delete(f"/api/admin/users/{uid}?permanent=true", headers=admin_hdr)
        client.delete(f"/api/roles/{cr_res.json()['id']}", headers=admin_hdr)
        with SessionLocal() as db:
            for loc_row in db.scalars(select(m.Location).where(m.Location.organization_id == org2["id"])).all():
                db.delete(loc_row)
            for site_row in db.scalars(select(m.Site).where(m.Site.organization_id == org2["id"])).all():
                db.delete(site_row)
            for al_row in db.scalars(select(m.AuditLog).where(m.AuditLog.organization_id == org2["id"])).all():
                db.delete(al_row)
            org_row = db.get(m.Organization, org2["id"])
            if org_row:
                db.delete(org_row)
            db.commit()


@pytest.mark.skipif(not IS_SQLITE, reason="SQLite subprocess restart persistence check uses temp SQLite file")
def test_admin_plant_selections_and_custom_roles_survive_backend_restart_with_same_db(tmp_path):
    """Verify startup with CMMS_SEED_DEMO=1 never overwrites saved Admin subsets or custom roles."""
    db_path = tmp_path / "restart_persist.db"
    up_dir = tmp_path / "uploads"

    # Boot 1: fresh DB -> Admin gets all 3 plants; create custom role; save Admin subset to 1 plant
    boot1 = """
from fastapi.testclient import TestClient
from app.main import app

with TestClient(app) as c:
    r_login = c.post("/api/login", json={"email": "superadmin@cmms.test", "password": "SuperAdmin@123"})
    assert r_login.status_code == 200
    admin = r_login.json()["user"]
    hdr = {"Authorization": f"Bearer {r_login.json()['token']}"}
    assert admin["locations"] == [
        "Plant A - Heavy Machinery & Power",
        "Plant B - Precision Assembly & Packaging",
        "Central Logistics Hub",
    ]
    assert c.post("/api/roles", headers=hdr, json={
        "name": "restart_custom_role",
        "display_name": "Restart Custom Role",
        "privileges": ["asset.view", "job.view"],
    }).status_code == 201
    r_upd = c.put(f"/api/admin/users/{admin['id']}", headers=hdr, json={"locations": ["Central Logistics Hub"]})
    assert r_upd.status_code == 200
"""
    _run_isolated_sqlite_script(db_path, up_dir, boot1)

    # Boot 2 (restart on same DB with CMMS_SEED_DEMO=1): saved 1-plant selection must NOT be overwritten
    boot2 = """
from fastapi.testclient import TestClient
from app.main import app

with TestClient(app) as c:
    r_login = c.post("/api/login", json={"email": "superadmin@cmms.test", "password": "SuperAdmin@123"})
    assert r_login.status_code == 200
    admin = r_login.json()["user"]
    hdr = {"Authorization": f"Bearer {r_login.json()['token']}"}
    assert admin["locations"] == ["Central Logistics Hub"]
    assert c.get("/api/me", headers=hdr).json()["locations"] == ["Central Logistics Hub"]
    roles = {r["name"]: r for r in c.get("/api/roles", headers=hdr).json()}
    assert roles["restart_custom_role"]["privileges"] == ["asset.view", "job.view"]

    # Switch to 2 plants
    two = ["Plant A - Heavy Machinery & Power", "Central Logistics Hub"]
    assert c.put(f"/api/admin/users/{admin['id']}", headers=hdr, json={"locations": two}).status_code == 200
"""
    _run_isolated_sqlite_script(db_path, up_dir, boot2)

    # Boot 3: saved 2-plant selection survives, then switch to all 3 and test missing-admin backfill
    boot3 = """
from sqlalchemy import select
from fastapi.testclient import TestClient
from app.main import app
from app.db import SessionLocal
from app import models as m

with TestClient(app) as c:
    r_login = c.post("/api/login", json={"email": "superadmin@cmms.test", "password": "SuperAdmin@123"})
    assert r_login.status_code == 200
    admin = r_login.json()["user"]
    hdr = {"Authorization": f"Bearer {r_login.json()['token']}"}
    assert admin["locations"] == ["Plant A - Heavy Machinery & Power", "Central Logistics Hub"]
    tech = next(u for u in c.get("/api/admin/users?limit=100", headers=hdr).json() if u["email"] == "tech@cmms.test")
    assert tech["locations"] == ["Plant A"]

    all3 = ["Plant A - Heavy Machinery & Power", "Plant B - Precision Assembly & Packaging", "Central Logistics Hub"]
    assert c.put(f"/api/admin/users/{admin['id']}", headers=hdr, json={"locations": all3}).status_code == 200

    # Delete admin row directly so Boot 4 simulates missing demo Admin backfill when has_users=True
    with SessionLocal() as db:
        u = db.scalar(select(m.User).where(m.User.id == admin["id"]))
        db.delete(u)
        db.commit()
"""
    _run_isolated_sqlite_script(db_path, up_dir, boot3)

    # Boot 4: backfilled demo Admin gets all 3 org-scoped Site names dynamically, existing users stay intact
    boot4 = """
from fastapi.testclient import TestClient
from app.main import app

with TestClient(app) as c:
    r_login = c.post("/api/login", json={"email": "superadmin@cmms.test", "password": "SuperAdmin@123"})
    assert r_login.status_code == 200
    admin = r_login.json()["user"]
    assert admin["locations"] == [
        "Plant A - Heavy Machinery & Power",
        "Plant B - Precision Assembly & Packaging",
        "Central Logistics Hub",
    ]
"""
    _run_isolated_sqlite_script(db_path, up_dir, boot4)


def test_sqlite_migration_verification_helper(tmp_path):
    """Verify verify_counts_and_fks detects matching tables/FKs cleanly."""
    repo_root = BACKEND_DIR.parent
    if str(repo_root) not in sys.path:
        sys.path.insert(0, str(repo_root))
    from scripts.migrate_sqlite_to_postgres import verify_counts_and_fks

    src_path = tmp_path / "src.db"
    dst_path = tmp_path / "dst.db"
    src_eng = create_engine(f"sqlite:///{src_path.as_posix()}")
    dst_eng = create_engine(f"sqlite:///{dst_path.as_posix()}")
    try:
        m.Base.metadata.create_all(src_eng)
        m.Base.metadata.create_all(dst_eng)
        counts, errors = verify_counts_and_fks(src_eng, dst_eng)
        assert errors == []
        assert "users" in counts and counts["users"] == (0, 0)
    finally:
        src_eng.dispose()
        dst_eng.dispose()
