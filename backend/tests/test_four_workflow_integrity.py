"""Targeted, migration, and concurrency regression tests for the four workflow integrity fixes."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import os
import tempfile
import uuid

from alembic import command
from alembic.config import Config
import pytest
from sqlalchemy import create_engine, inspect as sa_inspect, select, text

from conftest import login
from app import models as m
from app.db import SessionLocal, normalize_database_url
from app.main import app


DEMO_ADMIN = ("superadmin@cmms.test", "SuperAdmin@123")
DEMO_MGR = ("manager@cmms.test", "Manager@123")
DEMO_ENG = ("engineer@cmms.test", "Engineer@123")
DEMO_TECH = ("tech@cmms.test", "Tech@123")
DEMO_PH = ("planthead@cmms.test", "PlantHead@123")
DEMO_QA = ("quality@cmms.test", "Quality@123")
DEMO_STORE = ("store@cmms.test", "Store@123")


def _new_asset(client, admin_headers, name: str) -> dict:
    locs = client.get("/api/locations", headers=admin_headers).json()
    assets = client.get("/api/assets?limit=500", headers=admin_headers).json()
    parent_sys = next((a["id"] for a in assets if a.get("tier") == "system"), None)
    r = client.post(
        "/api/assets",
        headers=admin_headers,
        json={
            "name": name,
            "category": "CNC",
            "location_id": locs[0]["id"],
            "parent_id": parent_sys,
            "criticality": "B",
            "requires_calibration": False,
        },
    )
    assert r.status_code == 201, r.text
    return r.json()


# =============================================================================
# 1. SOP REVISION — PRESERVE CURRENT APPROVED VERSION
# =============================================================================

def test_sop_revision_preserves_approved_version_reject_and_promote(client):
    admin = login(client, *DEMO_ADMIN)
    eng = login(client, *DEMO_ENG)
    mgr = login(client, *DEMO_MGR)
    ph = login(client, *DEMO_PH)
    qa = login(client, *DEMO_QA)
    tag = uuid.uuid4().hex[:6].upper()
    code = f"SOP-REV-{tag}"

    # Create initial v1.0 draft by engineer -> approve by manager
    c_res = client.post(
        "/api/sops",
        headers=eng,
        json={
            "sop_code": code,
            "title": f"Spindle SOP {tag}",
            "category": "Maintenance",
            "version": "1.0",
            "purpose": "Original purpose v1.0",
            "safety_precautions": "Wear PPE",
            "procedure_steps": ["Step 1", "Step 2"],
        },
    )
    assert c_res.status_code == 201, c_res.text
    sop_id = c_res.json()["id"]

    app_v1 = client.post(
        f"/api/sops/{sop_id}/action/approve",
        headers=mgr,
        json={"signature_password": DEMO_MGR[1], "signature_meaning": "Approve v1.0", "content_rev": 1},
    )
    assert app_v1.status_code == 200, app_v1.text
    assert app_v1.json()["version"] == "1.0"
    assert app_v1.json()["status"] == "approved"

    # Engineer creates New Rev (v1.1 draft) -> v1.0 MUST remain approved & active!
    rev1 = client.post(f"/api/sops/{sop_id}/action/revise", headers=eng, json={})
    assert rev1.status_code == 200, rev1.text
    rev1_data = rev1.json()
    assert rev1_data["version"] == "1.1"
    assert rev1_data["status"] == "draft"
    assert rev1_data["effective_status"] == "approved"
    assert rev1_data["effective_version"] == "1.0"
    rev1_id = rev1_data["revision_id"]
    assert rev1_id is not None

    # Only one active draft allowed per SOP
    dup_rev = client.post(f"/api/sops/{sop_id}/action/revise", headers=mgr, json={})
    assert dup_rev.status_code == 409

    # GET /api/sops still lists effective v1.0 Approved AND exposes v1.1 draft pending_revision
    sops_list = client.get("/api/sops", headers=qa).json()
    row = next(s for s in sops_list if s["id"] == sop_id)
    assert row["status"] == "approved"
    assert row["version"] == "1.0"
    assert row["approved_by"] == "Anita Manager"
    assert row["pending_revision"]["id"] == rev1_id
    assert row["pending_revision"]["version"] == "1.1"
    assert row["pending_revision"]["status"] == "draft"

    # Edit v1.1 working revision: v1.0 approved SOP stays unchanged; editing approved SOP directly returns 409
    assert (
        client.put(
            f"/api/sops/{sop_id}",
            headers=eng,
            json={"title": "Direct mutation blocked"},
        ).status_code
        == 409
    )
    edit_v11 = client.put(
        f"/api/sops/{sop_id}/revisions/{rev1_id}",
        headers=eng,
        json={
            "title": f"Press LOTO Rev {tag} — Edited v1.1",
            "purpose": "Updated LOTO isolation revision",
            "safety_precautions": "Wear arc-flash suit and verify zero energy",
            "procedure_steps": ["Isolate 415V breaker", "Verify zero voltage", "Apply personal lock", "Tag out"],
        },
    )
    assert edit_v11.status_code == 200, edit_v11.text
    assert edit_v11.json()["title"] == f"Press LOTO Rev {tag} — Edited v1.1"
    row_after_edit = next(s for s in client.get("/api/sops", headers=qa).json() if s["id"] == sop_id)
    assert row_after_edit["title"] == f"Spindle SOP {tag}"
    assert row_after_edit["procedure_steps"] == ["Step 1", "Step 2"]
    assert row_after_edit["pending_revision"]["title"] == f"Press LOTO Rev {tag} — Edited v1.1"
    assert len(row_after_edit["pending_revision"]["procedure_steps"]) == 4

    # Approving or rejecting without explicit revision_id when a working draft exists returns 422 (no auto-pick, no esig)
    esig_before = len(client.get(f"/api/signatures?entity_type=sop_document&entity_id={sop_id}", headers=qa).json())
    assert (
        client.post(
            f"/api/sops/{sop_id}/action/approve",
            headers=qa,
            json={"signature_password": DEMO_QA[1], "signature_meaning": "Missing rev id", "content_rev": 1},
        ).status_code
        == 422
    )
    assert client.post(f"/api/sops/{sop_id}/action/reject", headers=ph, json={"reason": "Missing rev id", "content_rev": 1}).status_code == 422
    esig_after = len(client.get(f"/api/signatures?entity_type=sop_document&entity_id={sop_id}", headers=qa).json())
    assert esig_after == esig_before

    # Admin starts a new SOP revision on another approved SOP -> even Admin cannot self-approve own revision
    c_adm = client.post(
        "/api/sops",
        headers=eng,
        json={"sop_code": f"SOP-ADMREV-{tag}", "title": f"Admin Rev {tag}", "version": "1.0"},
    )
    sid_adm = c_adm.json()["id"]
    assert client.post(
        f"/api/sops/{sid_adm}/action/approve",
        headers=qa,
        json={"signature_password": DEMO_QA[1], "signature_meaning": "Approve v1.0", "content_rev": 1},
    ).status_code == 200
    adm_rev = client.post(f"/api/sops/{sid_adm}/action/revise", headers=admin, json={}).json()
    assert client.post(
        f"/api/sops/{sid_adm}/action/approve",
        headers=admin,
        json={
            "revision_id": adm_rev["revision_id"],
            "signature_password": DEMO_ADMIN[1],
            "signature_meaning": "Self approve blocked",
            "content_rev": 1,
        },
    ).status_code == 403

    # Rejecting v1.1 leaves v1.0 approved and active; v1.1 is rejected
    rej1 = client.post(
        f"/api/sops/{sop_id}/action/reject",
        headers=ph,
        json={"revision_id": rev1_id, "reason": "Add torque table", "content_rev": 2},
    )
    assert rej1.status_code == 200, rej1.text
    assert rej1.json()["status"] == "rejected"
    assert rej1.json()["version"] == "1.1"
    assert rej1.json()["effective_status"] == "approved"
    assert rej1.json()["effective_version"] == "1.0"

    row_after_rej = next(s for s in client.get("/api/sops", headers=qa).json() if s["id"] == sop_id)
    assert row_after_rej["status"] == "approved"
    assert row_after_rej["version"] == "1.0"
    assert row_after_rej["pending_revision"]["status"] == "rejected"
    assert row_after_rej["pending_revision"]["rejection_reason"] == "Add torque table"

    # Editing a rejected working revision must fail with 409
    assert (
        client.put(
            f"/api/sops/{sop_id}/revisions/{rev1_id}",
            headers=eng,
            json={"title": "Cannot edit rejected"},
        ).status_code
        == 409
    )

    # Approving a rejected revision explicitly must fail with 409
    assert (
        client.post(
            f"/api/sops/{sop_id}/action/approve",
            headers=qa,
            json={"revision_id": rev1_id, "signature_password": DEMO_QA[1], "signature_meaning": "Bad"},
        ).status_code
        == 409
    )

    # Open v1.2 after v1.1 rejection (inherits v1.1 edits), refine v1.2, then explicitly approve v1.2
    rev2 = client.post(f"/api/sops/{sop_id}/action/revise", headers=eng, json={})
    assert rev2.status_code == 200, rev2.text
    rev2_id = rev2.json()["revision_id"]
    assert rev2.json()["version"] == "1.2"
    edit_v12 = client.put(
        f"/api/sops/{sop_id}/revisions/{rev2_id}",
        headers=eng,
        json={
            "title": f"Press LOTO Rev {tag} — Final v1.2",
            "procedure_steps": ["Isolate 415V breaker", "Verify zero energy", "Torque bolts to 45 Nm"],
        },
    )
    assert edit_v12.status_code == 200

    # Wrong revision_id pointing to another SOP -> 404
    assert (
        client.post(
            f"/api/sops/{sop_id}/action/approve",
            headers=qa,
            json={
                "revision_id": adm_rev["revision_id"],
                "signature_password": DEMO_QA[1],
                "signature_meaning": "Mismatch",
            },
        ).status_code
        == 404
    )

    app_v2 = client.post(
        f"/api/sops/{sop_id}/action/approve",
        headers=qa,
        json={"revision_id": rev2_id, "signature_password": DEMO_QA[1], "signature_meaning": "Approve v1.2", "content_rev": 2},
    )
    assert app_v2.status_code == 200, app_v2.text
    assert app_v2.json()["status"] == "approved"
    assert app_v2.json()["version"] == "1.2"

    row_promoted = next(s for s in client.get("/api/sops", headers=qa).json() if s["id"] == sop_id)
    assert row_promoted["status"] == "approved"
    assert row_promoted["version"] == "1.2"
    assert row_promoted["title"] == f"Press LOTO Rev {tag} — Final v1.2"
    assert row_promoted["procedure_steps"] == ["Isolate 415V breaker", "Verify zero energy", "Torque bolts to 45 Nm"]
    assert row_promoted["pending_revision"] is None

    vers = client.get(f"/api/sops/{sop_id}/versions", headers=qa).json()
    assert any(v["version"] == "1.0" and v["status"] == "approved" for v in vers)
    assert any(v["version"] == "1.0" and v["status"] == "archived" for v in vers)
    assert any(v["version"] == "1.1" and v["status"] == "rejected" for v in vers)
    assert any(v["version"] == "1.2" and v["status"] == "approved" for v in vers)


def test_sop_concurrent_revise_and_concurrent_approve(client):
    eng = login(client, *DEMO_ENG)
    mgr = login(client, *DEMO_MGR)
    qa = login(client, *DEMO_QA)
    tag = uuid.uuid4().hex[:6].upper()

    sop = client.post(
        "/api/sops",
        headers=eng,
        json={"sop_code": f"SOP-CONC-{tag}", "title": f"Concurrent SOP {tag}", "version": "1.0"},
    ).json()
    sid = sop["id"]
    assert (
        client.post(
            f"/api/sops/{sid}/action/approve",
            headers=mgr,
            json={"signature_password": DEMO_MGR[1], "signature_meaning": "Approve 1.0", "content_rev": 1},
        ).status_code
        == 200
    )

    from fastapi.testclient import TestClient

    def do_revise():
        tc = TestClient(app)
        try:
            h = login(tc, *DEMO_ENG)
            return tc.post(f"/api/sops/{sid}/action/revise", headers=h, json={}).status_code
        finally:
            tc.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(do_revise)
        f2 = pool.submit(do_revise)
        rev_codes = sorted([f1.result(), f2.result()])
    assert rev_codes == [200, 409], f"Expected [200, 409] for concurrent revise, got {rev_codes}"

    row = next(s for s in client.get("/api/sops", headers=qa).json() if s["id"] == sid)
    rev_id = row["pending_revision"]["id"]
    rev_crev = row["pending_revision"]["content_rev"]

    def do_approve():
        tc = TestClient(app)
        try:
            h = login(tc, *DEMO_QA)
            return tc.post(
                f"/api/sops/{sid}/action/approve",
                headers=h,
                json={"revision_id": rev_id, "signature_password": DEMO_QA[1], "signature_meaning": "Race approve", "content_rev": rev_crev},
            ).status_code
        finally:
            tc.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        a1 = pool.submit(do_approve)
        a2 = pool.submit(do_approve)
        app_codes = sorted([a1.result(), a2.result()])
    assert app_codes == [200, 409], f"Expected [200, 409] for concurrent approve, got {app_codes}"


# =============================================================================
# 3. INVENTORY — SAFE WORK-ORDER CANCELLATION & LEGACY RECONCILIATION
# =============================================================================

def _setup_part_and_bom_asset(client, admin, store, name_tag: str, *, initial_stock: int = 10, bom_qty: int = 2):
    whs = client.get("/api/warehouses", headers=store).json()
    wh_id = whs[0]["id"]
    part = client.post(
        "/api/parts",
        headers=store,
        json={
            "sku": f"SAFE-{name_tag}-{uuid.uuid4().hex[:4].upper()}",
            "name": f"Seal {name_tag}",
            "stock": initial_stock,
            "min_level": 1,
            "unit_cost": 100.0,
            "warehouse_id": wh_id,
        },
    ).json()
    asset = _new_asset(client, admin, f"Asset {name_tag} {uuid.uuid4().hex[:4]}")
    bom_res = client.post(
        f"/api/assets/{asset['id']}/bom",
        headers=admin,
        json={"part_id": part["id"], "qty_recommended": bom_qty, "notes": "Auto BOM"},
    )
    assert bom_res.status_code == 201, bom_res.text
    return asset, part, wh_id


def test_cancel_work_order_reservation_safety_cases_a_to_f(client):
    admin = login(client, *DEMO_ADMIN)
    mgr = login(client, *DEMO_MGR)
    eng = login(client, *DEMO_ENG)
    store = login(client, "store@cmms.test", "Store@123")
    tech = login(client, *DEMO_TECH)

    # Case A: Job A genuinely reserves 5, Job B has 2 unreserved BOM recommendations. Cancel Job B -> reserved remains 5
    asset_a, part, wh_id = _setup_part_and_bom_asset(client, admin, store, "CaseA", initial_stock=10, bom_qty=2)
    asset_b = _new_asset(client, admin, f"Asset CaseB {uuid.uuid4().hex[:4]}")
    assert client.post(f"/api/assets/{asset_b['id']}/bom", headers=admin, json={"part_id": part["id"], "qty_recommended": 2}).status_code == 201

    job_a = client.post("/api/jobs", headers=eng, json={"asset_id": asset_a["id"], "type": "repair", "title": "Job A", "priority": "high"}).json()
    client.post(f"/api/jobs/{job_a['id']}/action/send", headers=eng, json={})
    client.post(f"/api/jobs/{job_a['id']}/action/approve", headers=mgr, json={})
    client.post(f"/api/jobs/{job_a['id']}/action/start", headers=tech, json={})
    assert client.post(
        f"/api/jobs/{job_a['id']}/parts",
        headers=tech,
        json={"part_id": part["id"], "qty": 5, "warehouse_id": wh_id},
    ).status_code == 201

    job_b = client.post("/api/jobs", headers=eng, json={"asset_id": asset_b["id"], "type": "repair", "title": "Job B BOM Only", "priority": "medium"}).json()
    bom_row = job_b["parts"][0]
    assert bom_row["status"] == "recommended"
    assert bom_row["is_stock_reserved"] is False
    assert bom_row["reserved_qty"] == 0

    cancel_b = client.post(f"/api/jobs/{job_b['id']}/action/cancel", headers=mgr, json={"reason": "Not needed"})
    assert cancel_b.status_code == 200, cancel_b.text
    st_row = next(s for s in client.get(f"/api/inventory/stock?part_id={part['id']}", headers=store).json() if s["warehouse_id"] == wh_id)
    assert st_row["reserved_qty"] == 5
    assert st_row["on_hand"] == 10

    # Case C: Cancelling same WO twice returns 409 and changes no stock
    cancel_b2 = client.post(f"/api/jobs/{job_b['id']}/action/cancel", headers=mgr, json={"reason": "Retry cancel"})
    assert cancel_b2.status_code == 409
    st_row_c = next(s for s in client.get(f"/api/inventory/stock?part_id={part['id']}", headers=store).json() if s["warehouse_id"] == wh_id)
    assert st_row_c["reserved_qty"] == 5

    # Case B: Job C genuinely reserves 2 (total reserved = 7). Cancel Job C -> reserved becomes 5
    asset_c = _new_asset(client, admin, f"Asset CaseC {uuid.uuid4().hex[:4]}")
    job_c = client.post("/api/jobs", headers=eng, json={"asset_id": asset_c["id"], "type": "repair", "title": "Job C Reserved", "priority": "medium"}).json()
    assert client.post(
        f"/api/jobs/{job_c['id']}/parts",
        headers=tech,
        json={"part_id": part["id"], "qty": 2, "warehouse_id": wh_id},
    ).status_code == 201
    st_before_c = next(s for s in client.get(f"/api/inventory/stock?part_id={part['id']}", headers=store).json() if s["warehouse_id"] == wh_id)
    assert st_before_c["reserved_qty"] == 7

    assert client.post(f"/api/jobs/{job_c['id']}/action/cancel", headers=mgr, json={"reason": "Cancel C"}).status_code == 200
    st_after_c = next(s for s in client.get(f"/api/inventory/stock?part_id={part['id']}", headers=store).json() if s["warehouse_id"] == wh_id)
    assert st_after_c["reserved_qty"] == 5
    assert st_after_c["on_hand"] == 10

    # Case D: Job D has BOTH 2 recommended BOM parts AND 3 genuine reservations -> cancel releases ONLY 3 (reserved returns from 8 -> 5)
    asset_d = _new_asset(client, admin, f"Asset CaseD {uuid.uuid4().hex[:4]}")
    assert client.post(f"/api/assets/{asset_d['id']}/bom", headers=admin, json={"part_id": part["id"], "qty_recommended": 2}).status_code == 201
    job_d = client.post("/api/jobs", headers=eng, json={"asset_id": asset_d["id"], "type": "repair", "title": "Job D Mixed", "priority": "medium"}).json()
    assert client.post(
        f"/api/jobs/{job_d['id']}/parts",
        headers=tech,
        json={"part_id": part["id"], "qty": 3, "warehouse_id": wh_id},
    ).status_code == 201
    assert client.post(f"/api/jobs/{job_d['id']}/action/cancel", headers=mgr, json={"reason": "Mixed cancel"}).status_code == 200
    st_after_d = next(s for s in client.get(f"/api/inventory/stock?part_id={part['id']}", headers=store).json() if s["warehouse_id"] == wh_id)
    assert st_after_d["reserved_qty"] == 5
    assert st_after_d["on_hand"] == 10

    # Case E: Two concurrent cancellations do not release stock twice
    asset_e = _new_asset(client, admin, f"Asset CaseE {uuid.uuid4().hex[:4]}")
    job_e = client.post("/api/jobs", headers=eng, json={"asset_id": asset_e["id"], "type": "repair", "title": "Job E Conc", "priority": "medium"}).json()
    assert client.post(
        f"/api/jobs/{job_e['id']}/parts",
        headers=tech,
        json={"part_id": part["id"], "qty": 2, "warehouse_id": wh_id},
    ).status_code == 201

    from fastapi.testclient import TestClient

    def do_cancel():
        tc = TestClient(app)
        try:
            h = login(tc, *DEMO_MGR)
            return tc.post(f"/api/jobs/{job_e['id']}/action/cancel", headers=h, json={"reason": "Concurrent cancel"}).status_code
        finally:
            tc.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        c1 = pool.submit(do_cancel)
        c2 = pool.submit(do_cancel)
        c_codes = sorted([c1.result(), c2.result()])
    assert c_codes == [200, 409], f"Expected [200, 409] for concurrent cancel, got {c_codes}"
    st_after_e = next(s for s in client.get(f"/api/inventory/stock?part_id={part['id']}", headers=store).json() if s["warehouse_id"] == wh_id)
    assert st_after_e["reserved_qty"] == 5

    # Case F: Inconsistent stock reserved_qty < jp.reserved_qty rejects with 409 & rolls back without clamping to 0
    asset_f = _new_asset(client, admin, f"Asset CaseF {uuid.uuid4().hex[:4]}")
    job_f = client.post("/api/jobs", headers=eng, json={"asset_id": asset_f["id"], "type": "repair", "title": "Job F Corrupt", "priority": "medium"}).json()
    assert client.post(
        f"/api/jobs/{job_f['id']}/parts",
        headers=tech,
        json={"part_id": part["id"], "qty": 4, "warehouse_id": wh_id},
    ).status_code == 201
    with SessionLocal() as db:
        st_obj = db.scalar(select(m.InventoryStock).where(m.InventoryStock.warehouse_id == wh_id, m.InventoryStock.part_id == part["id"]))
        st_obj.reserved_qty = 2  # artificially inconsistent (< 4)
        db.commit()

    bad_cancel = client.post(f"/api/jobs/{job_f['id']}/action/cancel", headers=mgr, json={"reason": "Corrupt stock"})
    assert bad_cancel.status_code == 409
    # Job status rolled back to created and reserved_qty was NOT clamped to 0
    assert client.get(f"/api/jobs/{job_f['id']}", headers=mgr).json()["status"] == "created"
    st_after_f = next(s for s in client.get(f"/api/inventory/stock?part_id={part['id']}", headers=store).json() if s["warehouse_id"] == wh_id)
    assert st_after_f["reserved_qty"] == 2


def test_close_work_order_bom_recommended_and_reserved_stock_safety(client):
    """
    Closing a WO with unreserved BOM recommendations must never consume physical stock
    or stock reserved for another work order:
      - Physical stock on_hand = 5
      - Job A genuinely reserves 5 (available = 0)
      - Job B has 2 recommended BOM parts (unreserved)
      - Close Job B -> on_hand stays 5 and reserved_qty stays 5!
      - Close Job A -> issues Job A's 5 -> on_hand = 0, reserved_qty = 0!
    """
    admin = login(client, *DEMO_ADMIN)
    mgr = login(client, *DEMO_MGR)
    eng = login(client, *DEMO_ENG)
    tech = login(client, *DEMO_TECH)
    store = login(client, *DEMO_STORE)
    tech_id = client.get("/api/me", headers=tech).json()["id"]

    wh_list = client.get("/api/warehouses", headers=store).json()
    wh_id = wh_list[0]["id"]

    part = client.post(
        "/api/parts",
        headers=store,
        json={
            "sku": f"CLOSE-INV-{uuid.uuid4().hex[:6]}",
            "name": "Close Safety Seal",
            "category": "Seals",
            "stock": 5,
            "warehouse_id": wh_id,
            "min_level": 1,
            "unit_cost": 120.0,
        },
    ).json()

    asset_a = _new_asset(client, admin, f"CloseA {uuid.uuid4().hex[:4]}")
    job_a = client.post("/api/jobs", headers=eng, json={"asset_id": asset_a["id"], "type": "repair", "title": "Close Job A", "priority": "high", "assigned_to": tech_id}).json()
    assert client.post(
        f"/api/jobs/{job_a['id']}/parts",
        headers=tech,
        json={"part_id": part["id"], "qty": 5, "warehouse_id": wh_id},
    ).status_code == 201

    asset_b = _new_asset(client, admin, f"CloseB {uuid.uuid4().hex[:4]}")
    assert client.post(f"/api/assets/{asset_b['id']}/bom", headers=admin, json={"part_id": part["id"], "qty_recommended": 2}).status_code == 201
    job_b = client.post("/api/jobs", headers=tech, json={"asset_id": asset_b["id"], "type": "repair", "title": "Close Job B Recommended", "priority": "medium", "assigned_to": tech_id}).json()

    # Progress Job B to close (send -> approve by mgr -> start -> complete checklists -> work -> close)
    assert client.post(f"/api/jobs/{job_b['id']}/action/send", headers=tech, json={}).status_code == 200
    assert client.post(f"/api/jobs/{job_b['id']}/action/approve", headers=mgr, json={}).status_code == 200
    assert client.post(f"/api/jobs/{job_b['id']}/action/start", headers=tech, json={}).status_code == 200
    for step in client.get(f"/api/jobs/{job_b['id']}", headers=tech).json()["checklists"]:
        if step["is_mandatory"] and not step["is_completed"]:
            assert client.post(f"/api/jobs/{job_b['id']}/checklists/{step['id']}/toggle", headers=tech, json={"completed": True}).status_code == 200
    assert client.put(f"/api/jobs/{job_b['id']}/work", headers=tech, json={"breakdown_reason": "Inspect only", "action_taken": "Cleaned housing", "labour_hours": 1, "labour_rate": 100}).status_code == 200
    close_b = client.post(f"/api/jobs/{job_b['id']}/action/close", headers=tech, json={"signature_password": DEMO_TECH[1], "signature_meaning": "Close Job B"})
    assert close_b.status_code == 200, close_b.text

    st_after_b = next(s for s in client.get(f"/api/inventory/stock?part_id={part['id']}", headers=store).json() if s["warehouse_id"] == wh_id)
    assert st_after_b["on_hand"] == 5, f"Expected on_hand=5, got {st_after_b['on_hand']}"
    assert st_after_b["reserved_qty"] == 5, f"Expected reserved_qty=5, got {st_after_b['reserved_qty']}"
    assert (st_after_b["on_hand"] - st_after_b["reserved_qty"]) == 0
    assert close_b.json()["parts"][0]["status"] == "recommended"

    # Progress Job A (genuinely reserved 5) -> close -> consumes ONLY its own 5 reserved units cleanly
    assert client.post(f"/api/jobs/{job_a['id']}/action/send", headers=eng, json={}).status_code == 200
    assert client.post(f"/api/jobs/{job_a['id']}/action/approve", headers=mgr, json={}).status_code == 200
    assert client.post(f"/api/jobs/{job_a['id']}/action/start", headers=tech, json={}).status_code == 200
    for step in client.get(f"/api/jobs/{job_a['id']}", headers=tech).json()["checklists"]:
        if step["is_mandatory"] and not step["is_completed"]:
            assert client.post(f"/api/jobs/{job_a['id']}/checklists/{step['id']}/toggle", headers=tech, json={"completed": True}).status_code == 200
    assert client.put(f"/api/jobs/{job_a['id']}/work", headers=tech, json={"breakdown_reason": "Seal leak", "action_taken": "Replaced seals", "labour_hours": 2, "labour_rate": 100}).status_code == 200
    close_a = client.post(f"/api/jobs/{job_a['id']}/action/close", headers=tech, json={"signature_password": DEMO_TECH[1], "signature_meaning": "Close Job A"})
    assert close_a.status_code == 200, close_a.text

    st_after_a = next(s for s in client.get(f"/api/inventory/stock?part_id={part['id']}", headers=store).json() if s["warehouse_id"] == wh_id)
    assert st_after_a["on_hand"] == 0
    assert st_after_a["reserved_qty"] == 0


def test_migration_0026_legacy_inventory_reconciliation_and_upgrade_downgrade(tmp_path, monkeypatch):
    """Test upgrading a pre-0026 legacy schema classifies verified vs BOM vs ambiguous rows without altering balances."""
    legacy_db = tmp_path / "legacy_0025.db"
    db_url = normalize_database_url(f"sqlite:///{legacy_db}")
    monkeypatch.setenv("DATABASE_URL", db_url)
    eng = create_engine(db_url)
    try:
        # Build pre-0026 schema tables up to 0025 and stamp 0025_job_assigned_by_id
        with eng.begin() as conn:
            conn.execute(text("CREATE TABLE organizations (id INTEGER PRIMARY KEY, code VARCHAR(40), name VARCHAR(120))"))
            conn.execute(text("CREATE TABLE users (id INTEGER PRIMARY KEY, organization_id INTEGER, name VARCHAR(120), email VARCHAR(180))"))
            conn.execute(text("CREATE TABLE locations (id INTEGER PRIMARY KEY, organization_id INTEGER, name VARCHAR(120))"))
            conn.execute(text("CREATE TABLE assets (id INTEGER PRIMARY KEY, organization_id INTEGER, code VARCHAR(40), name VARCHAR(120), location_id INTEGER)"))
            conn.execute(text("CREATE TABLE warehouses (id INTEGER PRIMARY KEY, organization_id INTEGER, code VARCHAR(40), name VARCHAR(120))"))
            conn.execute(text("CREATE TABLE spare_parts (id INTEGER PRIMARY KEY, organization_id INTEGER, sku VARCHAR(60), name VARCHAR(120), stock INTEGER, unit_cost FLOAT)"))
            conn.execute(text("CREATE TABLE bom_items (id INTEGER PRIMARY KEY, organization_id INTEGER, asset_id INTEGER, part_id INTEGER, qty_recommended INTEGER)"))
            conn.execute(text("CREATE TABLE inventory_stock (id INTEGER PRIMARY KEY, organization_id INTEGER, warehouse_id INTEGER, part_id INTEGER, on_hand INTEGER, reserved_qty INTEGER)"))
            conn.execute(text("CREATE TABLE jobs (id INTEGER PRIMARY KEY, organization_id INTEGER, wo_number VARCHAR(40), type VARCHAR(20), asset_id INTEGER, title VARCHAR(200), status VARCHAR(30), created_at DATETIME)"))
            conn.execute(text("CREATE TABLE inventory_transactions (id INTEGER PRIMARY KEY, organization_id INTEGER, tx_type VARCHAR(30), part_id INTEGER, warehouse_id INTEGER, qty INTEGER, job_id INTEGER, reference VARCHAR(80), performed_by VARCHAR(120))"))
            conn.execute(text("CREATE TABLE job_parts (id INTEGER PRIMARY KEY, organization_id INTEGER, job_id INTEGER, part_id INTEGER, warehouse_id INTEGER, qty INTEGER, unit_cost FLOAT, status VARCHAR(20))"))
            conn.execute(text("CREATE TABLE sop_documents (id INTEGER PRIMARY KEY, organization_id INTEGER, sop_code VARCHAR(60), title VARCHAR(200), status VARCHAR(20), current_version VARCHAR(20))"))

        cfg = Config(os.path.join(os.path.dirname(os.path.dirname(__file__)), "alembic.ini"))
        cfg.set_main_option("sqlalchemy.url", db_url)
        cfg.set_main_option("script_location", os.path.join(os.path.dirname(os.path.dirname(__file__)), "alembic"))
        command.stamp(cfg, "0025_job_assigned_by_id")

        with eng.begin() as conn:
            conn.execute(text("INSERT INTO organizations (id, code, name) VALUES (1, 'ORG1', 'Org 1')"))
            conn.execute(text("INSERT INTO locations (id, organization_id, name) VALUES (1, 1, 'Plant A')"))
            conn.execute(text("INSERT INTO assets (id, organization_id, code, name, location_id) VALUES (1, 1, 'AST-1', 'Pump 1', 1)"))
            conn.execute(text("INSERT INTO warehouses (id, organization_id, code, name) VALUES (1, 1, 'WH-1', 'Main Store')"))
            conn.execute(text("INSERT INTO spare_parts (id, organization_id, sku, name, stock, unit_cost) VALUES (1, 1, 'SKU-1', 'Valve', 10, 50.0)"))
            conn.execute(text("INSERT INTO bom_items (id, organization_id, asset_id, part_id, qty_recommended) VALUES (1, 1, 1, 1, 2)"))
            conn.execute(text("INSERT INTO inventory_stock (id, organization_id, warehouse_id, part_id, on_hand, reserved_qty) VALUES (1, 1, 1, 1, 10, 3)"))
            conn.execute(text("INSERT INTO jobs (id, organization_id, wo_number, type, asset_id, title, status, created_at) VALUES (1, 1, 'WO-L1', 'repair', 1, 'Legacy Verified', 'created', '2026-01-01 00:00:00')"))
            conn.execute(text("INSERT INTO jobs (id, organization_id, wo_number, type, asset_id, title, status, created_at) VALUES (2, 1, 'WO-L2', 'repair', 1, 'Legacy BOM', 'created', '2026-01-01 00:00:00')"))
            conn.execute(text("INSERT INTO jobs (id, organization_id, wo_number, type, asset_id, title, status, created_at) VALUES (3, 1, 'WO-L3', 'repair', 1, 'Legacy Ambiguous', 'created', '2026-01-01 00:00:00')"))
            # Verified reservation: warehouse_id=1 + reserve tx qty=3 + stock reserved_qty=3
            conn.execute(text("INSERT INTO inventory_transactions (id, organization_id, tx_type, part_id, warehouse_id, qty, job_id, reference, performed_by) VALUES (1, 1, 'reserve', 1, 1, 3, 1, 'WO-L1', 'Tech')"))
            conn.execute(text("INSERT INTO job_parts (id, organization_id, job_id, part_id, warehouse_id, qty, unit_cost, status) VALUES (1, 1, 1, 1, 1, 3, 50.0, 'reserved')"))
            # Legacy BOM recommendation: warehouse_id=NULL, status='reserved', no reserve tx, matches bom_items
            conn.execute(text("INSERT INTO job_parts (id, organization_id, job_id, part_id, warehouse_id, qty, unit_cost, status) VALUES (2, 1, 2, 1, NULL, 2, 50.0, 'reserved')"))
            # Ambiguous historical row: warehouse_id=1, status='reserved', NO matching reserve tx
            conn.execute(text("INSERT INTO job_parts (id, organization_id, job_id, part_id, warehouse_id, qty, unit_cost, status) VALUES (3, 1, 3, 1, 1, 4, 50.0, 'reserved')"))

        # Upgrade to head (0026)
        command.upgrade(cfg, "head")

        with eng.connect() as conn:
            insp = sa_inspect(conn)
            assert "sop_revisions" in set(insp.get_table_names())
            rows = conn.execute(
                text("SELECT id, status, is_stock_reserved, reserved_stock_id, reserved_qty, reservation_source FROM job_parts ORDER BY id")
            ).fetchall()
            # Row 1 verified
            assert rows[0][1] == "reserved" and bool(rows[0][2]) is True and rows[0][3] == 1 and rows[0][4] == 3 and rows[0][5] == "warehouse_reservation"
            # Row 2 reclassified as bom_recommended
            assert rows[1][1] == "recommended" and bool(rows[1][2]) is False and rows[1][3] is None and rows[1][4] == 0 and rows[1][5] == "bom_recommended"
            # Row 3 flagged legacy_ambiguous (not released, not marked genuinely reserved)
            assert rows[2][1] == "reserved" and bool(rows[2][2]) is False and rows[2][3] is None and rows[2][4] == 0 and rows[2][5] == "legacy_ambiguous"
            # Inventory balances preserved untouched
            stock_bal = conn.execute(text("SELECT on_hand, reserved_qty FROM inventory_stock WHERE id = 1")).fetchone()
            assert (stock_bal[0], stock_bal[1]) == (10, 3)

        # Verify rollback safety (downgrade 0026 -> 0025 and re-upgrade cleanly)
        command.downgrade(cfg, "0025_job_assigned_by_id")
        with eng.connect() as conn:
            assert "sop_revisions" not in set(sa_inspect(conn).get_table_names())
        command.upgrade(cfg, "head")
    finally:
        eng.dispose()


# =============================================================================
# 4. WORK ORDERS — ASSIGNER SEPARATION OF DUTIES (PLAN & RESCHEDULE)
# =============================================================================

def test_assigner_separation_of_duties_plan_reschedule_and_concurrency(client):
    admin = login(client, *DEMO_ADMIN)
    mgr = login(client, *DEMO_MGR)
    eng = login(client, *DEMO_ENG)
    tech = login(client, *DEMO_TECH)

    tech_id = client.get("/api/me", headers=tech).json()["id"]
    admin_id = client.get("/api/me", headers=admin).json()["id"]

    # Create a dedicated super_admin and two test-scoped planner+approver users (do NOT alter production role grants)
    with SessionLocal() as db:
        from app.security import hash_password
        sfx = uuid.uuid4().hex[:6]
        planner_role_name = f"test_planner_{sfx}"
        if not db.scalar(select(m.CustomRole).where(m.CustomRole.name == planner_role_name)):
            db.add(m.CustomRole(
                name=planner_role_name,
                display_name="Test Planner Approver",
                privileges=["asset.view", "job.view", "job.create", "job.send", "job.plan", "job.approve"],
            ))
            db.flush()
        sa_email = f"super_{sfx}@cmms.test"
        pm_email = f"plan_mgr_{sfx}@cmms.test"
        pe_email = f"plan_eng_{sfx}@cmms.test"
        sa_user = m.User(
            name="Root SuperAdmin",
            full_name="Root SuperAdmin",
            email=sa_email,
            password_hash=hash_password("SuperPass@123"),
            role="super_admin",
            organization_id=1,
            status="active",
            must_reset_password=False,
        )
        pm_user = m.User(
            name="Planner Manager",
            full_name="Planner Manager",
            email=pm_email,
            password_hash=hash_password("PlanPass@123"),
            role=planner_role_name,
            organization_id=1,
            status="active",
            must_reset_password=False,
        )
        pe_user = m.User(
            name="Planner Engineer",
            full_name="Planner Engineer",
            email=pe_email,
            password_hash=hash_password("PlanPass@123"),
            role=planner_role_name,
            organization_id=1,
            status="active",
            must_reset_password=False,
        )
        db.add_all([sa_user, pm_user, pe_user])
        db.commit()
        sa_id, pm_id, pe_id = sa_user.id, pm_user.id, pe_user.id
    super_hdr = login(client, sa_email, "SuperPass@123")
    plan_mgr_hdr = login(client, pm_email, "PlanPass@123")
    plan_eng_hdr = login(client, pe_email, "PlanPass@123")

    # A. Authorized manager/planner assigns through Plan -> cannot approve (403); never auto-approves
    asset_a = _new_asset(client, admin, f"SoD Plan {uuid.uuid4().hex[:4]}")
    job_a = client.post("/api/jobs", headers=tech, json={"asset_id": asset_a["id"], "type": "repair", "title": "SoD Plan WO", "priority": "high"}).json()
    plan_res = client.post(
        f"/api/jobs/{job_a['id']}/action/plan",
        headers=plan_mgr_hdr,
        json={"assigned_to": tech_id, "assigned_by_id": 99999},  # client assigned_by_id must be ignored
    )
    assert plan_res.status_code == 200, plan_res.text
    assert plan_res.json()["status"] == "planned"
    assert plan_res.json()["assigned_by_id"] == pm_id
    assert "approve" not in plan_res.json()["actions"]

    # Plan assigner attempts approval -> 403
    assert client.post(f"/api/jobs/{job_a['id']}/action/approve", headers=plan_mgr_hdr, json={}).status_code == 403

    # F & G. Date-only reschedule & same-assignee reschedule preserve original assigner (pm_id)!
    resched_date_only = client.put(
        f"/api/jobs/{job_a['id']}/reschedule",
        headers=plan_eng_hdr,
        json={"estimated_hours": 5.0, "due_date": "2027-01-15"},
    )
    assert resched_date_only.status_code == 200
    assert resched_date_only.json()["assigned_by_id"] == pm_id

    resched_same_tech = client.put(
        f"/api/jobs/{job_a['id']}/reschedule",
        headers=plan_eng_hdr,
        json={"assigned_to": tech_id},
    )
    assert resched_same_tech.status_code == 200
    assert resched_same_tech.json()["assigned_by_id"] == pm_id

    # Unassigning must NOT clear assigned_by_id or allow Plan assigner to bypass approval restriction
    unassign_res = client.put(
        f"/api/jobs/{job_a['id']}/reschedule",
        headers=plan_mgr_hdr,
        json={"assigned_to": None},
    )
    assert unassign_res.status_code == 200
    assert unassign_res.json()["assigned_to"] is None
    assert unassign_res.json()["assigned_by_id"] == pm_id
    assert client.post(f"/api/jobs/{job_a['id']}/action/approve", headers=plan_mgr_hdr, json={}).status_code == 403

    # C. Independent authorized approver approves cleanly
    assert client.post(f"/api/jobs/{job_a['id']}/action/approve", headers=mgr, json={}).status_code == 200

    # B. Authorized planner assigns through Reschedule -> cannot approve (403); never auto-approves
    asset_b = _new_asset(client, admin, f"SoD Resched {uuid.uuid4().hex[:4]}")
    job_b = client.post("/api/jobs", headers=tech, json={"asset_id": asset_b["id"], "type": "repair", "title": "SoD Resched WO", "priority": "high"}).json()
    rs_res = client.put(
        f"/api/jobs/{job_b['id']}/reschedule",
        headers=plan_eng_hdr,
        json={"assigned_to": tech_id, "scheduled_start": "2027-01-10T08:00:00Z"},
    )
    assert rs_res.status_code == 200
    assert rs_res.json()["status"] == "created"
    assert rs_res.json()["assigned_by_id"] == pe_id
    client.post(f"/api/jobs/{job_b['id']}/action/send", headers=tech, json={})
    assert client.post(f"/api/jobs/{job_b['id']}/action/approve", headers=plan_eng_hdr, json={}).status_code == 403
    assert client.post(f"/api/jobs/{job_b['id']}/action/approve", headers=mgr, json={}).status_code == 200

    # D. Admin assigns through Plan / Reschedule -> Admin cannot approve (403, no exemption)
    asset_d = _new_asset(client, admin, f"SoD Admin {uuid.uuid4().hex[:4]}")
    job_d = client.post("/api/jobs", headers=tech, json={"asset_id": asset_d["id"], "type": "repair", "title": "SoD Admin WO", "priority": "high"}).json()
    assert client.post(f"/api/jobs/{job_d['id']}/action/plan", headers=admin, json={"assigned_to": tech_id}).status_code == 200
    assert client.get(f"/api/jobs/{job_d['id']}", headers=admin).json()["assigned_by_id"] == admin_id
    assert client.post(f"/api/jobs/{job_d['id']}/action/approve", headers=admin, json={}).status_code == 403

    # E. Super Admin assigns -> Super Admin cannot approve (403, no exemption)
    asset_e = _new_asset(client, admin, f"SoD Super {uuid.uuid4().hex[:4]}")
    job_e = client.post("/api/jobs", headers=tech, json={"asset_id": asset_e["id"], "type": "repair", "title": "SoD Super WO", "priority": "high"}).json()
    assert client.put(f"/api/jobs/{job_e['id']}/reschedule", headers=super_hdr, json={"assigned_to": tech_id}).status_code == 200
    assert client.get(f"/api/jobs/{job_e['id']}", headers=super_hdr).json()["assigned_by_id"] == sa_id
    assert client.post(f"/api/jobs/{job_e['id']}/action/approve", headers=super_hdr, json={}).status_code == 403

    # H. Invalid, inactive, and cross-organization assignments rejected
    with SessionLocal() as db:
        from app.security import hash_password
        org2 = db.scalar(select(m.Organization).where(m.Organization.code == "ORG-EXT-SOD"))
        if not org2:
            org2 = m.Organization(code="ORG-EXT-SOD", name="External SoD Org")
            db.add(org2)
            db.flush()
        cross_u = m.User(
            name="Cross Org Tech", email=f"cross_{uuid.uuid4().hex[:6]}@ext.test",
            password_hash=hash_password("Pass@12345"), role="technician", organization_id=org2.id, status="active",
        )
        inact_u = m.User(
            name="Inactive Tech", email=f"inact_{uuid.uuid4().hex[:6]}@cmms.test",
            password_hash=hash_password("Pass@12345"), role="technician", organization_id=1, status="inactive",
        )
        db.add_all([cross_u, inact_u])
        db.commit()
        cross_uid, inact_uid = cross_u.id, inact_u.id

    assert client.put(f"/api/jobs/{job_e['id']}/reschedule", headers=plan_mgr_hdr, json={"assigned_to": "not-an-id"}).status_code == 422
    assert client.put(f"/api/jobs/{job_e['id']}/reschedule", headers=plan_mgr_hdr, json={"assigned_to": inact_uid}).status_code == 400
    assert client.put(f"/api/jobs/{job_e['id']}/reschedule", headers=plan_mgr_hdr, json={"assigned_to": cross_uid}).status_code == 404
    assert client.post(f"/api/jobs/{job_e['id']}/action/plan", headers=plan_mgr_hdr, json={"assigned_to": inact_uid}).status_code == 400
    assert client.post(f"/api/jobs/{job_e['id']}/action/plan", headers=plan_mgr_hdr, json={"assigned_to": cross_uid}).status_code == 404

    # Concurrent assignment + approval by the SAME planner-approver never bypasses SoD
    from threading import Barrier
    from fastapi.testclient import TestClient

    saw_403 = False
    tc_a = TestClient(app)
    tc_b = TestClient(app)
    try:
        hdr_a = login(tc_a, pm_email, "PlanPass@123")
        hdr_b = login(tc_b, pm_email, "PlanPass@123")
        for attempt in range(4):
            asset_conc = _new_asset(client, admin, f"SoD Conc {attempt} {uuid.uuid4().hex[:4]}")
            job_conc = client.post("/api/jobs", headers=tech, json={"asset_id": asset_conc["id"], "type": "repair", "title": f"SoD Race {attempt}", "priority": "high"}).json()
            client.post(f"/api/jobs/{job_conc['id']}/action/send", headers=tech, json={})
            barrier = Barrier(2)

            def assign_as_planner(jid=job_conc["id"], b=barrier, stagger=attempt):
                b.wait(timeout=5)
                if stagger % 2 == 0:
                    import time
                    time.sleep(0.01)
                return tc_a.put(f"/api/jobs/{jid}/reschedule", headers=hdr_a, json={"assigned_to": tech_id}).status_code

            def approve_as_planner(jid=job_conc["id"], b=barrier, stagger=attempt):
                b.wait(timeout=5)
                if stagger % 2 == 1:
                    import time
                    time.sleep(0.01)
                return tc_b.post(f"/api/jobs/{jid}/action/approve", headers=hdr_b, json={}).status_code

            with ThreadPoolExecutor(max_workers=2) as pool:
                f_a = pool.submit(assign_as_planner)
                f_b = pool.submit(approve_as_planner)
                res_assign = f_a.result()
                res_approve = f_b.result()

            assert res_assign == 200
            if res_approve == 403:
                saw_403 = True
            else:
                assert res_approve == 200
                # Verify causality: approve committed BEFORE reschedule (never approve after assign!)
                with SessionLocal() as db:
                    logs = db.scalars(
                        select(m.AuditLog)
                        .where(m.AuditLog.entity == "job", m.AuditLog.entity_id == job_conc["id"])
                        .order_by(m.AuditLog.id.asc())
                    ).all()
                    actions_order = [l.action for l in logs]
                    assert "job_approve" in actions_order and "reschedule" in actions_order
                    assert actions_order.index("job_approve") < actions_order.index("reschedule")
    finally:
        tc_a.close()
        tc_b.close()
    assert saw_403, "Expected concurrent reschedule-then-approve race to return 403 for same assigner"
