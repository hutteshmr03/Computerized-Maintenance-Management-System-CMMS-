"""Phase 5 regression tests: SOP contributor protection on delete, strict user status, and strict role validation."""
import uuid
import pytest
from sqlalchemy import select

from conftest import login
from app import models as m
from app.db import SessionLocal
from app.security import SYSTEM_BUILTIN_ROLES, hash_password


def _create_user_api(client, headers, *, role="technician", status="active", organization_id=None, locations=None):
    tag = uuid.uuid4().hex[:6]
    payload = {
        "username": f"p5_{tag}",
        "full_name": f"Phase5 User {tag}",
        "name": f"Phase5 User {tag}",
        "email": f"p5_{tag}@cmms.test",
        "role": role,
        "password": "Phase5Pass@123",
        "locations": ["Plant A"] if locations is None and organization_id is None else (locations or []),
    }
    if status is not None:
        payload["status"] = status
    if organization_id is not None:
        payload["organization_id"] = organization_id
    return client.post("/api/admin/users", headers=headers, json=payload)


# =========================================================================
# BUG 1 — SOP CONTRIBUTOR HISTORY PROTECTION
# =========================================================================

def test_sop_author_revision_editor_and_approver_protected_from_permanent_delete(client):
    admin = login(client, "superadmin@cmms.test", "SuperAdmin@123")

    # Create 5 isolated users covering all SOP roles:
    # u_author: SOP v1.0 author
    # u_inter: intermediate editor (in sop_contributors, overwritten as last_edited_by_id later)
    # u_last: last editor (last_edited_by_id on SOP + in sop_contributors)
    # u_rev_author: draft revision author
    # u_rejector: user who rejects SOP without e-signature
    # u_unused: user with no protected records
    def mk(role):
        r = _create_user_api(client, admin, role=role)
        assert r.status_code == 201, r.text
        u = r.json()
        # Reset password so user can log in cleanly
        u_hdr = {"Authorization": f"Bearer {client.post('/api/login', json={'email': u['email'], 'password': 'Phase5Pass@123'}).json()['token']}"}
        assert client.post("/api/auth/reset-password", headers=u_hdr, json={"current_password": "Phase5Pass@123", "new_password": "Phase5Pass@456"}).status_code == 200
        return u, login(client, u["email"], "Phase5Pass@456")

    u_author, h_author = mk("maintenance_engineer")
    u_inter, h_inter = mk("maintenance_manager")
    u_last, h_last = mk("quality_manager")
    u_rev_author, h_rev_author = mk("maintenance_engineer")
    u_rejector, h_rejector = mk("quality_manager")
    r_unused = _create_user_api(client, admin, role="technician")
    assert r_unused.status_code == 201
    u_unused = r_unused.json()

    tag = uuid.uuid4().hex[:6].upper()

    # 1. Rejected SOP authored by u_author and rejected by u_rejector
    rej_sop = client.post(
        "/api/sops",
        headers=h_author,
        json={"sop_code": f"SOP-P5REJ-{tag}", "title": "Rejected Test SOP", "version": "1.0", "procedure_steps": ["S1"]},
    ).json()
    assert client.post(
        f"/api/sops/{rej_sop['id']}/action/reject",
        headers=h_rejector,
        json={"content_rev": rej_sop["content_rev"], "reason": "Needs clarity"},
    ).status_code == 200

    # 2. Draft SOP edited by intermediate & last editor, then revised/approved
    sop = client.post(
        "/api/sops",
        headers=h_author,
        json={"sop_code": f"SOP-P5-{tag}", "title": "Phase 5 Controlled SOP", "version": "1.0", "procedure_steps": ["Step 1"]},
    ).json()
    assert client.put(f"/api/sops/{sop['id']}", headers=h_inter, json={"title": "Edited by Intermediate"}).status_code == 200
    last_edit_res = client.put(f"/api/sops/{sop['id']}", headers=h_last, json={"title": "Edited by Last"})
    assert last_edit_res.status_code == 200
    sop_content_rev = last_edit_res.json()["content_rev"]

    # Approve using admin (not a contributor)
    assert client.post(
        f"/api/sops/{sop['id']}/action/approve",
        headers=admin,
        json={
            "content_rev": sop_content_rev,
            "signature_password": "SuperAdmin@123",
            "signature_meaning": "Approved Phase 5 SOP",
        },
    ).status_code == 200

    # Open draft revision by u_rev_author
    rev_res = client.post(
        f"/api/sops/{sop['id']}/action/revise",
        headers=h_rev_author,
        json={},
    )
    assert rev_res.status_code == 200, rev_res.text

    # Snapshot contributor & author IDs before delete attempts
    with SessionLocal() as db:
        pre_contribs = {
            (c.sop_id, c.revision_id, c.user_id)
            for c in db.scalars(select(m.SOPContributor)).all()
        }

    # Every protected SOP participant must return 409 on permanent=true and deactivate on default DELETE
    for label, target_u in [
        ("sop_author", u_author),
        ("intermediate_editor", u_inter),
        ("last_editor", u_last),
        ("revision_author", u_rev_author),
        ("sop_rejector", u_rejector),
    ]:
        uid = target_u["id"]
        perm_deny = client.delete(f"/api/admin/users/{uid}?permanent=true", headers=admin)
        assert perm_deny.status_code == 409, f"{label} expected 409 on permanent delete, got {perm_deny.status_code}: {perm_deny.text}"
        assert "sop" in perm_deny.json()["detail"].lower() or "electronic signature" in perm_deny.json()["detail"].lower()

        arch = client.delete(f"/api/admin/users/{uid}", headers=admin)
        assert arch.status_code == 200, arch.text
        assert arch.json().get("archived") is True

        # Second attempt with permanent=true still refused (409)
        perm_deny2 = client.delete(f"/api/admin/users/{uid}?permanent=true", headers=admin)
        assert perm_deny2.status_code == 409

    # Verify SOP author_id, last_edited_by_id, revision author_id, and sop_contributors remain untouched
    with SessionLocal() as db:
        s_row = db.get(m.SOPDocument, sop["id"])
        assert s_row.author_id == u_author["id"]
        assert s_row.last_edited_by_id == u_last["id"]
        rev_row = db.scalar(select(m.SOPRevision).where(m.SOPRevision.sop_id == sop["id"]))
        assert rev_row is not None and rev_row.author_id == u_rev_author["id"]
        post_contribs = {
            (c.sop_id, c.revision_id, c.user_id)
            for c in db.scalars(select(m.SOPContributor)).all()
        }
        assert pre_contribs == post_contribs
        for target_u in (u_author, u_inter, u_last, u_rev_author, u_rejector):
            assert db.get(m.User, target_u["id"]).status == "inactive"

    # Unused account still eligible for permanent deletion
    del_unused = client.delete(f"/api/admin/users/{u_unused['id']}?permanent=true", headers=admin)
    assert del_unused.status_code == 200, del_unused.text
    assert del_unused.json().get("archived") is False
    with SessionLocal() as db:
        assert db.get(m.User, u_unused["id"]) is None


