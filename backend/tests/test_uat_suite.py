"""End-to-End User Acceptance Testing (UAT) Suite — Blueprint TC-001 through TC-014.

Verifies complete business workflows, cross-organization multi-tenant isolation
(TC-011), on-premise availability & PWA manifest (TC-012), offline sync queue
idempotency without duplication (TC-013), audit trail integrity (TC-014),
and executive UAT readiness (/api/uat/readiness).
"""
from datetime import date, timedelta
from pathlib import Path
from app.db import SessionLocal
from app import models as m


def _create_isolated_asset(client, headers, name: str, criticality: str = "B"):
    locs = client.get("/api/locations", headers=headers).json()
    location_id = next((l["id"] for l in locs if l["name"] == "Plant A"), locs[0]["id"])
    r = client.post(
        "/api/assets",
        headers=headers,
        json={"name": name, "location_id": location_id, "criticality": criticality},
    )
    assert r.status_code == 201, r.text
    return r.json()


def _advance_job_to_in_progress(client, worker_headers, manager_headers, job_dict: dict, worker_password: str = "Manager@123"):
    jid = job_dict["id"]
    assert client.post(f"/api/jobs/{jid}/action/send", headers=worker_headers, json={}).status_code == 200
    assert client.post(f"/api/jobs/{jid}/action/approve", headers=manager_headers, json={}).status_code == 200
    if job_dict.get("loto_required"):
        assert client.post(
            f"/api/jobs/{jid}/loto/sign",
            headers=worker_headers,
            json={"signature_password": worker_password, "signature_meaning": "LOTO Isolation Verified"},
        ).status_code == 200
    r_start = client.post(f"/api/jobs/{jid}/action/start", headers=worker_headers, json={})
    assert r_start.status_code == 200, r_start.text
    return r_start.json()


def test_tc_001_register_new_equipment_generates_unique_asset_id(client, admin):
    """TC-001: Register new equipment -> Unique asset ID (AST-XXXX) generated."""
    asset = _create_isolated_asset(client, admin, "UAT Rotary Chiller 200T", criticality="A")
    assert asset["id"] > 0
    assert asset["code"].startswith("AST-")
    fetched = client.get(f"/api/assets/{asset['id']}", headers=admin)
    assert fetched.status_code == 200
    assert fetched.json()["code"] == asset["code"]


def test_tc_002_create_pm_schedule_saved(client, admin, planner):
    """TC-002: Create PM schedule -> Schedule saved with frequency & checklist."""
    asset = _create_isolated_asset(client, admin, "UAT Packaging Conveyor")
    r = client.post(
        "/api/plans",
        headers=planner,
        json={
            "asset_id": asset["id"],
            "din_type": "inspection",
            "title": "UAT Monthly Belt & Drive Inspection",
            "trigger_type": "calendar",
            "frequency_preset": "monthly",
            "interval_days": 30,
            "next_due_date": (date.today() + timedelta(days=30)).isoformat(),
            "priority": "medium",
            "checklist_template": ["Check belt tension", "Inspect gearbox oil seal"],
        },
    )
    assert r.status_code == 201, r.text
    plan = r.json()
    assert plan["code"].startswith("PM-")
    assert plan["asset"]["id"] == asset["id"]


def test_tc_003_pm_due_date_reached_generates_work_order(client, admin, planner):
    """TC-003: PM due date reached -> Automated PM trigger generates Work Order."""
    asset = _create_isolated_asset(client, admin, "UAT Cooling Tower Fan")
    r_plan = client.post(
        "/api/plans",
        headers=planner,
        json={
            "asset_id": asset["id"],
            "din_type": "servicing",
            "title": "UAT Overdue Bearing Lubrication",
            "trigger_type": "calendar",
            "frequency_preset": "custom",
            "interval_days": 14,
            "next_due_date": date.today().isoformat(),
            "priority": "high",
            "checklist_template": ["Grease fan motor bearings"],
        },
    )
    assert r_plan.status_code == 201, r_plan.text
    plan_code = r_plan.json()["code"]

    r_eval = client.post(
        "/api/plans/evaluate-triggers",
        headers=planner,
        json={"asset_id": asset["id"], "include_escalation": False},
    )
    assert r_eval.status_code == 200, r_eval.text
    result = r_eval.json()
    assert len(result["generated_wos"]) >= 1
    assert any(g["plan_code"] == plan_code for g in result["generated_wos"])


