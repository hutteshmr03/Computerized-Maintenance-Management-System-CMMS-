"""Tests for granular doc.view, doc.manage, and sop.approve RBAC permissions."""
import uuid

from sqlalchemy import select

from conftest import login
from app import models as m
from app.db import SessionLocal
from app.main import ensure_builtin_roles
from app.security import hash_password

PDF_BYTES = b"%PDF-1.4\n%Document RBAC test payload\n"


def _make_asset(client, headers, prefix: str) -> int:
    loc_id = client.get("/api/locations", headers=headers).json()[0]["id"]
    assets = client.get("/api/assets", headers=headers).json()
    parent_id = next((a["id"] for a in assets if a.get("tier") == "system"), None)
    tag = uuid.uuid4().hex[:6]
    payload = {"name": f"{prefix} Asset {tag}", "location_id": loc_id, "criticality": "B"}
    if parent_id:
        payload["parent_id"] = parent_id
    res = client.post("/api/assets", headers=headers, json=payload)
    assert res.status_code == 201, res.text
    return res.json()["id"]


def test_document_sop_privileges_in_editor_and_builtin_defaults(client):
    admin = login(client, "superadmin@cmms.test", "SuperAdmin@123")
    priv_res = client.get("/api/roles/privileges", headers=admin)
    assert priv_res.status_code == 200, priv_res.text
    privs = priv_res.json()
    assert "Documents & SOPs" in privs
    assert privs["Documents & SOPs"] == ["doc.view", "doc.manage", "sop.approve"]

    roles = {r["name"]: set(r["privileges"]) for r in client.get("/api/roles", headers=admin).json()}
    for rname in ("maintenance_manager", "quality_manager"):
        assert {"doc.view", "doc.manage", "sop.approve"}.issubset(roles[rname])
    assert {"doc.view", "doc.manage"}.issubset(roles["maintenance_engineer"])
    assert "sop.approve" not in roles["maintenance_engineer"]
    assert {"doc.view", "sop.approve"}.issubset(roles["plant_head"])
    assert "doc.manage" not in roles["plant_head"]
    for rname in ("technician", "production_manager", "auditor"):
        assert "doc.view" in roles[rname]
        assert "doc.manage" not in roles[rname]
        assert "sop.approve" not in roles[rname]
    for rname in ("store_manager", "purchase_manager"):
        assert "doc.view" not in roles[rname]
        assert "doc.manage" not in roles[rname]
        assert "sop.approve" not in roles[rname]


