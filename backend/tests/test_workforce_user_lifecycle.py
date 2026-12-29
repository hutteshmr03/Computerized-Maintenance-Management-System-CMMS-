"""Tests for workforce lifecycle, inactive user filtering, blank profiles, and safe user deletion."""
import uuid
from datetime import date

from sqlalchemy import select

from conftest import login
from app import models as m
from app.db import SessionLocal
from app.security import hash_password


def test_create_tech_list_workforce_and_hard_delete_removes_profile(client):
    admin = login(client, "superadmin@cmms.test", "SuperAdmin@123")
    uid_tag = uuid.uuid4().hex[:6]
    email = f"temp_tech_{uid_tag}@cmms.test"

    res = client.post(
        "/api/admin/users",
        headers=admin,
        json={
            "name": f"Temp Tech {uid_tag}",
            "email": email,
            "role": "technician",
            "password": "TempTechPass@123",
            "locations": ["Plant A"],
        },
    )
    assert res.status_code == 201, res.text
    user_id = res.json()["id"]

    # Calling GET /api/technicians lazily creates a blank TechnicianProfile
    techs = client.get("/api/technicians", headers=admin).json()
    prof_rows = [t for t in techs if t["user_id"] == user_id]
    assert len(prof_rows) == 1

    # Deleting the unused user must also remove their derived TechnicianProfile and hard-delete
    del_res = client.delete(f"/api/admin/users/{user_id}", headers=admin)
    assert del_res.status_code == 200, del_res.text
    assert "deleted successfully" in del_res.json()["message"].lower()

    with SessionLocal() as db:
        assert db.get(m.User, user_id) is None
        assert db.scalar(select(m.TechnicianProfile).where(m.TechnicianProfile.user_id == user_id)) is None


def test_delete_user_with_closed_wo_or_audit_or_esig_deactivates_intact(client):
    admin = login(client, "superadmin@cmms.test", "SuperAdmin@123")
    asset_id = client.get("/api/assets", headers=admin).json()[0]["id"]

    # Case A: User with a closed work order -> deactivated with "historical work order records"
    tag_wo = uuid.uuid4().hex[:6]
    u_wo_res = client.post(
        "/api/admin/users",
        headers=admin,
        json={
            "name": f"WO Hist Tech {tag_wo}",
            "email": f"wohist_{tag_wo}@cmms.test",
            "role": "technician",
            "password": "WoHistPass@123",
            "locations": ["Plant A"],
        },
    )
    assert u_wo_res.status_code == 201
    u_wo_id = u_wo_res.json()["id"]

    with SessionLocal() as db:
        wo = m.Job(
            organization_id=1,
            site_id=1,
            wo_number=f"WO-HIST-{tag_wo.upper()}",
            type="repair",
            din_type="repair",
            asset_id=asset_id,
            title=f"Closed Historical Job {tag_wo}",
            status="closed",
            created_by=u_wo_id,
            assigned_to=u_wo_id,
        )
        db.add(wo)
        db.commit()
        wo_id = wo.id

    del_wo_user = client.delete(f"/api/admin/users/{u_wo_id}", headers=admin)
    assert del_wo_user.status_code == 200, del_wo_user.text
    msg_wo = del_wo_user.json()["message"]
    assert "historical work order records" in msg_wo.lower()
    assert "deactivated" in msg_wo.lower()

    with SessionLocal() as db:
        u_after = db.get(m.User, u_wo_id)
        wo_after = db.get(m.Job, wo_id)
        assert u_after is not None and u_after.status == "inactive"
        assert wo_after is not None and wo_after.assigned_to == u_wo_id and wo_after.created_by == u_wo_id

    # Case B: User with an e-signature record (no work order history) -> deactivated, accurate message
    tag_sig = uuid.uuid4().hex[:6]
    u_sig_res = client.post(
        "/api/admin/users",
        headers=admin,
        json={
            "name": f"Esig User {tag_sig}",
            "email": f"esig_{tag_sig}@cmms.test",
            "role": "quality_manager",
            "password": "EsigUserPass@123",
            "locations": ["Plant A"],
        },
    )
    assert u_sig_res.status_code == 201
    u_sig_id = u_sig_res.json()["id"]

    with SessionLocal() as db:
        sig = m.ElectronicSignature(
            organization_id=1,
            entity_type="sop_document",
            entity_id=1,
            action="sop_approve",
            meaning="Approved SOP",
            signer_user_id=u_sig_id,
            signer_name=f"Esig User {tag_sig}",
            signer_email=f"esig_{tag_sig}@cmms.test",
            signer_role="quality_manager",
            signature_hash=f"hash-{tag_sig}",
        )
        db.add(sig)
        db.commit()
        sig_id = sig.id

    del_sig_user = client.delete(f"/api/admin/users/{u_sig_id}", headers=admin)
    assert del_sig_user.status_code == 200, del_sig_user.text
    msg_sig = del_sig_user.json()["message"]
    assert "deactivated" in msg_sig.lower()
    assert "historical work order records" not in msg_sig.lower()

    with SessionLocal() as db:
        u_sig_after = db.get(m.User, u_sig_id)
        sig_after = db.get(m.ElectronicSignature, sig_id)
        assert u_sig_after is not None and u_sig_after.status == "inactive"
        assert sig_after is not None and sig_after.signer_user_id == u_sig_id

    # Case C: User with audit log record (no WO history) -> deactivated cleanly without claiming WO history
    tag_aud = uuid.uuid4().hex[:6]
    aud_name = f"Audit User {tag_aud}"
    with SessionLocal() as db:
        u_aud = m.User(
            name=aud_name,
            full_name=aud_name,
            username=f"aud_{tag_aud}",
            email=f"aud_{tag_aud}@cmms.test",
            password_hash=hash_password("AuditUserPass@123"),
            role="technician",
            organization_id=1,
            site_id=1,
            status="active",
        )
        db.add(u_aud)
        db.flush()
        db.add(
            m.AuditLog(
                organization_id=1,
                user_name=aud_name,
                action="update_sop",
                entity="sop_document",
                entity_id=1,
                detail="Reviewed SOP draft",
            )
        )
        db.commit()
        u_aud_id = u_aud.id

    del_aud_user = client.delete(f"/api/admin/users/{u_aud_id}", headers=admin)
    assert del_aud_user.status_code == 200
    msg_aud = del_aud_user.json()["message"]
    assert "deactivated" in msg_aud.lower()
    assert "historical work order records" not in msg_aud.lower()
    with SessionLocal() as db:
        assert db.get(m.User, u_aud_id).status == "inactive"