def test_tc_004_report_breakdown_generates_notification(client, admin, production, manager):
    """TC-004: Report breakdown -> Request created and supervisor/manager notified."""
    asset = _create_isolated_asset(client, admin, "UAT Extruder Line #4")
    r_req = client.post(
        "/api/requests",
        headers=production,
        json={
            "asset_id": asset["id"],
            "title": "Main drive trip with overheating alarm",
            "description": "Stopped mid-batch due to motor overload.",
            "category": "electrical",
            "severity": "critical",
            "machine_stopped": True,
        },
    )
    assert r_req.status_code == 201, r_req.text
    req = r_req.json()
    assert req["req_number"].startswith("REQ-")

    notif_items = client.get("/api/notifications", headers=manager).json()["items"]
    assert any(req["req_number"] in n["message"] or asset["name"] in n["message"] for n in notif_items)


def test_tc_005_assign_technician_delivers_assignment_notification(client, admin, manager, tech):
    """TC-005: Assign technician -> Technician assigned to Work Order and notified."""
    asset = _create_isolated_asset(client, admin, "UAT Hydraulic Shear")
    r_job = client.post(
        "/api/jobs",
        headers=manager,
        json={"type": "repair", "asset_id": asset["id"], "title": "Check proportional valve", "priority": "high"},
    )
    assert r_job.status_code == 201, r_job.text
    job = r_job.json()

    tech_me = client.get("/api/me", headers=tech).json()
    r_assign = client.post(
        f"/api/jobs/{job['id']}/assignments",
        headers=manager,
        json={"user_id": tech_me["id"], "role_in_job": "lead", "notes": "UAT Shift A assignment"},
    )
    assert r_assign.status_code == 201, r_assign.text

    assigns = client.get(f"/api/jobs/{job['id']}/assignments", headers=tech).json()
    assert any(a["user_id"] == tech_me["id"] for a in assigns)
    notif_items = client.get("/api/notifications", headers=tech).json()["items"]
    assert any(job["wo_number"] in n["message"] or asset["name"] in n["message"] or f"#{job['id']}" in n["message"] for n in notif_items)


def test_tc_006_complete_maintenance_moves_to_verification(client, admin, manager, tech):
    """TC-006: Complete maintenance -> Work order moves to review/verification state."""
    tech_id = client.get("/api/me", headers=tech).json()["id"]
    asset = _create_isolated_asset(client, admin, "UAT Boiler Feed Pump")
    job = client.post(
        "/api/jobs",
        headers=tech,
        json={"type": "repair", "asset_id": asset["id"], "title": "Seal leak repair", "priority": "medium", "assigned_to": tech_id},
    ).json()
    jid = job["id"]

    _advance_job_to_in_progress(client, tech, manager, job, worker_password="Tech@123")
    for step in client.get(f"/api/jobs/{jid}", headers=tech).json()["checklists"]:
        if step["is_mandatory"] and not step["is_completed"]:
            assert client.post(f"/api/jobs/{jid}/checklists/{step['id']}/toggle", headers=tech, json={"completed": True}).status_code == 200
    client.put(
        f"/api/jobs/{jid}/work",
        headers=tech,
        json={"breakdown_reason": "Worn mechanical seal", "action_taken": "Installed new cartridge seal", "labour_hours": 1.5, "labour_rate": 100},
    )
    r_rev = client.post(f"/api/jobs/{jid}/action/review", headers=tech, json={})
    assert r_rev.status_code == 200, r_rev.text
    assert r_rev.json()["status"] == "review"


