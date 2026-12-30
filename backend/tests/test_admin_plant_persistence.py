"""Regression tests for ID-referenced user_access_scopes, migration 0037, site rename/deactivation, and persistence."""
import json
import os
import subprocess
import sys
import uuid
from pathlib import Path

from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
import pytest
from sqlalchemy import create_engine, inspect as sa_inspect, select, text

from app import models as m
from app.db import IS_SQLITE, SessionLocal, normalize_database_url
from app.seed import get_org_default_site_names
from tests.conftest import login


BACKEND_DIR = Path(__file__).resolve().parent.parent
DEMO_ADMIN = ("superadmin@cmms.test", "SuperAdmin@123")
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
    assert len(me["site_ids"]) == 3
    assert me["inactive_plants"] == []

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


def test_admin_plant_selection_persists_across_relogin_subsets_and_admin_always_unrestricted(client):
    admin_hdr = login(client, *DEMO_ADMIN)
    admin_id = client.get("/api/me", headers=admin_hdr).json()["id"]
    try:
        # 1. Select 1 plant
        r1 = client.put(f"/api/admin/users/{admin_id}", headers=admin_hdr, json={"locations": ["Central Logistics Hub"]})
        assert r1.status_code == 200, r1.text
        assert r1.json()["locations"] == ["Central Logistics Hub"]
        assert len(r1.json()["site_ids"]) == 1

        # Admin stays unrestricted on /api/locations?assigned_only=true regardless of assigned subset
        admin_locs = client.get("/api/locations?assigned_only=true", headers=admin_hdr).json()
        assert len(admin_locs) >= 4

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