def test_inactive_technician_excluded_from_workforce_and_blocked_from_assignment(client):
    admin = login(client, "superadmin@cmms.test", "SuperAdmin@123")
    manager = login(client, "manager@cmms.test", "Manager@123")
    loc_id = client.get("/api/locations", headers=manager).json()[0]["id"]
    tag1 = uuid.uuid4().hex[:6]
    asset_id = client.post(
        "/api/assets",
        headers=manager,
        json={"name": f"Inactive Guard Asset {tag1}", "location_id": loc_id, "criticality": "B"},
    ).json()["id"]

    # Create inactive technician directly -> GET /api/technicians must NOT create profile or list them
    res_inact = client.post(
        "/api/admin/users",
        headers=admin,
        json={
            "name": f"Inactive Tech {tag1}",
            "email": f"inact_{tag1}@cmms.test",
            "role": "technician",
            "password": "InactTechPass@123",
            "status": "inactive",
            "locations": ["Plant A"],
        },
    )
    assert res_inact.status_code == 201
    inact_id = res_inact.json()["id"]

    # Create open job for dispatch & assign checks
    job_res = client.post(
        "/api/jobs",
        headers=manager,
        json={"title": f"Inactive Assign Guard {tag1}", "asset_id": asset_id, "priority": "medium"},
    )
    assert job_res.status_code == 201
    job_id = job_res.json()["id"]

    techs = client.get("/api/technicians", headers=admin).json()
    assert all(t["user_id"] != inact_id for t in techs)
    ranked = client.get(f"/api/technicians?job_id={job_id}", headers=manager).json()
    assert all(t["user_id"] != inact_id for t in ranked)

    with SessionLocal() as db:
        assert db.scalar(select(m.TechnicianProfile).where(m.TechnicianProfile.user_id == inact_id)) is None

    # All assignment paths refuse inactive user with 400
    r_disp = client.post(f"/api/jobs/{job_id}/assignments", headers=manager, json={"user_id": inact_id, "role_in_job": "lead"})
    assert r_disp.status_code == 400, r_disp.text
    assert "inactive" in r_disp.json()["detail"].lower()

    r_plan = client.post(f"/api/jobs/{job_id}/action/plan", headers=admin, json={"assigned_to": inact_id})
    assert r_plan.status_code == 400, r_plan.text
    assert "inactive" in r_plan.json()["detail"].lower()

    assert client.post(f"/api/jobs/{job_id}/action/approve", headers=admin, json={}).status_code == 200
    r_act = client.post(f"/api/jobs/{job_id}/action/assign", headers=admin, json={"assigned_to": inact_id})
    assert r_act.status_code == 400, r_act.text
    assert "inactive" in r_act.json()["detail"].lower()

    r_put = client.put(f"/api/jobs/{job_id}/assign", headers=manager, json={"assigned_to": inact_id})
    assert r_put.status_code == 400, r_put.text
    assert "inactive" in r_put.json()["detail"].lower()