# =========================================================================
# BUG 2 — STRICT ACCOUNT STATUS VALIDATION
# =========================================================================

@pytest.mark.parametrize("bad_status", ["inactiv", "ACTIVE", "disabled", "pending", "", "   ", None, 1, True, False, [], {}])
def test_invalid_user_status_rejected_on_create_and_update(client, bad_status):
    admin = login(client, "superadmin@cmms.test", "SuperAdmin@123")
    tag = uuid.uuid4().hex[:6]
    bad_email = f"badstat_{tag}@cmms.test"

    # Both /api/admin/users and /api/users must reject invalid status with 422 and NOT create account
    for ep in ("/api/admin/users", "/api/users"):
        res = client.post(
            ep,
            headers=admin,
            json={
                "username": f"bs_{tag}_{ep.count('/')}",
                "full_name": "Bad Status",
                "email": f"{ep.count('/')}_{bad_email}",
                "role": "technician",
                "password": "ValidPass@123",
                "status": bad_status,
            },
        )
        assert res.status_code == 422, f"{ep} status={bad_status!r} -> {res.status_code}: {res.text}"

    with SessionLocal() as db:
        assert db.scalar(select(m.User).where(m.User.email.like(f"%{bad_email}"))) is None

    # Create a valid inactive user
    ok_res = client.post(
        "/api/admin/users",
        headers=admin,
        json={
            "username": f"okstat_{tag}",
            "full_name": "Inactive Target",
            "email": f"okstat_{tag}@cmms.test",
            "role": "technician",
            "password": "ValidPass@123",
            "status": "inactive",
        },
    )
    assert ok_res.status_code == 201, ok_res.text
    uid = ok_res.json()["id"]
    assert ok_res.json()["status"] == "inactive"

    # PUT /api/admin/users/{id} with invalid status -> 422 and stays inactive
    upd_bad = client.put(f"/api/admin/users/{uid}", headers=admin, json={"status": bad_status})
    assert upd_bad.status_code == 422, f"Update status={bad_status!r} -> {upd_bad.status_code}: {upd_bad.text}"

    # PUT /api/admin/users/{id}/status with invalid status -> 422 and stays inactive
    tog_bad = client.put(f"/api/admin/users/{uid}/status", headers=admin, json={"status": bad_status})
    assert tog_bad.status_code == 422

    # Partial update WITHOUT status preserves inactive status (must NOT reactivate!)
    partial_ok = client.put(f"/api/admin/users/{uid}", headers=admin, json={"phone": "+49 30 99999"})
    assert partial_ok.status_code == 200
    assert partial_ok.json()["status"] == "inactive"

    # Omitted status on create defaults to active
    def_res = client.post(
        "/api/admin/users",
        headers=admin,
        json={
            "username": f"defstat_{tag}",
            "full_name": "Default Status",
            "email": f"defstat_{tag}@cmms.test",
            "role": "technician",
            "password": "ValidPass@123",
        },
    )
    assert def_res.status_code == 201
    assert def_res.json()["status"] == "active"

    # Cleanup
    client.delete(f"/api/admin/users/{uid}?permanent=true", headers=admin)
    client.delete(f"/api/admin/users/{def_res.json()['id']}?permanent=true", headers=admin)


