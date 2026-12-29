"""Regression tests for legacy custom role organization ownership & reconciliation (Phase 6 Issue 3)."""
from __future__ import annotations

import json
import os
import subprocess
import sys

from sqlalchemy import create_engine, inspect, select

from app import models as m
from app.db import SessionLocal, apply_pg_rls_context, utcnow
from app.reconcile import reconcile_legacy_custom_roles
from app.security import hash_password


def _login(client, email: str, password: str) -> dict[str, str]:
    res = client.post("/api/login", json={"email": email, "password": password})
    assert res.status_code == 200, res.text
    return {"Authorization": f"Bearer {res.json()['token']}"}


def test_builtin_roles_remain_global_and_single_org_role_reconciles_idempotently(client):
    super_hdr = _login(client, "superadmin@cmms.test", "SuperAdmin@123")

    org2_res = client.post(
        "/api/organizations",
        json={"code": "ORG-ROLE-REC2", "name": "Role Reconcile Plant 2"},
        headers=super_hdr,
    )
    assert org2_res.status_code in (200, 201), org2_res.text
    org2_id = org2_res.json()["id"]

    with SessionLocal() as db:
        apply_pg_rls_context(db, org2_id, True)
        # Seed legacy single-org custom role with organization_id=None
        cr_single = m.CustomRole(
            organization_id=None,
            name="legacy_org2_planner",
            display_name="Legacy Org2 Planner",
            privileges=["job.view", "asset.view"],
            is_global=False,
            review_required=False,
            created_by="Legacy Admin",
            created_at=utcnow(),
        )
        # Seed unused legacy custom role (0 assigned users, 1 audit entry) -> MUST NOT auto-assign
        cr_unused = m.CustomRole(
            organization_id=None,
            name="legacy_unused_keep",
            display_name="Legacy Unused Role",
            privileges=["asset.view"],
            is_global=False,
            review_required=False,
            created_by="Legacy Admin",
            created_at=utcnow(),
        )
        db.add_all([cr_single, cr_unused])
        db.flush()
        db.add(
            m.AuditLog(
                organization_id=1,
                user_name="Admin",
                action="create_role",
                entity="custom_role",
                entity_id=cr_unused.id,
                detail="Created legacy_unused_keep",
            )
        )
        db.add(
            m.User(
                organization_id=org2_id,
                name="Org2 Planner",
                email="org2planner@cmms.test",
                username="org2planner",
                password_hash=hash_password("Planner@123"),
                role="legacy_org2_planner",
                status="active",
                must_reset_password=False,
            )
        )
        db.commit()
        single_id = cr_single.id
        unused_id = cr_unused.id

    # Assigning unowned role before reconciliation must be refused (409)
    bad_assign = client.post(
        "/api/admin/users",
        json={
            "full_name": "Should Fail Unowned",
            "email": "unowned@cmms.test",
            "password": "Password@123",
            "role": "legacy_unused_keep",
            "organization_id": 1,
        },
        headers=super_hdr,
    )
    assert bad_assign.status_code == 409, bad_assign.text

    # Dry-run defaults to non-mutating
    dry = client.post("/api/admin/reconcile/roles", headers=super_hdr)
    assert dry.status_code == 200, dry.text
    dry_data = dry.json()
    assert dry_data["mode"] == "dry_run"
    item_s = next(i for i in dry_data["items"] if i["role_id"] == single_id)
    item_u = next(i for i in dry_data["items"] if i["role_id"] == unused_id)
    assert item_s["classification"] == "recoverable_single_org"
    assert item_s["proposed_organization_id"] == org2_id
    assert item_u["classification"] == "unused_requires_review"
    assert item_u["review_required"] is True

    with SessionLocal() as db:
        assert db.get(m.CustomRole, single_id).organization_id is None
        assert db.get(m.CustomRole, unused_id).review_required is False

    # Apply reconciliation
    app_res = client.post("/api/admin/reconcile/roles?apply=true", headers=super_hdr)
    assert app_res.status_code == 200, app_res.text

    with SessionLocal() as db:
        s_row = db.get(m.CustomRole, single_id)
        u_row = db.get(m.CustomRole, unused_id)
        assert s_row.organization_id == org2_id
        assert s_row.review_required is False
        assert u_row.organization_id is None
        assert u_row.review_required is True
        # Built-in roles remain global
        tech_role = db.scalar(select(m.CustomRole).where(m.CustomRole.name == "technician"))
        assert tech_role.is_global is True
        assert tech_role.organization_id is None

        rec_logs = db.scalars(
            select(m.AuditLog).where(
                m.AuditLog.entity == "custom_role",
                m.AuditLog.entity_id == single_id,
                m.AuditLog.action == "role_reconcile",
            )
        ).all()
        assert len(rec_logs) == 1

    # Second apply is idempotent (no duplicate audit log)
    app_res2 = client.post("/api/admin/reconcile/roles?apply=true", headers=super_hdr)
    assert app_res2.status_code == 200
    with SessionLocal() as db:
        rec_logs2 = db.scalars(
            select(m.AuditLog).where(
                m.AuditLog.entity == "custom_role",
                m.AuditLog.entity_id == single_id,
                m.AuditLog.action == "role_reconcile",
            )
        ).all()
        assert len(rec_logs2) == 1

    # Unused role can now be explicitly resolved to Org 1 via admin resolve-ownership API
    res_unused = client.post(
        f"/api/admin/roles/{unused_id}/resolve-ownership",
        json={"action": "assign", "organization_id": 1},
        headers=super_hdr,
    )
    assert res_unused.status_code == 200, res_unused.text
    assert res_unused.json()["organization_id"] == 1
    assert res_unused.json()["review_required"] is False