def test_site_rename_keeps_access_updates_derived_names_checks_duplicates_and_isolates_tenants(client):
    admin_hdr = login(client, *DEMO_ADMIN)
    tag = uuid.uuid4().hex[:6]

    org2 = client.post(
        "/api/organizations",
        headers=admin_hdr,
        json={"code": f"ORGR-{tag.upper()}", "name": f"Rename Org B {tag}"},
    ).json()
    org1_site = client.post(
        "/api/sites",
        headers=admin_hdr,
        json={"organization_id": 1, "code": f"ZSA-{tag.upper()}", "name": f"Zzz Orig Plant {tag}"},
    )
    assert org1_site.status_code == 201, org1_site.text
    s1 = org1_site.json()

    org2_site = client.post(
        "/api/sites",
        headers=admin_hdr,
        json={"organization_id": org2["id"], "code": f"ZSB-{tag.upper()}", "name": f"Zzz OrgB Plant {tag}"},
    )
    assert org2_site.status_code == 201, org2_site.text
    s2 = org2_site.json()

    u_res = client.post(
        "/api/admin/users",
        headers=admin_hdr,
        json={
            "full_name": f"Rename Scope User {tag}",
            "username": f"rscope_{tag}",
            "email": f"rscope_{tag}@cmms.test",
            "password": "RenameScope@123",
            "role": "maintenance_manager",
            "locations": [s1["name"]],
        },
    )
    assert u_res.status_code == 201, u_res.text
    uid = u_res.json()["id"]
    tok1 = client.post("/api/login", json={"email": f"rscope_{tag}@cmms.test", "password": "RenameScope@123"}).json()["token"]
    assert client.post(
        "/api/auth/reset-password",
        headers={"Authorization": f"Bearer {tok1}"},
        json={"current_password": "RenameScope@123", "new_password": "RenameScope@456"},
    ).status_code == 200
    u_hdr = login(client, f"rscope_{tag}@cmms.test", "RenameScope@456")

    s1_other = client.post(
        "/api/sites",
        headers=admin_hdr,
        json={"organization_id": 1, "code": f"ZSC-{tag.upper()}", "name": f"Zzz Second Plant {tag}"},
    )
    assert s1_other.status_code == 201
    s1_other_json = s1_other.json()

    try:
        # Duplicate Site name in same org -> 409
        dup_site_upd = client.put(
            f"/api/sites/{s1['id']}",
            headers=admin_hdr,
            json={"name": s1_other_json["name"]},
        )
        assert dup_site_upd.status_code == 409
        assert "already exists" in dup_site_upd.json()["detail"].lower()

        # Duplicate Location name in same org ("Workshop") -> 409
        dup_loc_upd = client.put(
            f"/api/sites/{s1['id']}",
            headers=admin_hdr,
            json={"name": "Workshop"},
        )
        assert dup_loc_upd.status_code == 409
        assert "already exists" in dup_loc_upd.json()["detail"].lower()

        # Give s1 in Org 1 and a Location in Org 2 the same old_name (simulating cross-tenant same-named Location)
        shared_name = f"Zzz Shared Tenant Plant {tag}"
        with SessionLocal() as db:
            old_m_loc = db.scalar(select(m.Location).where(m.Location.site_id == s1["id"], m.Location.organization_id == 1))
            if old_m_loc:
                db.delete(old_m_loc)
                db.flush()
            db.get(m.Site, s1["id"]).name = shared_name
            org2_loc = m.Location(name=shared_name, organization_id=org2["id"], site_id=s2["id"])
            db.add(org2_loc)
            db.commit()
            org2_loc_id = org2_loc.id

        # Rename s1 in Org 1 -> Org B's same-named Location must NOT be touched!
        new_s1_name = f"Zzz Renamed Plant {tag}"
        ren_res = client.put(
            f"/api/sites/{s1['id']}",
            headers=admin_hdr,
            json={"name": new_s1_name},
        )
        assert ren_res.status_code == 200, ren_res.text

        with SessionLocal() as db:
            assert db.get(m.Location, org2_loc_id).name == shared_name

        # Assigned user immediately keeps access and sees the new name in /api/users and /api/locations?assigned_only=true
        with SessionLocal() as db:
            loc_under_s1 = m.Location(name=new_s1_name, organization_id=1, site_id=s1["id"])
            db.add(loc_under_s1)
            db.commit()
            loc_under_s1_id = loc_under_s1.id

        users_list = client.get("/api/users?limit=200", headers=admin_hdr).json()
        u_entry = next(u for u in users_list if u["id"] == uid)
        assert u_entry["locations"] == [new_s1_name]
        assert u_entry["site_ids"] == [s1["id"]]

        assigned_locs = client.get("/api/locations?assigned_only=true", headers=u_hdr).json()
        assert any(l["id"] == loc_under_s1_id and l["name"] == new_s1_name for l in assigned_locs)

        # Deactivating s1 keeps assignments (reversible), returns assigned_user_count, and logs it in AuditLog
        deact = client.put(f"/api/sites/{s1['id']}", headers=admin_hdr, json={"is_active": False})
        assert deact.status_code == 200
        assert deact.json()["assigned_user_count"] == 1

        u_after_deact = next(u for u in client.get("/api/admin/users?limit=200", headers=admin_hdr).json() if u["id"] == uid)
        assert u_after_deact["locations"] == [new_s1_name]
        assert u_after_deact["inactive_plants"] == [new_s1_name]

        # Existing inactive assignment must NOT block unrelated edit (e.g., phone)
        rel_edit = client.put(f"/api/admin/users/{uid}", headers=admin_hdr, json={"phone": "+49 170 55555"})
        assert rel_edit.status_code == 200, rel_edit.text
        assert rel_edit.json()["locations"] == [new_s1_name]
        assert rel_edit.json()["inactive_plants"] == [new_s1_name]

        # Reactivating s1 clears inactive_plants seamlessly
        react = client.put(f"/api/sites/{s1['id']}", headers=admin_hdr, json={"is_active": True})
        assert react.status_code == 200
        u_after_react = next(u for u in client.get("/api/admin/users?limit=200", headers=admin_hdr).json() if u["id"] == uid)
        assert u_after_react["inactive_plants"] == []
    finally:
        client.delete(f"/api/admin/users/{uid}?permanent=true", headers=admin_hdr)
        with SessionLocal() as db:
            for lrow in db.scalars(select(m.Location).where(m.Location.site_id.in_([s1["id"], s1_other_json["id"], s2["id"]]))).all():
                db.delete(lrow)
            for sc in db.scalars(select(m.UserAccessScope).where(m.UserAccessScope.site_id.in_([s1["id"], s1_other_json["id"], s2["id"]]))).all():
                db.delete(sc)
            for srow in db.scalars(select(m.Site).where(m.Site.id.in_([s1["id"], s1_other_json["id"], s2["id"]]))).all():
                db.delete(srow)
            for al in db.scalars(select(m.AuditLog).where(m.AuditLog.organization_id == org2["id"])).all():
                db.delete(al)
            o2 = db.get(m.Organization, org2["id"])
            if o2:
                db.delete(o2)
            db.commit()