def test_tc_007_issue_spare_parts_updates_inventory_quantity(client, admin, manager, tech):
    """TC-007: Issue spare parts on Work Order -> Inventory quantity deducted on closure."""
    tech_id = client.get("/api/me", headers=tech).json()["id"]
    asset = _create_isolated_asset(client, admin, "UAT Air Blower #9")
    part = next(p for p in client.get("/api/parts", headers=tech).json() if p["sku"] == "BLT-B52")
    stock_before = part["stock"]

    job = client.post(
        "/api/jobs",
        headers=tech,
        json={"type": "repair", "asset_id": asset["id"], "title": "Replace drive belt", "priority": "medium", "assigned_to": tech_id},
    ).json()
    jid = job["id"]
    _advance_job_to_in_progress(client, tech, manager, job, worker_password="Tech@123")

    r_part = client.post(f"/api/jobs/{jid}/parts", headers=tech, json={"part_id": part["id"], "qty": 1})
    assert r_part.status_code == 201, r_part.text
    for step in client.get(f"/api/jobs/{jid}", headers=tech).json()["checklists"]:
        if step["is_mandatory"] and not step["is_completed"]:
            assert client.post(f"/api/jobs/{jid}/checklists/{step['id']}/toggle", headers=tech, json={"completed": True}).status_code == 200
    client.put(
        f"/api/jobs/{jid}/work",
        headers=tech,
        json={"breakdown_reason": "Frayed V-belt", "action_taken": "Replaced V-belt B-52", "labour_hours": 1, "labour_rate": 100},
    )
    r_close = client.post(
        f"/api/jobs/{jid}/action/close",
        headers=manager,
        json={"signature_password": "Manager@123", "signature_meaning": "UAT Parts Issue Verified & Closed"},
    )
    assert r_close.status_code == 200, r_close.text

    stock_after = next(p for p in client.get("/api/parts", headers=tech).json() if p["sku"] == "BLT-B52")["stock"]
    assert stock_after == stock_before - 1


def test_tc_008_stock_below_minimum_triggers_low_stock_alert(client, admin, store, manager):
    """TC-008: Stock below minimum -> Part flagged low=True and alert notification generated."""
    asset = _create_isolated_asset(client, admin, "UAT CNC Spindle #7")
    part_res = client.post(
        "/api/parts",
        headers=store,
        json={
            "sku": "UAT-BRG-008",
            "name": "UAT Precision Spindle Bearing",
            "category": "Bearings",
            "stock": 5,
            "min_level": 4,
            "max_level": 20,
            "unit_cost": 850,
            "unit": "pcs",
        },
    )
    assert part_res.status_code == 201, part_res.text
    part = part_res.json()

    job = client.post(
        "/api/jobs",
        headers=manager,
        json={"type": "repair", "asset_id": asset["id"], "title": "Spindle bearing swap", "priority": "high"},
    ).json()
    jid = job["id"]
    _advance_job_to_in_progress(client, manager, admin, job)
    for step in client.get(f"/api/jobs/{jid}", headers=manager).json()["checklists"]:
        if step["is_mandatory"] and not step["is_completed"]:
            assert client.post(f"/api/jobs/{jid}/checklists/{step['id']}/toggle", headers=manager, json={"completed": True}).status_code == 200
    assert client.post(f"/api/jobs/{jid}/parts", headers=manager, json={"part_id": part["id"], "qty": 3}).status_code == 201
    client.put(
        f"/api/jobs/{jid}/work",
        headers=manager,
        json={"breakdown_reason": "Bearing noise", "action_taken": "Replaced bearings", "labour_hours": 2, "labour_rate": 100},
    )
    r_close = client.post(
        f"/api/jobs/{jid}/action/close",
        headers=manager,
        json={"signature_password": "Manager@123", "signature_meaning": "UAT Bearing Swap Verified & Closed"},
    )
    assert r_close.status_code == 200, r_close.text

    updated_part = next(p for p in client.get("/api/parts", headers=store).json() if p["sku"] == "UAT-BRG-008")
    assert updated_part["stock"] == 2
    assert updated_part["low"] is True

    store_notifs = client.get("/api/notifications", headers=store).json()["items"]
    assert any("UAT-BRG-008" in n["message"] or "Low stock" in n["message"] or "UAT Precision Spindle Bearing" in n["message"] for n in store_notifs)