def test_document_sop_builtin_roles_behavior(client):
    manager = login(client, "manager@cmms.test", "Manager@123")
    engineer = login(client, "engineer@cmms.test", "Engineer@123")
    tech = login(client, "tech@cmms.test", "Tech@123")
    plant_head = login(client, "planthead@cmms.test", "PlantHead@123")
    quality = login(client, "quality@cmms.test", "Quality@123")
    store = login(client, "store@cmms.test", "Store@123")
    purchase = login(client, "purchase@cmms.test", "Purchase@123")

    asset_id = _make_asset(client, manager, "DocPerms")
    tag = uuid.uuid4().hex[:6].upper()

    # Store & Purchase managers cannot view documents/SOPs by default
    for hdr in (store, purchase):
        assert client.get("/api/documents", headers=hdr).status_code == 403
        assert client.get("/api/sops", headers=hdr).status_code == 403
        assert client.get(f"/api/assets/{asset_id}/documents", headers=hdr).status_code == 403

    # Technician can view documents/SOPs/versions, cannot upload/author/approve/revise
    assert client.get("/api/documents", headers=tech).status_code == 200
    assert client.get(f"/api/assets/{asset_id}/documents", headers=tech).status_code == 200
    sops_list = client.get("/api/sops", headers=tech)
    assert sops_list.status_code == 200
    seed_sop_id = sops_list.json()[0]["id"]
    assert client.get(f"/api/sops/{seed_sop_id}/versions", headers=tech).status_code == 200
    assert (
        client.post(
            "/api/documents",
            headers=tech,
            data={"asset_id": str(asset_id), "title": "Tech Blocked"},
            files={"file": ("t.pdf", PDF_BYTES, "application/pdf")},
        ).status_code
        == 403
    )
    assert client.post("/api/sops", headers=tech, json={"sop_code": f"SOP-T-{tag}", "title": "Blocked"}).status_code == 403

    # Engineer: can upload + author + revise, cannot approve or archive
    up_eng = client.post(
        "/api/documents",
        headers=engineer,
        data={"asset_id": str(asset_id), "title": f"Eng Manual {tag}", "doc_type": "manual"},
        files={"file": ("eng.pdf", PDF_BYTES, "application/pdf")},
    )
    assert up_eng.status_code == 201, up_eng.text
    sop_eng = client.post(
        "/api/sops",
        headers=engineer,
        json={"sop_code": f"SOP-E-{tag}", "title": f"Eng SOP {tag}", "asset_id": asset_id},
    )
    assert sop_eng.status_code == 201, sop_eng.text
    sop_id = sop_eng.json()["id"]
    assert client.post(f"/api/sops/{sop_id}/action/approve", headers=engineer, json={"signature_password": "Engineer@123"}).status_code == 403
    assert client.post(f"/api/sops/{sop_id}/action/archive", headers=engineer, json={}).status_code == 403

    # Plant head: can view + approve SOP, cannot upload doc or author/revise SOP
    assert client.get("/api/documents", headers=plant_head).status_code == 200
    assert (
        client.post(
            "/api/documents",
            headers=plant_head,
            data={"asset_id": str(asset_id), "title": "PH Blocked"},
            files={"file": ("ph.pdf", PDF_BYTES, "application/pdf")},
        ).status_code
        == 403
    )
    assert client.post("/api/sops", headers=plant_head, json={"sop_code": f"SOP-PH-{tag}", "title": "PH Blocked"}).status_code == 403
    app_ph = client.post(
        f"/api/sops/{sop_id}/action/approve",
        headers=plant_head,
        json={"signature_password": "PlantHead@123", "signature_meaning": "Plant Head SOP sign-off", "content_rev": 1},
    )
    assert app_ph.status_code == 200, app_ph.text
    assert client.post(f"/api/sops/{sop_id}/action/revise", headers=plant_head, json={}).status_code == 403

    # Engineer revises approved SOP -> working draft revision (explicit revision_id required for approval)
    rev_res = client.post(f"/api/sops/{sop_id}/action/revise", headers=engineer, json={})
    assert rev_res.status_code == 200
    rev_id = rev_res.json()["revision_id"]

    # Quality manager can upload, approve, and archive
    up_qa = client.post(
        f"/api/assets/{asset_id}/documents",
        headers=quality,
        data={"title": f"QA Cert {tag}", "doc_type": "ce_certificate"},
        files={"file": ("qa.pdf", PDF_BYTES, "application/pdf")},
    )
    assert up_qa.status_code == 201, up_qa.text
    assert (
        client.post(
            f"/api/sops/{sop_id}/action/approve",
            headers=quality,
            json={"revision_id": rev_id, "signature_password": "Quality@123", "signature_meaning": "QA SOP sign-off", "content_rev": 1},
        ).status_code
        == 200
    )
    assert client.post(f"/api/sops/{sop_id}/action/archive", headers=quality, json={}).status_code == 200