def test_shared_multi_org_and_conflicting_roles_flagged_and_splittable(client):
    super_hdr = _login(client, "superadmin@cmms.test", "SuperAdmin@123")

    o5 = client.post("/api/organizations", json={"code": "ORG-SHR-5", "name": "Shared Org 5"}, headers=super_hdr).json()["id"]
    o6 = client.post("/api/organizations", json={"code": "ORG-SHR-6", "name": "Shared Org 6"}, headers=super_hdr).json()["id"]

    with SessionLocal() as db:
        cr_shared = m.CustomRole(
            organization_id=None,
            name="shared_legacy_op",
            display_name="Shared Legacy Op",
            privileges=["asset.view", "asset.details"],
            is_global=False,
            review_required=False,
            created_by="Legacy Admin",
            created_at=utcnow(),
        )
        cr_conflict = m.CustomRole(
            organization_id=None,
            name="conflict_legacy_op",
            display_name="Conflict Legacy Op",
            privileges=["asset.view"],
            is_global=False,
            review_required=False,
            created_by="Legacy Admin",
            created_at=utcnow(),
        )
        db.add_all([cr_shared, cr_conflict])
        db.flush()
        db.add_all([
            m.User(
                organization_id=o5,
                name="Op Org5",
                email="op5@cmms.test",
                username="op5user",
                password_hash=hash_password("SharedOp@123"),
                role="shared_legacy_op",
                status="active",
                must_reset_password=False,
            ),
            m.User(
                organization_id=o6,
                name="Op Org6",
                email="op6@cmms.test",
                username="op6user",
                password_hash=hash_password("SharedOp@123"),
                role="shared_legacy_op",
                status="active",
                must_reset_password=False,
            ),
            m.User(
                organization_id=o6,
                name="Conflict User",
                email="conflict6@cmms.test",
                username="conflict6",
                password_hash=hash_password("SharedOp@123"),
                role="conflict_legacy_op",
                status="active",
                must_reset_password=False,
            ),
            m.AuditLog(
                organization_id=o5,
                user_name="Admin",
                action="create_role",
                entity="custom_role",
                entity_id=cr_conflict.id,
                detail="Created in org 5",
            ),
        ])
        db.commit()
        shared_id = cr_shared.id
        conflict_id = cr_conflict.id

    rec = client.post("/api/admin/reconcile/roles?apply=true", headers=super_hdr)
    assert rec.status_code == 200, rec.text

    with SessionLocal() as db:
        sh = db.get(m.CustomRole, shared_id)
        cf = db.get(m.CustomRole, conflict_id)
        assert sh.organization_id is None and sh.review_required is True
        assert cf.organization_id is None and cf.review_required is True

    # While review_required is True, assigned user's permissions are blocked
    op5_hdr = _login(client, "op5@cmms.test", "SharedOp@123")
    assert client.get("/api/me", headers=op5_hdr).json()["permissions"] == []
    assert client.post("/api/assets", json={"name": "Blocked", "criticality": "C"}, headers=op5_hdr).status_code == 403
    assert client.post("/api/sops", json={"sop_code": "X", "title": "Y"}, headers=op5_hdr).status_code == 403

    # Simple single-org 'assign' must refuse a multi-org shared role
    bad_assign = client.post(
        f"/api/admin/roles/{shared_id}/resolve-ownership",
        json={"action": "assign", "organization_id": o5},
        headers=super_hdr,
    )
    assert bad_assign.status_code == 409

    # Super Admin splits shared role cleanly into per-org custom roles
    split_res = client.post(
        f"/api/admin/roles/{shared_id}/resolve-ownership",
        json={"action": "split"},
        headers=super_hdr,
    )
    assert split_res.status_code == 200, split_res.text
    created = split_res.json()["created_roles"]
    assert {c["organization_id"] for c in created} == {o5, o6}

    # Users now hold org-scoped roles and regain their access inside their own org
    assert "asset.details" in client.get("/api/me", headers=op5_hdr).json()["permissions"]