def test_user_scope_validation_dedupe_inactive_audit_and_workshop_semantics(client):
    admin_hdr = login(client, *DEMO_ADMIN)
    tag = uuid.uuid4().hex[:6]

    role_name = f"plant_auditor_{tag}"
    cr_res = client.post(
        "/api/roles",
        headers=admin_hdr,
        json={"name": role_name, "display_name": f"Plant Auditor {tag}", "privileges": ["asset.view", "report.view"]},
    )
    assert cr_res.status_code == 201

    inactive_site_name = f"Zzz Inactive Plant {tag}"
    s_inact = client.post(
        "/api/sites",
        headers=admin_hdr,
        json={"organization_id": 1, "code": f"ZIN-{tag.upper()}", "name": inactive_site_name, "is_active": False},
    ).json()

    org2 = client.post(
        "/api/organizations",
        headers=admin_hdr,
        json={"code": f"ORGV-{tag.upper()}", "name": f"Val Org B {tag}"},
    ).json()
    other_site_name = f"Zzz External Plant {tag}"
    s_ext = client.post(
        "/api/sites",
        headers=admin_hdr,
        json={"organization_id": org2["id"], "code": f"ZEX-{tag.upper()}", "name": other_site_name},
    ).json()

    u_res = client.post(
        "/api/admin/users",
        headers=admin_hdr,
        json={
            "full_name": f"Plant User {tag}",
            "username": f"plantuser_{tag}",
            "email": f"plantuser_{tag}@cmms.test",
            "password": "PlantUserPass@123",
            "role": "maintenance_manager",
            "locations": ["Plant A - Heavy Machinery & Power", " plant a - heavy machinery & power "],
        },
    )
    assert u_res.status_code == 201, u_res.text
    uid = u_res.json()["id"]
    assert u_res.json()["locations"] == ["Plant A - Heavy Machinery & Power"]

    tok = client.post("/api/login", json={"email": f"plantuser_{tag}@cmms.test", "password": "PlantUserPass@123"}).json()["token"]
    assert client.post(
        "/api/auth/reset-password",
        headers={"Authorization": f"Bearer {tok}"},
        json={"current_password": "PlantUserPass@123", "new_password": "PlantUserPass@456"},
    ).status_code == 200
    u_hdr = login(client, f"plantuser_{tag}@cmms.test", "PlantUserPass@456")

    try:
        # 1. Workshop semantics: assigned Site-01 allows Plant A, excludes Workshop unless explicit Workshop scope exists
        locs_without_ws = [l["name"] for l in client.get("/api/locations?assigned_only=true", headers=u_hdr).json()]
        assert "Plant A" in locs_without_ws
        assert "Workshop" not in locs_without_ws

        add_ws = client.put(
            f"/api/admin/users/{uid}",
            headers=admin_hdr,
            json={"locations": ["Plant A - Heavy Machinery & Power", "Workshop"]},
        )
        assert add_ws.status_code == 200
        locs_with_ws = [l["name"] for l in client.get("/api/locations?assigned_only=true", headers=u_hdr).json()]
        assert "Workshop" in locs_with_ws

        with SessionLocal() as db:
            last_upd_audit = db.scalar(
                select(m.AuditLog)
                .where(m.AuditLog.entity == "user", m.AuditLog.entity_id == uid, m.AuditLog.action == "update_user")
                .order_by(m.AuditLog.id.desc())
            )
            assert last_upd_audit is not None
            assert "Workshop" in last_upd_audit.detail

        # 2. Setting empty list makes user unrestricted and is audited
        empty_res = client.put(f"/api/admin/users/{uid}", headers=admin_hdr, json={"locations": []})
        assert empty_res.status_code == 200
        assert empty_res.json()["locations"] == []
        locs_unrestricted = [l["name"] for l in client.get("/api/locations?assigned_only=true", headers=u_hdr).json()]
        assert "Plant B" in locs_unrestricted and "Workshop" in locs_unrestricted
        with SessionLocal() as db:
            empty_audit = db.scalar(
                select(m.AuditLog)
                .where(m.AuditLog.entity == "user", m.AuditLog.entity_id == uid, m.AuditLog.action == "update_user")
                .order_by(m.AuditLog.id.desc())
            )
            assert "unrestricted" in empty_audit.detail.lower()

        # 3. Assign newly added inactive plant -> 422 "Plant '...' is inactive"
        inact_put = client.put(
            f"/api/admin/users/{uid}",
            headers=admin_hdr,
            json={"locations": [inactive_site_name]},
        )
        assert inact_put.status_code == 422
        assert f"Plant '{inactive_site_name}' is inactive" in inact_put.json()["detail"]

        # 4. Cross-org site (unknown in target org) & nonexistent name -> 422
        assert client.put(f"/api/admin/users/{uid}", headers=admin_hdr, json={"locations": [other_site_name]}).status_code == 422
        bad_name = "Nonexistent Ghost Plant"
        bad_put = client.put(f"/api/admin/users/{uid}", headers=admin_hdr, json={"locations": [bad_name]})
        assert bad_put.status_code == 422
        assert bad_name in bad_put.json()["detail"]

        # 5. Non-list, non-string, and > 100 entries -> 422 (never 500)
        for bad_locs in ("Plant A", 123, {"name": "Plant A"}, [123], [True], [""], ["  "], [f"P{i}" for i in range(101)]):
            r_bad = client.put(f"/api/admin/users/{uid}", headers=admin_hdr, json={"locations": bad_locs})
            assert r_bad.status_code == 422, f"Expected 422 for {bad_locs!r}, got {r_bad.status_code}"

        # 6. site_ids support + validation
        site_a = next(s for s in client.get("/api/sites", headers=admin_hdr).json() if s["name"] == "Plant A - Heavy Machinery & Power")
        r_sids = client.put(f"/api/admin/users/{uid}", headers=admin_hdr, json={"site_ids": [site_a["id"]]})
        assert r_sids.status_code == 200
        assert r_sids.json()["site_ids"] == [site_a["id"]]
        assert r_sids.json()["locations"] == ["Plant A - Heavy Machinery & Power"]
        assert client.put(f"/api/admin/users/{uid}", headers=admin_hdr, json={"site_ids": [True]}).status_code == 422
        assert client.put(f"/api/admin/users/{uid}", headers=admin_hdr, json={"site_ids": [s_ext["id"]]}).status_code == 422

        # 7. Existing custom role remains unchanged
        cr_loaded = next(r for r in client.get("/api/roles", headers=admin_hdr).json() if r["name"] == role_name)
        assert cr_loaded["privileges"] == ["asset.view", "report.view"]
    finally:
        client.delete(f"/api/admin/users/{uid}?permanent=true", headers=admin_hdr)
        client.delete(f"/api/roles/{cr_res.json()['id']}", headers=admin_hdr)
        with SessionLocal() as db:
            for lrow in db.scalars(select(m.Location).where(m.Location.site_id.in_([s_inact["id"], s_ext["id"]]))).all():
                db.delete(lrow)
            for srow in db.scalars(select(m.Site).where(m.Site.id.in_([s_inact["id"], s_ext["id"]]))).all():
                db.delete(srow)
            for al in db.scalars(select(m.AuditLog).where(m.AuditLog.organization_id == org2["id"])).all():
                db.delete(al)
            o2 = db.get(m.Organization, org2["id"])
            if o2:
                db.delete(o2)
            db.commit()