def test_document_sop_custom_roles_and_live_role_editor_toggle(client):
    admin = login(client, "superadmin@cmms.test", "SuperAdmin@123")
    tag = uuid.uuid4().hex[:6].upper()
    asset_id = _make_asset(client, admin, f"CustomDoc-{tag}")

    r_view_name = f"doc_viewer_{tag.lower()}"
    r_mgr_name = f"doc_author_{tag.lower()}"
    r_view = client.post("/api/roles", headers=admin, json={"name": r_view_name, "display_name": "Doc Viewer", "privileges": ["doc.view"]})
    r_mgr = client.post("/api/roles", headers=admin, json={"name": r_mgr_name, "display_name": "Doc Author", "privileges": ["doc.view", "doc.manage"]})
    assert r_view.status_code == 201 and r_mgr.status_code == 201
    r_view_id = r_view.json()["id"]

    u_view_email = f"{r_view_name}@cmms.test"
    u_mgr_email = f"{r_mgr_name}@cmms.test"
    with SessionLocal() as db:
        for em, rn in ((u_view_email, r_view_name), (u_mgr_email, r_mgr_name)):
            db.add(
                m.User(
                    name=rn,
                    full_name=rn,
                    username=rn,
                    email=em,
                    password_hash=hash_password("CustomDocPass@123"),
                    role=rn,
                    organization_id=1,
                    site_id=1,
                    status="active",
                )
            )
        db.commit()

    hdr_view = login(client, u_view_email, "CustomDocPass@123")
    hdr_mgr = login(client, u_mgr_email, "CustomDocPass@123")

    assert "documents" in client.get("/api/me", headers=hdr_view).json()["menu"]
    assert client.get("/api/documents", headers=hdr_view).status_code == 200
    assert client.get("/api/sops", headers=hdr_view).status_code == 200
    assert (
        client.post(
            "/api/documents",
            headers=hdr_view,
            data={"asset_id": str(asset_id), "title": "Blocked Upload"},
            files={"file": ("v.pdf", PDF_BYTES, "application/pdf")},
        ).status_code
        == 403
    )
    assert client.post("/api/sops", headers=hdr_view, json={"sop_code": f"SOP-CV-{tag}", "title": "Blocked SOP"}).status_code == 403

    # doc.view + doc.manage: can upload and author SOP, cannot approve
    assert (
        client.post(
            "/api/documents",
            headers=hdr_mgr,
            data={"asset_id": str(asset_id), "title": f"Author Doc {tag}"},
            files={"file": ("a.pdf", PDF_BYTES, "application/pdf")},
        ).status_code
        == 201
    )
    sop_res = client.post("/api/sops", headers=hdr_mgr, json={"sop_code": f"SOP-CM-{tag}", "title": f"Author SOP {tag}"})
    assert sop_res.status_code == 201
    sop_id = sop_res.json()["id"]
    assert client.post(f"/api/sops/{sop_id}/action/approve", headers=hdr_mgr, json={"signature_password": "CustomDocPass@123"}).status_code == 403

    # Toggling checkboxes in Role Editor immediately grants doc.manage + sop.approve and can revoke doc.view
    assert client.put(f"/api/roles/{r_view_id}", headers=admin, json={"privileges": ["doc.view", "doc.manage", "sop.approve"]}).status_code == 200
    assert (
        client.post(
            "/api/documents",
            headers=hdr_view,
            data={"asset_id": str(asset_id), "title": f"Toggled Upload {tag}"},
            files={"file": ("tg.pdf", PDF_BYTES, "application/pdf")},
        ).status_code
        == 201
    )
    assert (
        client.post(
            f"/api/sops/{sop_id}/action/approve",
            headers=hdr_view,
            json={"signature_password": "CustomDocPass@123", "signature_meaning": "Toggled Approver", "content_rev": 1},
        ).status_code
        == 200
    )

    assert client.put(f"/api/roles/{r_view_id}", headers=admin, json={"privileges": []}).status_code == 200
    assert client.get("/api/documents", headers=hdr_view).status_code == 403
    assert client.get("/api/sops", headers=hdr_view).status_code == 403


def test_existing_db_builtin_roles_sync_doc_sop_permissions(client):
    with SessionLocal() as db:
        for role_name in ("maintenance_manager", "maintenance_engineer", "plant_head", "technician", "quality_manager"):
            row = db.scalar(select(m.CustomRole).where(m.CustomRole.name == role_name))
            assert row is not None
            row.privileges = [
                p for p in (row.privileges or []) if p not in ("doc.view", "doc.manage", "sop.approve")
            ]
        db.commit()

        ensure_builtin_roles(db)

        mgr = db.scalar(select(m.CustomRole).where(m.CustomRole.name == "maintenance_manager"))
        eng = db.scalar(select(m.CustomRole).where(m.CustomRole.name == "maintenance_engineer"))
        ph = db.scalar(select(m.CustomRole).where(m.CustomRole.name == "plant_head"))
        tech = db.scalar(select(m.CustomRole).where(m.CustomRole.name == "technician"))
        qa = db.scalar(select(m.CustomRole).where(m.CustomRole.name == "quality_manager"))
        store = db.scalar(select(m.CustomRole).where(m.CustomRole.name == "store_manager"))

        assert {"doc.view", "doc.manage", "sop.approve"}.issubset(set(mgr.privileges or []))
        assert {"doc.view", "doc.manage"}.issubset(set(eng.privileges or []))
        assert "sop.approve" not in (eng.privileges or [])
        assert {"doc.view", "sop.approve"}.issubset(set(ph.privileges or []))
        assert "doc.manage" not in (ph.privileges or [])
        assert "doc.view" in (tech.privileges or [])
        assert "doc.manage" not in (tech.privileges or [])
        assert {"doc.view", "doc.manage", "sop.approve"}.issubset(set(qa.privileges or []))
        assert "doc.view" not in (store.privileges or [])