# =========================================================================
# BUG 3 — STRICT USER ROLE VALIDATION & CUSTOM ROLE TENANT ISOLATION
# =========================================================================

def test_valid_builtin_contractor_and_custom_roles_accepted(client):
    admin = login(client, "superadmin@cmms.test", "SuperAdmin@123")
    created_ids = []

    for rname in sorted(SYSTEM_BUILTIN_ROLES):
        res = _create_user_api(client, admin, role=rname)
        assert res.status_code == 201, f"Built-in role {rname!r} failed: {res.status_code} {res.text}"
        assert res.json()["role"] == rname
        created_ids.append(res.json()["id"])

    # Valid same-org custom role
    tag = uuid.uuid4().hex[:6]
    c_role_name = f"p5_valid_role_{tag}"
    cr = client.post(
        "/api/roles",
        headers=admin,
        json={"name": c_role_name, "display_name": "Valid Custom", "privileges": ["asset.view", "job.view"]},
    )
    assert cr.status_code == 201, cr.text
    c_user = _create_user_api(client, admin, role=c_role_name)
    assert c_user.status_code == 201, c_user.text
    c_uid = c_user.json()["id"]

    # Partial update omitting role preserves custom role
    p_upd = client.put(f"/api/admin/users/{c_uid}", headers=admin, json={"phone": "+49 40 12345"})
    assert p_upd.status_code == 200
    assert p_upd.json()["role"] == c_role_name

    # Role update to another valid role succeeds; custom role permissions remain unchanged
    r_upd = client.put(f"/api/admin/users/{c_uid}", headers=admin, json={"role": "technician"})
    assert r_upd.status_code == 200
    assert r_upd.json()["role"] == "technician"
    role_row = next(r for r in client.get("/api/roles", headers=admin).json() if r["name"] == c_role_name)
    assert role_row["privileges"] == ["asset.view", "job.view"]

    client.delete(f"/api/admin/users/{c_uid}?permanent=true", headers=admin)
    client.delete(f"/api/roles/{cr.json()['id']}", headers=admin)
    for uid in created_ids:
        client.delete(f"/api/admin/users/{uid}?permanent=true", headers=admin)