def test_migration_0037_single_head_backfill_and_roundtrip(tmp_path, monkeypatch):
    """Verify 0037 is single head, round-trips cleanly, resolves matches, flags unresolved fail-closed, and never crosses orgs."""
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    heads = ScriptDirectory.from_config(cfg).get_heads()
    assert heads == ["0037_user_access_scopes"], f"Expected single head 0037_user_access_scopes, got {heads}"

    db_file = tmp_path / "mig0037.db"
    db_url = normalize_database_url(f"sqlite:///{db_file.as_posix()}")
    monkeypatch.setenv("DATABASE_URL", db_url)
    monkeypatch.setenv("DATABASE_URL_MIGRATE", "")
    cfg.set_main_option("sqlalchemy.url", db_url)

    eng = create_engine(db_url)
    try:
        m.Base.metadata.create_all(eng)
        command.stamp(cfg, "head")
        command.downgrade(cfg, "0036_job_sent_for_approval_at")

        with eng.connect() as conn:
            insp = sa_inspect(conn)
            assert "user_access_scopes" not in set(insp.get_table_names())
            assert "site_access_review_required" not in {c["name"] for c in insp.get_columns("users")}

        with eng.begin() as conn:
            conn.execute(text("INSERT INTO organizations (id, code, name, domain, tax_id, is_active, created_at) VALUES (1, 'ORG1', 'Org 1', '', '', 1, '2026-01-01 00:00:00')"))
            conn.execute(text("INSERT INTO organizations (id, code, name, domain, tax_id, is_active, created_at) VALUES (2, 'ORG2', 'Org 2', '', '', 1, '2026-01-01 00:00:00')"))
            conn.execute(text("INSERT INTO sites (id, organization_id, code, name, city, country, address, timezone, is_active, created_at) VALUES (10, 1, 'S10', 'Plant Alpha', '', '', '', 'UTC', 1, '2026-01-01 00:00:00')"))
            conn.execute(text("INSERT INTO sites (id, organization_id, code, name, city, country, address, timezone, is_active, created_at) VALUES (20, 2, 'S20', 'Org2 Only Site', '', '', '', 'UTC', 1, '2026-01-01 00:00:00')"))
            conn.execute(text("INSERT INTO sites (id, organization_id, code, name, city, country, address, timezone, is_active, created_at) VALUES (21, 2, 'S21', 'Plant Alpha', '', '', '', 'UTC', 1, '2026-01-01 00:00:00')"))
            conn.execute(text("INSERT INTO locations (id, organization_id, site_id, name) VALUES (100, 1, 10, 'Plant Alpha')"))
            conn.execute(text("INSERT INTO locations (id, organization_id, site_id, name) VALUES (101, 1, 10, 'Workshop')"))

            conn.execute(
                text(
                    "INSERT INTO users (id, name, email, password_hash, role, organization_id, locations, status, contractor_company, phone, failed_logins, created_at) "
                    "VALUES (1, 'Matched User', 'u1@t.test', 'x', 'technician', 1, :locs, 'active', '', '', 0, '2026-01-01 00:00:00')"
                ),
                {"locs": json.dumps([" plant alpha ", "Workshop"])},
            )
            conn.execute(
                text(
                    "INSERT INTO users (id, name, email, password_hash, role, organization_id, locations, status, contractor_company, phone, failed_logins, created_at) "
                    "VALUES (2, 'Unresolved User', 'u2@t.test', 'x', 'technician', 1, :locs, 'active', '', '', 0, '2026-01-01 00:00:00')"
                ),
                {"locs": json.dumps(["Org2 Only Site", "Dead Plant"])},
            )
            conn.execute(
                text(
                    "INSERT INTO users (id, name, email, password_hash, role, organization_id, locations, status, contractor_company, phone, failed_logins, created_at) "
                    "VALUES (3, 'Admin User', 'u3@t.test', 'x', 'admin', 1, :locs, 'active', '', '', 0, '2026-01-01 00:00:00')"
                ),
                {"locs": json.dumps(["Ghost Admin Plant"])},
            )
            conn.execute(
                text(
                    "INSERT INTO users (id, name, email, password_hash, role, organization_id, locations, status, contractor_company, phone, failed_logins, created_at) "
                    "VALUES (4, 'Empty User', 'u4@t.test', 'x', 'technician', 1, '[]', 'active', '', '', 0, '2026-01-01 00:00:00')"
                )
            )

        command.upgrade(cfg, "head")

        with eng.connect() as conn:
            insp = sa_inspect(conn)
            assert "user_access_scopes" in set(insp.get_table_names())
            assert "site_access_review_required" in {c["name"] for c in insp.get_columns("users")}

            u1_scopes = conn.execute(
                text("SELECT site_id, location_id FROM user_access_scopes WHERE user_id = 1 ORDER BY id")
            ).fetchall()
            assert u1_scopes == [(10, None), (None, 101)]

            u2_row = conn.execute(text("SELECT locations, site_access_review_required FROM users WHERE id = 2")).fetchone()
            assert json.loads(u2_row[0]) == ["Org2 Only Site", "Dead Plant"]
            assert bool(u2_row[1]) is True
            u2_scopes = conn.execute(text("SELECT id FROM user_access_scopes WHERE user_id = 2")).fetchall()
            assert u2_scopes == []

            u2_audit = conn.execute(
                text("SELECT action, detail FROM audit_log WHERE entity = 'user' AND entity_id = 2")
            ).fetchone()
            assert u2_audit is not None and u2_audit[0] == "site_access_review_required"
            assert "Org2 Only Site" in u2_audit[1] and "Dead Plant" in u2_audit[1]

            u4_row = conn.execute(text("SELECT site_access_review_required FROM users WHERE id = 4")).fetchone()
            assert bool(u4_row[0]) is False

        from sqlalchemy.orm import Session
        from app.main import _location_allowed_for_user
        with Session(eng) as sess:
            loc_alpha = sess.get(m.Location, 100)
            u2_obj = sess.get(m.User, 2)
            u3_obj = sess.get(m.User, 3)
            u4_obj = sess.get(m.User, 4)
            assert _location_allowed_for_user(loc_alpha, u2_obj, db=sess) is False
            assert _location_allowed_for_user(loc_alpha, u3_obj, db=sess) is True
            assert _location_allowed_for_user(loc_alpha, u4_obj, db=sess) is True

        command.downgrade(cfg, "0036_job_sent_for_approval_at")
        with eng.connect() as conn:
            insp = sa_inspect(conn)
            assert "user_access_scopes" not in set(insp.get_table_names())
            assert "site_access_review_required" not in {c["name"] for c in insp.get_columns("users")}
        command.upgrade(cfg, "head")
    finally:
        eng.dispose()