def test_new_technician_profile_starts_blank_and_no_fake_loto(client):
    admin = login(client, "superadmin@cmms.test", "SuperAdmin@123")
    loc_id = client.get("/api/locations", headers=admin).json()[0]["id"]
    tag = uuid.uuid4().hex[:6]
    asset_id = client.post(
        "/api/assets",
        headers=admin,
        json={"name": f"LOTO Check Asset {tag}", "location_id": loc_id, "criticality": "B"},
    ).json()["id"]

    res = client.post(
        "/api/admin/users",
        headers=admin,
        json={
            "name": f"Blank Tech {tag}",
            "email": f"blank_{tag}@cmms.test",
            "role": "technician",
            "password": "BlankTechPass@123",
            "locations": ["Plant A"],
        },
    )
    assert res.status_code == 201
    tech_id = res.json()["id"]

    # Create LOTO-required job to verify uncertified user does not get shown/scored as LOTO-certified
    loto_job = client.post(
        "/api/jobs",
        headers=admin,
        json={"title": f"LOTO Check Job {tag}", "asset_id": asset_id, "priority": "high", "loto_required": True},
    ).json()

    techs = client.get(f"/api/technicians?job_id={loto_job['id']}", headers=admin).json()
    row = next(t for t in techs if t["user_id"] == tech_id)

    assert row["primary_trade"] == ""
    assert row["skills"] == []
    assert row["certifications"] == []
    assert row["loto_certified"] is False
    assert row["shift_id"] is None
    assert row["shift_code"] is None
    assert row["hourly_rate"] == 0.0
    assert row["availability"] == "available"

    # Edit Profile still updates normally
    upd = client.put(
        f"/api/technicians/{tech_id}",
        headers=admin,
        json={"primary_trade": "Hydraulics", "skills": ["Hydraulics"], "certifications": ["LOTO Level 2"], "hourly_rate": 520},
    )
    assert upd.status_code == 200
    after = next(t for t in client.get("/api/technicians", headers=admin).json() if t["user_id"] == tech_id)
    assert after["primary_trade"] == "Hydraulics"
    assert after["certifications"] == ["LOTO Level 2"]
    assert after["loto_certified"] is True
    assert after["hourly_rate"] == 520.0

    # Cleanup
    assert client.delete(f"/api/admin/users/{tech_id}", headers=admin).status_code == 200


def test_demo_seed_profiles_keep_sample_data(client):
    admin = login(client, "superadmin@cmms.test", "SuperAdmin@123")
    techs = client.get("/api/technicians", headers=admin).json()

    by_email = {t["email"]: t for t in techs}
    assert "tech@cmms.test" in by_email
    assert "engineer@cmms.test" in by_email

    suresh = by_email["tech@cmms.test"]
    assert suresh["employee_code"] == "TECH-001"
    assert bool(suresh["primary_trade"])
    assert len(suresh["skills"]) > 0
    assert any("LOTO" in c for c in suresh["certifications"])
    assert suresh["loto_certified"] is True
    assert suresh["hourly_rate"] > 0
    assert suresh["shift_id"] is not None

    kiran = by_email["engineer@cmms.test"]
    assert kiran["employee_code"] == "ENG-001"
    assert kiran["primary_trade"] == "Electrical & PLC"
    assert len(kiran["skills"]) > 0
    assert "LOTO Level 3" in kiran["certifications"]
    assert kiran["loto_certified"] is True
    assert kiran["hourly_rate"] == 750.0
    assert kiran["shift_id"] is not None