def test_cross_org_custom_role_permission_isolation_and_visibility(client):
    super_hdr = _login(client, "superadmin@cmms.test", "SuperAdmin@123")
    org_a = client.post("/api/organizations", json={"code": "ORG-CR-A", "name": "Org Role A"}, headers=super_hdr).json()["id"]
    org_b = client.post("/api/organizations", json={"code": "ORG-CR-B", "name": "Org Role B"}, headers=super_hdr).json()["id"]

    r_a = client.post(
        "/api/roles",
        json={
            "name": "org_a_only_role",
            "display_name": "Org A Only Role",
            "privileges": ["asset.view", "asset.details", "user.manage"],
            "organization_id": org_a,
        },
        headers=super_hdr,
    )
    assert r_a.status_code == 201, r_a.text
    role_a_id = r_a.json()["id"]

    # Non-admin user in Org A gets Org A role permissions and sees only built-in + Org A custom roles
    u_a_res = client.post(
        "/api/admin/users",
        json={
            "full_name": "Org A User",
            "email": "orgaroleuser@cmms.test",
            "password": "OrgRole@1234",
            "role": "org_a_only_role",
            "organization_id": org_a,
        },
        headers=super_hdr,
    )
    assert u_a_res.status_code == 201, u_a_res.text
    ua_hdr = _login(client, "orgaroleuser@cmms.test", "OrgRole@1234")
    client.post(
        "/api/auth/reset-password",
        json={"current_password": "OrgRole@1234", "new_password": "OrgRole@5678"},
        headers=ua_hdr,
    )
    assert "asset.details" in client.get("/api/me", headers=ua_hdr).json()["permissions"]
    assert client.get("/api/roles", headers=ua_hdr).status_code == 200

    # Assigning Org A role to an Org B user via API must fail (422)
    bad_org_user = client.post(
        "/api/admin/users",
        json={
            "full_name": "Cross Org Blocked",
            "email": "crossorgrole@cmms.test",
            "password": "OrgRole@1234",
            "role": "org_a_only_role",
            "organization_id": org_b,
        },
        headers=super_hdr,
    )
    assert bad_org_user.status_code == 422

    # Even if an Org B user exists in DB pointing to Org A's custom role, effective permissions are denied (403)
    with SessionLocal() as db:
        db.add(
            m.User(
                organization_id=org_b,
                name="Mismatched OrgB User",
                email="mismatchb@cmms.test",
                username="mismatchb",
                password_hash=hash_password("OrgRole@1234"),
                role="org_a_only_role",
                status="active",
                must_reset_password=False,
            )
        )
        db.commit()
    ub_hdr = _login(client, "mismatchb@cmms.test", "OrgRole@1234")
    assert client.get("/api/roles", headers=ub_hdr).status_code == 403
    assert client.get("/api/me", headers=ub_hdr).json()["permissions"] == []

    # Org B manager/admin cannot see or edit Org A's custom role
    r_b = client.post(
        "/api/roles",
        json={
            "name": "org_b_mgr_role",
            "display_name": "Org B Mgr Role",
            "privileges": ["user.manage"],
            "organization_id": org_b,
        },
        headers=super_hdr,
    )
    assert r_b.status_code == 201
    client.post(
        "/api/admin/users",
        json={
            "full_name": "Org B Role Mgr",
            "email": "orgbmgr@cmms.test",
            "password": "OrgRole@1234",
            "role": "org_b_mgr_role",
            "organization_id": org_b,
        },
        headers=super_hdr,
    )
    ob_hdr = _login(client, "orgbmgr@cmms.test", "OrgRole@1234")
    client.post(
        "/api/auth/reset-password",
        json={"current_password": "OrgRole@1234", "new_password": "OrgRole@5678"},
        headers=ob_hdr,
    )
    visible_names = {r["name"] for r in client.get("/api/roles", headers=ob_hdr).json()}
    assert "org_a_only_role" not in visible_names
    assert "org_b_mgr_role" in visible_names
    assert client.put(f"/api/roles/{role_a_id}", json={"privileges": []}, headers=ob_hdr).status_code == 404
    assert client.delete(f"/api/roles/{role_a_id}", headers=ob_hdr).status_code == 404