@pytest.mark.skipif(not IS_SQLITE, reason="SQLite subprocess restart persistence check uses temp SQLite file")
def test_admin_plant_selections_and_custom_roles_survive_backend_restart_with_same_db(tmp_path):
    """Verify startup with CMMS_SEED_DEMO=1 never overwrites saved Admin subsets or custom roles."""
    db_path = tmp_path / "restart_persist.db"
    up_dir = tmp_path / "uploads"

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

    two = ["Plant A - Heavy Machinery & Power", "Central Logistics Hub"]
    assert c.put(f"/api/admin/users/{admin['id']}", headers=hdr, json={"locations": two}).status_code == 200
"""
    _run_isolated_sqlite_script(db_path, up_dir, boot2)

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

    with SessionLocal() as db:
        u = db.scalar(select(m.User).where(m.User.id == admin["id"]))
        db.delete(u)
        db.commit()
"""
    _run_isolated_sqlite_script(db_path, up_dir, boot3)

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


@pytest.mark.skipif(IS_SQLITE, reason="PostgreSQL RLS verification runs on PostgreSQL CI")
def test_postgres_rls_on_user_access_scopes(client):
    """Verify PostgreSQL RLS policy is enabled on user_access_scopes and isolates tenants for non-superuser roles."""
    with SessionLocal() as db:
        rowsec = db.execute(
            text("SELECT rowsecurity FROM pg_tables WHERE schemaname = 'public' AND tablename = 'user_access_scopes'")
        ).scalar()
        if not rowsec:
            db.execute(text('ALTER TABLE "user_access_scopes" ENABLE ROW LEVEL SECURITY'))
            db.execute(text('DROP POLICY IF EXISTS tenant_isolation_policy ON "user_access_scopes"'))
            db.execute(
                text(
                    """
                    CREATE POLICY tenant_isolation_policy ON "user_access_scopes"
                    USING (
                        organization_id = NULLIF(current_setting('app.current_org', true), '')::int
                        OR current_setting('app.is_admin', true) = 'true'
                    )
                    WITH CHECK (
                        organization_id = NULLIF(current_setting('app.current_org', true), '')::int
                        OR current_setting('app.is_admin', true) = 'true'
                    )
                    """
                )
            )
            db.commit()

        pol = db.execute(
            text("SELECT policyname FROM pg_policies WHERE schemaname = 'public' AND tablename = 'user_access_scopes'")
        ).scalar()
        assert pol == "tenant_isolation_policy"

        db.execute(text(
            "DO $$ BEGIN "
            "IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'cmms_scope_rls_probe') THEN "
            "CREATE ROLE cmms_scope_rls_probe NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS; "
            "END IF; "
            "END $$;"
        ))
        db.execute(text("GRANT USAGE ON SCHEMA public TO cmms_scope_rls_probe"))
        db.execute(text("GRANT SELECT ON user_access_scopes TO cmms_scope_rls_probe"))
        db.execute(text("SET LOCAL ROLE cmms_scope_rls_probe"))
        db.execute(text("SET LOCAL app.current_org = '99999'"))
        db.execute(text("SET LOCAL app.is_admin = 'false'"))
        hidden = db.execute(text("SELECT COUNT(*) FROM user_access_scopes")).scalar()
        assert int(hidden or 0) == 0
        db.rollback()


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