def test_tc_009_sensor_exceeds_limit_generates_iot_alert(client, engineer, tech):
    """TC-009: Sensor exceeds limit -> IoT critical threshold triggers sensor alert."""
    sensors = client.get("/api/iot/sensors", headers=engineer).json()
    assert len(sensors) >= 1
    sns = next((s for s in sensors if s["operator"] == ">=" and s["critical_threshold"] is not None), sensors[0])
    breach_val = float(sns["critical_threshold"]) + 15.0

    r_ingest = client.post(
        "/api/iot/ingest",
        headers=tech,
        json={"sensor_code": sns["sensor_code"], "value": breach_val, "notes": "UAT TC-009 threshold test"},
    )
    assert r_ingest.status_code == 201, r_ingest.text
    assert r_ingest.json()["status"] == "critical"

    alerts = client.get("/api/iot/alerts?severity=critical", headers=engineer).json()
    assert any(a["sensor_code"] == sns["sensor_code"] for a in alerts)


def test_tc_010_generate_equipment_report_displays_correct_history(client, admin, manager):
    """TC-010: Generate equipment report -> Asset profile, PM history, and KPI summary load accurately."""
    assets = client.get("/api/assets", headers=admin).json()
    target = assets[0]

    detail = client.get(f"/api/assets/{target['id']}", headers=admin)
    assert detail.status_code == 200
    assert detail.json()["code"] == target["code"]

    pm_hist = client.get(f"/api/assets/{target['id']}/pm-history", headers=admin)
    assert pm_hist.status_code == 200

    kpis = client.get("/api/reports/kpis", headers=manager)
    assert kpis.status_code == 200
    kpi_data = kpis.json()
    assert "mttr_hours" in kpi_data and "pm_compliance_pct" in kpi_data


def test_tc_011_unauthorized_cross_organization_access_denied(client, admin, manager):
    """TC-011: Unauthorized plant/organization access -> 404 Not Found (zero existence leak)."""
    org2_res = client.post(
        "/api/organizations",
        headers=admin,
        json={"code": "ORG-UAT-02", "name": "UAT External Plant Ltd", "domain": "uat-ext.local", "tax_id": "27UAT9999X1Z1"},
    )
    assert org2_res.status_code in (200, 201), org2_res.text
    org2_id = org2_res.json()["id"]

    db = SessionLocal()
    try:
        site2 = m.Site(organization_id=org2_id, code="SITE-UAT2", name="External Plant B", country="India", timezone="Asia/Kolkata")
        db.add(site2)
        db.flush()
        loc2 = m.Location(organization_id=org2_id, site_id=site2.id, name="External Bay 1")
        db.add(loc2)
        db.flush()
        asset2 = m.Asset(
            organization_id=org2_id,
            site_id=site2.id,
            code="AST-UAT99",
            name="Isolated External Turbine",
            location_id=loc2.id,
            criticality="A",
            status="operational",
        )
        db.add(asset2)
        db.flush()
        job2 = m.Job(
            organization_id=org2_id,
            site_id=site2.id,
            wo_number="WO-UAT-9999",
            title="Confidential Org-2 Repair",
            type="repair",
            asset_id=asset2.id,
            priority="high",
            status="created",
            created_by=1,
        )
        db.add(job2)
        db.commit()
        site2_id, asset2_id, job2_id = site2.id, asset2.id, job2.id
    finally:
        db.close()

    # Non-admin user in ORG-001 (Maintenance Manager) must get 404 (not leaking existence) on ORG-UAT-02 resources
    assert client.get(f"/api/sites/{site2_id}", headers=manager).status_code == 404
    assert client.get(f"/api/assets/{asset2_id}", headers=manager).status_code == 404
    assert client.get(f"/api/jobs/{job2_id}", headers=manager).status_code == 404

    # List endpoints filter out isolated organization records for ORG-001 manager
    visible_asset_ids = {a["id"] for a in client.get("/api/assets", headers=manager).json()}
    visible_job_ids = {j["id"] for j in client.get("/api/jobs", headers=manager).json()}
    assert asset2_id not in visible_asset_ids
    assert job2_id not in visible_job_ids

    # Superadmin / Admin retains cross-tenant enterprise visibility
    assert client.get(f"/api/assets/{asset2_id}", headers=admin).status_code == 200