def test_unchecking_builtin_role_doc_view_persists_across_roles_reload_and_restart(client):
    admin = login(client, "superadmin@cmms.test", "SuperAdmin@123")
    tech_role = next(r for r in client.get("/api/roles", headers=admin).json() if r["name"] == "technician")
    orig_privs = list(tech_role["privileges"])
    assert "doc.view" in orig_privs

    reduced_privs = [p for p in orig_privs if p != "doc.view"]
    try:
        upd = client.put(f"/api/roles/{tech_role['id']}", headers=admin, json={"privileges": reduced_privs})
        assert upd.status_code == 200, upd.text
        assert "doc.view" not in upd.json()["privileges"]

        # Refreshing /api/roles (which calls ensure_builtin_roles) must NOT re-add doc.view
        reloaded = next(r for r in client.get("/api/roles", headers=admin).json() if r["name"] == "technician")
        assert reloaded["privileges"] == reduced_privs

        # Explicit startup sync must ALSO respect the Admin revocation
        with SessionLocal() as db:
            ensure_builtin_roles(db)
            row = db.scalar(select(m.CustomRole).where(m.CustomRole.name == "technician"))
            assert "doc.view" not in (row.privileges or [])
            assert "doc.view" in (row.revoked_defaults or [])

        # Technician user immediately loses access to /api/documents, /api/sops, and doc.view permission
        tech = login(client, "tech@cmms.test", "Tech@123")
        me = client.get("/api/me", headers=tech).json()
        assert "doc.view" not in me["permissions"]
        assert client.get("/api/documents", headers=tech).status_code == 403
        assert client.get("/api/sops", headers=tech).status_code == 403

        # Re-checking doc.view in Role Editor restores access cleanly
        restored = client.put(f"/api/roles/{tech_role['id']}", headers=admin, json={"privileges": orig_privs})
        assert restored.status_code == 200
        assert "doc.view" in restored.json()["privileges"]
        assert client.get("/api/documents", headers=tech).status_code == 200
        assert client.get("/api/sops", headers=tech).status_code == 200
    finally:
        client.put(f"/api/roles/{tech_role['id']}", headers=admin, json={"privileges": orig_privs})