def test_create_and_permanent_delete_user_with_audit_logs_and_reuse(client):
    admin = login(client, "superadmin@cmms.test", "SuperAdmin@123")
    tag = uuid.uuid4().hex[:6]
    email = f"perm_{tag}@cmms.test"
    username = f"perm_{tag}"
    full_name = f"Perm User {tag}"

    # Create user (also verify whitespace username becomes None cleanly when omitted)
    res = client.post(
        "/api/admin/users",
        headers=admin,
        json={
            "username": f"  {username}  ",
            "full_name": full_name,
            "name": full_name,
            "email": email,
            "role": "quality_manager",
            "password": "PermUserPass@123",
            "locations": ["Plant A"],
            "status": "active",
        },
    )
    assert res.status_code == 201, res.text
    uid = res.json()["id"]
    assert res.json()["username"] == username

    # Simulate user logging in once (writes a login AuditLog under user_name == full_name)
    with SessionLocal() as db:
        db.add(
            m.AuditLog(
                organization_id=1,
                user_name=full_name,
                action="login",
                entity="user",
                entity_id=uid,
                detail=f"User {full_name} (quality_manager) logged in",
            )
        )
        db.commit()

    # Default DELETE archives the user because of AuditLog compliance rule
    arch_res = client.delete(f"/api/admin/users/{uid}", headers=admin)
    assert arch_res.status_code == 200, arch_res.text
    assert arch_res.json().get("archived") is True
    with SessionLocal() as db:
        assert db.get(m.User, uid).status == "inactive"

    # While archived, recreating the same email returns 409
    dup_res = client.post(
        "/api/admin/users",
        headers=admin,
        json={
            "username": username,
            "full_name": full_name,
            "email": email,
            "role": "quality_manager",
            "password": "PermUserPass@123",
        },
    )
    assert dup_res.status_code == 409

    # Explicit permanent=true removes the user completely while preserving AuditLog text rows
    perm_res = client.delete(f"/api/admin/users/{uid}?permanent=true", headers=admin)
    assert perm_res.status_code == 200, perm_res.text
    assert perm_res.json().get("archived") is False
    assert "permanently deleted" in perm_res.json()["message"].lower()

    with SessionLocal() as db:
        assert db.get(m.User, uid) is None
        logs = db.scalars(
            select(m.AuditLog).where(m.AuditLog.organization_id == 1, m.AuditLog.user_name == full_name)
        ).all()
        assert len(logs) == 1

    # Email and username can now be reused to create a fresh account
    recreate_res = client.post(
        "/api/admin/users",
        headers=admin,
        json={
            "username": username,
            "full_name": full_name,
            "email": email,
            "role": "quality_manager",
            "password": "PermUserPass@123",
        },
    )
    assert recreate_res.status_code == 201, recreate_res.text
    new_uid = recreate_res.json()["id"]
    assert client.delete(f"/api/admin/users/{new_uid}?permanent=true", headers=admin).status_code == 200


def test_permanent_delete_blocked_for_immutable_esig_or_wo_ownership(client):
    admin = login(client, "superadmin@cmms.test", "SuperAdmin@123")
    asset_id = client.get("/api/assets", headers=admin).json()[0]["id"]
    tag = uuid.uuid4().hex[:6]

    # User who signed an ElectronicSignature cannot be permanently deleted (409)
    sig_user = client.post(
        "/api/admin/users",
        headers=admin,
        json={
            "username": f"sig_blk_{tag}",
            "full_name": f"Sig Blk {tag}",
            "email": f"sig_blk_{tag}@cmms.test",
            "role": "quality_manager",
            "password": "SigBlkPass@123",
        },
    ).json()
    with SessionLocal() as db:
        db.add(
            m.ElectronicSignature(
                organization_id=1,
                entity_type="sop_document",
                entity_id=1,
                action="sop_approve",
                meaning="Approved SOP",
                signer_user_id=sig_user["id"],
                signer_name=sig_user["full_name"],
                signer_email=sig_user["email"],
                signer_role="quality_manager",
                signature_hash=f"sig-{tag}",
            )
        )
        db.commit()

    r_sig = client.delete(f"/api/admin/users/{sig_user['id']}?permanent=true", headers=admin)
    assert r_sig.status_code == 409, r_sig.text
    assert "electronic signature" in r_sig.json()["detail"].lower()

    # User who created a Work Order cannot be permanently deleted (409)
    wo_user = client.post(
        "/api/admin/users",
        headers=admin,
        json={
            "username": f"wo_blk_{tag}",
            "full_name": f"WO Blk {tag}",
            "email": f"wo_blk_{tag}@cmms.test",
            "role": "maintenance_engineer",
            "password": "WoBlkPass@123",
        },
    ).json()
    with SessionLocal() as db:
        db.add(
            m.Job(
                organization_id=1,
                site_id=1,
                wo_number=f"WO-BLK-{tag.upper()}",
                type="repair",
                din_type="repair",
                asset_id=asset_id,
                title=f"Owned WO {tag}",
                status="created",
                created_by=wo_user["id"],
            )
        )
        db.commit()

    r_wo = client.delete(f"/api/admin/users/{wo_user['id']}?permanent=true", headers=admin)
    assert r_wo.status_code == 409, r_wo.text
    assert "work orders" in r_wo.json()["detail"].lower()