def test_tc_012_local_on_premise_availability_and_pwa_manifest(client):
    """TC-012: Internet unavailable on-premise -> Local API health & PWA manifest accessible."""
    r1 = client.get("/health")
    r2 = client.get("/api/health")
    assert r1.status_code == 200 and r1.json()["status"] == "ok" and r1.json()["database"] == "connected"
    assert r2.status_code == 200 and r2.json()["status"] == "ok"

    manifest_path = Path(__file__).resolve().parents[2] / "frontend" / "public" / "manifest.webmanifest"
    assert manifest_path.exists(), f"Missing PWA manifest at {manifest_path}"


def test_tc_013_mobile_offline_work_synchronizes_without_duplication(client, admin, production):
    """TC-013: Mobile offline queue replay -> X-Idempotency-Key prevents duplicate record creation."""
    asset = _create_isolated_asset(client, admin, "UAT Offline Pump Station")
    idem_headers = {**production, "X-Idempotency-Key": "uat-offline-sync-key-013"}
    payload = {
        "asset_id": asset["id"],
        "title": "Offline queued vibration report",
        "description": "Captured while plant Wi-Fi was disconnected.",
        "category": "abnormal_noise",
        "severity": "medium",
        "machine_stopped": False,
    }

    first = client.post("/api/requests", headers=idem_headers, json=payload)
    second = client.post("/api/requests", headers=idem_headers, json=payload)

    assert first.status_code == 201, first.text
    assert second.status_code == 201, second.text
    assert second.json()["id"] == first.json()["id"]
    assert second.headers.get("X-Idempotent-Replay") == "true"

    all_reqs = [r for r in client.get("/api/requests", headers=production).json() if r["asset_id"] == asset["id"]]
    assert len(all_reqs) == 1


def test_tc_014_close_work_order_preserves_closure_and_audit_history(client, admin, manager):
    """TC-014: Close work order -> Status completed, end_time set, immutable audit log entry written."""
    asset = _create_isolated_asset(client, admin, "UAT Final Closure Lathe")
    job = client.post(
        "/api/jobs",
        headers=manager,
        json={"type": "repair", "asset_id": asset["id"], "title": "Replace coolant pump", "priority": "medium"},
    ).json()
    jid = job["id"]

    _advance_job_to_in_progress(client, manager, admin, job)
    for step in client.get(f"/api/jobs/{jid}", headers=manager).json()["checklists"]:
        if step["is_mandatory"] and not step["is_completed"]:
            assert client.post(f"/api/jobs/{jid}/checklists/{step['id']}/toggle", headers=manager, json={"completed": True}).status_code == 200
    client.put(
        f"/api/jobs/{jid}/work",
        headers=manager,
        json={"breakdown_reason": "Impeller jammed", "action_taken": "Replaced pump assembly", "labour_hours": 1.0, "labour_rate": 120},
    )
    closed = client.post(
        f"/api/jobs/{jid}/action/close",
        headers=manager,
        json={"signature_password": "Manager@123", "signature_meaning": "TC-014 Final Work Order Sign-Off"},
    )
    assert closed.status_code == 200, closed.text
    closed_data = closed.json()
    assert closed_data["status"] == "completed"
    assert closed_data["end_time"] is not None

    audit_entries = client.get("/api/audit", headers=admin).json()
    assert any(
        e["action"] == "job_close" and e["entity"] == "job" and e["entity_id"] == jid
        for e in audit_entries
    )


def test_uat_compliance_readiness_endpoint_and_rbac(client, admin, tech):
    """Verify Step 12 executive UAT & 21 CFR Part 11 / EU GMP compliance readiness endpoint."""
    assert client.get("/api/uat/readiness", headers=tech).status_code == 403
    r = client.get("/api/uat/readiness", headers=admin)
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["status"] == "ready"
    assert "21 CFR Part 11 / EU GMP" in data["standards"]
    assert data["controls"]["multi_tenant_isolation"] is True
    assert data["controls"]["offline_sync_idempotency"] is True
    assert data["controls"]["part11_electronic_signatures"] is True
    assert data["counts"]["organizations"] >= 1
    assert data["counts"]["sops_approved"] >= 1