def test_sop_author_cannot_self_approve_own_authored_or_revised_sop(client):
    admin = login(client, "superadmin@cmms.test", "SuperAdmin@123")
    quality = login(client, "quality@cmms.test", "Quality@123")
    manager = login(client, "manager@cmms.test", "Manager@123")
    plant_head = login(client, "planthead@cmms.test", "PlantHead@123")
    tag = uuid.uuid4().hex[:6].upper()

    # Quality Manager authors an SOP -> cannot approve their own SOP (403)
    qa_sop = client.post(
        "/api/sops",
        headers=quality,
        json={"sop_code": f"SOP-QA-{tag}", "title": f"QA Self-Approval Check {tag}"},
    )
    assert qa_sop.status_code == 201, qa_sop.text
    qa_sid = qa_sop.json()["id"]
    self_app = client.post(
        f"/api/sops/{qa_sid}/action/approve",
        headers=quality,
        json={"signature_password": "Quality@123", "signature_meaning": "Self approval blocked"},
    )
    assert self_app.status_code == 403, self_app.text

    # Maintenance Manager (different approver) approves v1.0 -> 200
    peer_app = client.post(
        f"/api/sops/{qa_sid}/action/approve",
        headers=manager,
        json={"signature_password": "Manager@123", "signature_meaning": "Independent peer approval", "content_rev": 1},
    )
    assert peer_app.status_code == 200, peer_app.text

    # Maintenance Manager revises v1.0 -> v1.1 working draft -> now Maintenance Manager cannot self-approve v1.1, Plant Head can
    rev = client.post(f"/api/sops/{qa_sid}/action/revise", headers=manager, json={})
    assert rev.status_code == 200, rev.text
    rev_id = rev.json()["revision_id"]
    assert (
        client.post(
            f"/api/sops/{qa_sid}/action/approve",
            headers=manager,
            json={"revision_id": rev_id, "signature_password": "Manager@123", "signature_meaning": "Self revise approval blocked", "content_rev": 1},
        ).status_code
        == 403
    )
    assert (
        client.post(
            f"/api/sops/{qa_sid}/action/approve",
            headers=plant_head,
            json={"revision_id": rev_id, "signature_password": "PlantHead@123", "signature_meaning": "Independent Plant Head approval", "content_rev": 1},
        ).status_code
        == 200
    )

    # Admin is ALSO blocked from approving an SOP they authored (no admin exemption)
    adm_sop = client.post(
        "/api/sops",
        headers=admin,
        json={"sop_code": f"SOP-ADM-{tag}", "title": f"Admin Self-Approve Blocked {tag}"},
    )
    assert adm_sop.status_code == 201
    adm_sid = adm_sop.json()["id"]
    adm_self = client.post(
        f"/api/sops/{adm_sid}/action/approve",
        headers=admin,
        json={"signature_password": "SuperAdmin@123", "signature_meaning": "Admin self release", "content_rev": 1},
    )
    assert adm_self.status_code == 403, adm_self.text
    assert "You cannot approve an SOP that you authored or revised" in adm_self.json()["detail"]

    # Another authorized approver (e.g. Quality Manager) can approve Admin's SOP
    assert (
        client.post(
            f"/api/sops/{adm_sid}/action/approve",
            headers=quality,
            json={"signature_password": "Quality@123", "signature_meaning": "Independent approval of Admin SOP", "content_rev": 1},
        ).status_code
        == 200
    )

    # Legacy SOP with author_id=NULL blocks approval when normalized author_name matches approver
    with SessionLocal() as db:
        legacy_sop = m.SOPDocument(
            organization_id=1,
            site_id=1,
            sop_code=f"SOP-LEG-{tag}",
            title=f"Legacy SOP {tag}",
            status="draft",
            author_id=None,
            author_name="  anita   MANAGER ",
        )
        db.add(legacy_sop)
        db.commit()
        leg_sid = legacy_sop.id

    leg_self = client.post(
        f"/api/sops/{leg_sid}/action/approve",
        headers=manager,
        json={"signature_password": "Manager@123", "signature_meaning": "Legacy self approve", "content_rev": 1},
    )
    assert leg_self.status_code == 403, leg_self.text
    assert (
        client.post(
            f"/api/sops/{leg_sid}/action/approve",
            headers=plant_head,
            json={"signature_password": "PlantHead@123", "signature_meaning": "Independent approval of legacy SOP", "content_rev": 1},
        ).status_code
        == 200
    )


def test_sop_reject_workflow_visible_to_other_users_and_revisable(client):
    engineer = login(client, "engineer@cmms.test", "Engineer@123")
    plant_head = login(client, "planthead@cmms.test", "PlantHead@123")
    tech = login(client, "tech@cmms.test", "Tech@123")
    tag = uuid.uuid4().hex[:6].upper()

    # Engineer authors a draft SOP
    created = client.post(
        "/api/sops",
        headers=engineer,
        json={"sop_code": f"SOP-REJ-{tag}", "title": f"Reject Flow SOP {tag}"},
    )
    assert created.status_code == 201, created.text
    sid = created.json()["id"]

    # Non-approver (Engineer / Technician) cannot reject -> 403
    assert client.post(f"/api/sops/{sid}/action/reject", headers=engineer, json={"reason": "Nope", "content_rev": 1}).status_code == 403
    assert client.post(f"/api/sops/{sid}/action/reject", headers=tech, json={"reason": "Nope", "content_rev": 1}).status_code == 403

    # Plant Head rejects the draft SOP with a reason -> 200
    rej = client.post(
        f"/api/sops/{sid}/action/reject",
        headers=plant_head,
        json={"reason": "Add LOTO step before restart", "content_rev": 1},
    )
    assert rej.status_code == 200, rej.text
    assert rej.json()["status"] == "rejected"
    assert rej.json()["rejected_by"] == "Ravi Plant Head"
    assert rej.json()["rejection_reason"] == "Add LOTO step before restart"

    # Rejecting an already-rejected SOP -> 409
    assert client.post(f"/api/sops/{sid}/action/reject", headers=plant_head, json={}).status_code == 409

    # Other users (Engineer, Technician) see rejected status, reviewer, and reason in /api/sops
    for hdr in (engineer, tech):
        row = next(s for s in client.get("/api/sops", headers=hdr).json() if s["id"] == sid)
        assert row["status"] == "rejected"
        assert row["rejected_by"] == "Ravi Plant Head"
        assert row["rejection_reason"] == "Add LOTO step before restart"

    # Engineer revises rejected SOP -> returns to draft v1.1 and clears rejection fields
    rev = client.post(f"/api/sops/{sid}/action/revise", headers=engineer, json={})
    assert rev.status_code == 200, rev.text
    assert rev.json()["status"] == "draft"
    assert rev.json()["version"] == "1.1"
    assert rev.json()["rejected_by"] == ""
    assert rev.json()["rejection_reason"] == ""