@pytest.mark.parametrize("bad_role", ["unknown_role_test", "", "   ", " admin", "bad role!", "role/evil", None, 123, True, [], {}])
def test_nonexistent_empty_malformed_roles_rejected_with_422(client, bad_role):
    admin = login(client, "superadmin@cmms.test", "SuperAdmin@123")
    tag = uuid.uuid4().hex[:6]

    res = client.post(
        "/api/admin/users",
        headers=admin,
        json={
            "username": f"badrole_{tag}",
            "full_name": "Bad Role",
            "email": f"badrole_{tag}@cmms.test",
            "role": bad_role,
            "password": "ValidPass@123",
        },
    )
    assert res.status_code == 422, f"Create bad role {bad_role!r} -> {res.status_code}: {res.text}"

    # Must NOT auto-create roles or user
    with SessionLocal() as db:
        assert db.scalar(select(m.User).where(m.User.email == f"badrole_{tag}@cmms.test")) is None
        if isinstance(bad_role, str) and bad_role:
            assert db.scalar(select(m.CustomRole).where(m.CustomRole.name == bad_role)) is None

    # Update on valid user rejects bad role cleanly and preserves current role
    u_ok = _create_user_api(client, admin, role="technician").json()
    upd = client.put(f"/api/admin/users/{u_ok['id']}", headers=admin, json={"role": bad_role})
    assert upd.status_code == 422, f"Update bad role {bad_role!r} -> {upd.status_code}: {upd.text}"
    with SessionLocal() as db:
        assert db.get(m.User, u_ok["id"]).role == "technician"
    client.delete(f"/api/admin/users/{u_ok['id']}?permanent=true", headers=admin)


def test_cross_org_custom_role_and_privileged_role_assignment_blocked(client):
    admin = login(client, "superadmin@cmms.test", "SuperAdmin@123")
    tag = uuid.uuid4().hex[:6]

    # Create two separate organizations
    org_a = client.post("/api/organizations", headers=admin, json={"code": f"ORGA-{tag.upper()}", "name": f"Org A {tag}"}).json()
    org_b = client.post("/api/organizations", headers=admin, json={"code": f"ORGB-{tag.upper()}", "name": f"Org B {tag}"}).json()

    # Custom role owned by Org A
    role_a = client.post(
        "/api/roles",
        headers=admin,
        json={"name": f"org_a_only_{tag}", "display_name": "Org A Only", "privileges": ["asset.view"], "organization_id": org_a["id"]},
    ).json()

    # Delegated non-admin user-manager role in Org B
    role_b_mgr = client.post(
        "/api/roles",
        headers=admin,
        json={"name": f"org_b_umgr_{tag}", "display_name": "Org B User Mgr", "privileges": ["user.manage", "user.view"], "organization_id": org_b["id"]},
    ).json()

    # Wildcard custom role in Org B (privileged)
    role_b_priv = client.post(
        "/api/roles",
        headers=admin,
        json={"name": f"org_b_wild_{tag}", "display_name": "Org B Wildcard", "privileges": ["*"], "organization_id": org_b["id"]},
    ).json()

    # Create Org B delegated user-manager account and Org B technician
    u_mgr_b = _create_user_api(client, admin, role=role_b_mgr["name"], organization_id=org_b["id"]).json()
    tok_b = client.post("/api/login", json={"email": u_mgr_b["email"], "password": "Phase5Pass@123"}).json()["token"]
    assert client.post(
        "/api/auth/reset-password",
        headers={"Authorization": f"Bearer {tok_b}"},
        json={"current_password": "Phase5Pass@123", "new_password": "Phase5Pass@456"},
    ).status_code == 200
    h_mgr_b = login(client, u_mgr_b["email"], "Phase5Pass@456")

    u_tech_b = _create_user_api(client, admin, role="technician", organization_id=org_b["id"]).json()

    # 1. Org B user-manager can create a regular technician in Org B
    ok_b = _create_user_api(client, h_mgr_b, role="technician", locations=[])
    assert ok_b.status_code == 201, ok_b.text

    # 2. Cross-organization custom role assignment blocked for both non-admin (403) and admin mismatch (422)
    cross_non_adm = _create_user_api(client, h_mgr_b, role=role_a["name"], locations=[])
    assert cross_non_adm.status_code == 403, cross_non_adm.text

    cross_upd_non_adm = client.put(f"/api/admin/users/{u_tech_b['id']}", headers=h_mgr_b, json={"role": role_a["name"]})
    assert cross_upd_non_adm.status_code == 403

    cross_adm = _create_user_api(client, admin, role=role_a["name"], organization_id=org_b["id"], locations=[])
    assert cross_adm.status_code == 422, cross_adm.text

    # 3. Unauthorized privileged role assignment -> 403
    for priv_role in ("admin", "super_admin", role_b_priv["name"]):
        esc_create = _create_user_api(client, h_mgr_b, role=priv_role, locations=[])
        assert esc_create.status_code == 403, f"Expected 403 creating {priv_role}, got {esc_create.status_code}"

        esc_upd = client.put(f"/api/admin/users/{u_tech_b['id']}", headers=h_mgr_b, json={"role": priv_role})
        assert esc_upd.status_code == 403, f"Expected 403 updating to {priv_role}, got {esc_upd.status_code}"

    # Verify Org B technician remained technician throughout
    with SessionLocal() as db:
        assert db.get(m.User, u_tech_b["id"]).role == "technician"