def test_role_reconcile_cli_dry_run_default_and_migration_0035(tmp_path):
    from app.db import Base

    db_file = tmp_path / "mig0035.db"
    db_url = f"sqlite:///{db_file.as_posix()}"
    sub_env = {**os.environ, "DATABASE_URL": db_url, "DATABASE_URL_MIGRATE": db_url}

    eng = create_engine(db_url)
    Base.metadata.create_all(eng)
    eng.dispose()
    subprocess.run([sys.executable, "-m", "alembic", "stamp", "0035_custom_role_review"], env=sub_env, check=True)

    subprocess.run([sys.executable, "-m", "alembic", "downgrade", "0034_sop_legacy_review"], env=sub_env, check=True)
    eng = create_engine(db_url)
    cols_34 = {c["name"] for c in inspect(eng).get_columns("custom_roles")}
    assert "is_global" not in cols_34
    assert "review_required" not in cols_34
    eng.dispose()

    subprocess.run([sys.executable, "-m", "alembic", "upgrade", "0035_custom_role_review"], env=sub_env, check=True)
    eng = create_engine(db_url)
    cols_35 = {c["name"] for c in inspect(eng).get_columns("custom_roles")}
    assert {"is_global", "review_required", "review_notes"}.issubset(cols_35)
    eng.dispose()

    proc = subprocess.run(
        [sys.executable, "-m", "app.reconcile", "--target", "roles"],
        env=sub_env,
        capture_output=True,
        text=True,
        check=True,
    )
    out = json.loads(proc.stdout)
    assert out["mode"] == "dry_run"
    assert "roles" in out