def test_sop_approve_status_guard(client):
    """Only draft SOPs can be approved; non-draft returns 409 before self-approval and before e-sig recording."""
    tag = uuid.uuid4().hex[:6].upper()
    manager = login(client, "manager@cmms.test", "Manager@123")
    plant_head = login(client, "planthead@cmms.test", "PlantHead@123")
    quality = login(client, "quality@cmms.test", "Quality@123")

    # 1. Manager (who has sop.approve) creates draft -> peer Plant Head approves (1 e-sig recorded)
    c1 = client.post("/api/sops", headers=manager, json={"sop_code": f"SOP-STAT1-{tag}", "title": f"Status Guard {tag}"})
    assert c1.status_code == 201
    sid1 = c1.json()["id"]
    ok1 = client.post(f"/api/sops/{sid1}/action/approve", headers=plant_head, json={"signature_password": "PlantHead@123", "signature_meaning": "Approve v1.0", "content_rev": 1})
    assert ok1.status_code == 200
    assert ok1.json()["status"] == "approved"

    # Re-approving an already-approved SOP -> 409 for both peer approver (quality) and author-approver (manager: status check fires before self-approval!)
    for hdr, pwd in ((quality, "Quality@123"), (manager, "Manager@123")):
        r = client.post(f"/api/sops/{sid1}/action/approve", headers=hdr, json={"signature_password": pwd, "signature_meaning": "Dup"})
        assert r.status_code == 409
        assert r.json()["detail"] == "Cannot approve SOP in status 'approved'; only draft SOPs can be approved."

    # 2. Archive -> Approving archived SOP -> 409, no extra e-sig
    assert client.post(f"/api/sops/{sid1}/action/archive", headers=plant_head, json={}).status_code == 200
    for hdr, pwd in ((quality, "Quality@123"), (manager, "Manager@123")):
        r = client.post(f"/api/sops/{sid1}/action/approve", headers=hdr, json={"signature_password": pwd, "signature_meaning": "Archived"})
        assert r.status_code == 409
        assert r.json()["detail"] == "Cannot approve SOP in status 'archived'; only draft SOPs can be approved."

    with SessionLocal() as db:
        esig_count_1 = db.query(m.ElectronicSignature).filter_by(entity_type="sop_document", entity_id=sid1).count()
        assert esig_count_1 == 1

    # 3. Rejected SOP cannot be approved directly -> 409 before self-approval & e-sig; revising to draft allows approval
    c2 = client.post("/api/sops", headers=manager, json={"sop_code": f"SOP-STAT2-{tag}", "title": f"Status Guard Rej {tag}"})
    assert c2.status_code == 201
    sid2 = c2.json()["id"]
    assert client.post(f"/api/sops/{sid2}/action/reject", headers=plant_head, json={"reason": "Needs update", "content_rev": 1}).status_code == 200

    for hdr, pwd in ((quality, "Quality@123"), (manager, "Manager@123")):
        r = client.post(f"/api/sops/{sid2}/action/approve", headers=hdr, json={"signature_password": pwd, "signature_meaning": "Rejected"})
        assert r.status_code == 409
        assert r.json()["detail"] == "Cannot approve SOP in status 'rejected'; only draft SOPs can be approved."

    with SessionLocal() as db:
        assert db.query(m.ElectronicSignature).filter_by(entity_type="sop_document", entity_id=sid2).count() == 0

    rev_s2 = client.post(f"/api/sops/{sid2}/action/revise", headers=manager, json={}).json()
    assert rev_s2["status"] == "draft"
    assert client.post(
        f"/api/sops/{sid2}/action/approve",
        headers=quality,
        json={"signature_password": "Quality@123", "signature_meaning": "Approved v1.1", "content_rev": rev_s2["content_rev"]},
    ).status_code == 200