def test_alembic_0033_single_head_and_upgrade_downgrade(monkeypatch):
    import tempfile
    from pathlib import Path
    from alembic import command
    from alembic.config import Config
    from alembic.script import ScriptDirectory
    from sqlalchemy import create_engine, inspect as sa_inspect, text
    from app import main as app_main

    backend_dir = Path(__file__).resolve().parents[1]
    cfg = Config(str(backend_dir / "alembic.ini"))
    cfg.set_main_option("script_location", str(backend_dir / "alembic"))
    script = ScriptDirectory.from_config(cfg)
    heads = script.get_heads()
    assert len(heads) == 1
    assert "0033_custom_role_org_id" in [r.revision for r in script.walk_revisions()]

    with tempfile.TemporaryDirectory() as tmpdir:
        db_url = f"sqlite:///{Path(tmpdir) / 'mig0033.db'}"
        cfg.set_main_option("sqlalchemy.url", db_url)
        monkeypatch.setenv("DATABASE_URL", db_url)
        eng = create_engine(db_url)
        try:
            with eng.begin() as conn:
                conn.execute(text("CREATE TABLE organizations (id INTEGER PRIMARY KEY, code VARCHAR(30), name VARCHAR(140))"))
                conn.execute(
                    text(
                        "CREATE TABLE custom_roles (id INTEGER PRIMARY KEY, name VARCHAR(60) UNIQUE NOT NULL, "
                        "display_name VARCHAR(100) NOT NULL, privileges JSON NOT NULL, revoked_defaults JSON, "
                        "created_by VARCHAR(120), created_at DATETIME)"
                    )
                )
            command.stamp(cfg, "0032_transfer_dest_snapshot")
            command.upgrade(cfg, "head")
            assert "organization_id" in {c["name"] for c in sa_inspect(eng).get_columns("custom_roles")}
            command.downgrade(cfg, "0032_transfer_dest_snapshot")
            assert "organization_id" not in {c["name"] for c in sa_inspect(eng).get_columns("custom_roles")}
            command.upgrade(cfg, "head")
            assert "organization_id" in {c["name"] for c in sa_inspect(eng).get_columns("custom_roles")}
        finally:
            eng.dispose()
            app_main.configure_logging()
