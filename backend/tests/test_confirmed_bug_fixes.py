"""Regression tests for confirmed bugs A-F and reproduced verify-first items."""
from datetime import date, timedelta
import uuid

from sqlalchemy import select

from conftest import login
from app import main as app_main, models as m
from app.db import SessionLocal


DEMO_ADMIN = ("superadmin@cmms.test", "SuperAdmin@123")
DEMO_MGR = ("manager@cmms.test", "Manager@123")
DEMO_ENG = ("engineer@cmms.test", "Engineer@123")
DEMO_TECH = ("tech@cmms.test", "Tech@123")
DEMO_PROD = ("production@cmms.test", "Prod@123")
DEMO_STORE = ("store@cmms.test", "Store@123")
DEMO_PURCH = ("purchase@cmms.test", "Purchase@123")
DEMO_QA = ("quality@cmms.test", "Quality@123")
DEMO_PH = ("planthead@cmms.test", "PlantHead@123")
DEMO_AUD = ("auditor@cmms.test", "Audit@123")


def _new_asset(client, admin_hdr, prefix: str, **extra):
    locs = client.get("/api/locations", headers=admin_hdr).json()
    existing_assets = client.get("/api/assets?limit=500", headers=admin_hdr).json()
    parent_sys = next((a["id"] for a in existing_assets if a.get("tier") == "system"), None)
    payload = {
        "name": f"{prefix} {uuid.uuid4().hex[:6]}",
        "category": "CNC",
        "location_id": locs[0]["id"],
        "criticality": "B",
        "requires_calibration": False,
        **({"parent_id": parent_sys} if parent_sys else {}),
        **extra,
    }
    res = client.post("/api/assets", headers=admin_hdr, json=payload)
    assert res.status_code == 201, res.text
    return res.json()


def test_bug_a_plan_action_permissions_and_created_only(client):
    admin = login(client, *DEMO_ADMIN)
    mgr = login(client, *DEMO_MGR)
    eng = login(client, *DEMO_ENG)
    tech = login(client, *DEMO_TECH)
    prod = login(client, *DEMO_PROD)
    ph = login(client, *DEMO_PH)
    aud = login(client, *DEMO_AUD)

    # 1. Manager & Engineer can plan in Created status
    a_mgr = _new_asset(client, admin, "PlanMgr")
    j_mgr = client.post("/api/jobs", headers=tech, json={"asset_id": a_mgr["id"], "type": "repair", "title": "Mgr Plan"}).json()
    assert "plan" in client.get(f"/api/jobs/{j_mgr['id']}", headers=mgr).json()["actions"]
    assert "plan" in client.get(f"/api/jobs/{j_mgr['id']}", headers=eng).json()["actions"]
    for hdr in (ph, prod, tech, aud):
        assert "plan" not in client.get(f"/api/jobs/{j_mgr['id']}", headers=hdr).json()["actions"]
        assert client.post(f"/api/jobs/{j_mgr['id']}/action/plan", headers=hdr, json={}).status_code == 403

    r_mgr_plan = client.post(f"/api/jobs/{j_mgr['id']}/action/plan", headers=mgr, json={})
    assert r_mgr_plan.status_code == 200
    assert r_mgr_plan.json()["status"] == "planned"
    # Planning is only available in Created status (409 from Planned for everyone including Admin)
    assert "plan" not in r_mgr_plan.json()["actions"]
    assert "plan" not in client.get(f"/api/jobs/{j_mgr['id']}", headers=eng).json()["actions"]
    assert client.post(f"/api/jobs/{j_mgr['id']}/action/plan", headers=mgr, json={}).status_code == 409
    assert client.post(f"/api/jobs/{j_mgr['id']}/action/plan", headers=admin, json={}).status_code == 409

    # 2. Engineer can also plan in Created status
    a_eng = _new_asset(client, admin, "PlanEng")
    j_eng = client.post("/api/jobs", headers=tech, json={"asset_id": a_eng["id"], "type": "repair", "title": "Eng Plan"}).json()
    r_eng_plan = client.post(f"/api/jobs/{j_eng['id']}/action/plan", headers=eng, json={})
    assert r_eng_plan.status_code == 200
    assert r_eng_plan.json()["status"] == "planned"
    assert client.post(f"/api/jobs/{j_eng['id']}/action/plan", headers=eng, json={}).status_code == 409


def test_bug_b_c_work_invoice_and_nonneg_guards(client):
    admin = login(client, *DEMO_ADMIN)
    mgr = login(client, *DEMO_MGR)
    tech = login(client, *DEMO_TECH)
    tech_id = client.get("/api/me", headers=tech).json()["id"]

    # POST /api/jobs & PATCH /api/jobs/{id} reject invalid/negative estimated amounts/hours
    a1 = _new_asset(client, admin, "NumGuard")
    for bad in (-1, -0.01, "nan", "inf", "-inf", True, "abc"):
        assert client.post(
            "/api/jobs",
            headers=tech,
            json={"asset_id": a1["id"], "type": "repair", "title": "Bad est cost", "estimated_cost": bad},
        ).status_code == 422
        assert client.post(
            "/api/jobs",
            headers=tech,
            json={"asset_id": a1["id"], "type": "repair", "title": "Bad est hrs", "estimated_hours": bad},
        ).status_code == 422

    j = client.post(
        "/api/jobs",
        headers=tech,
        json={"asset_id": a1["id"], "type": "repair", "title": "Valid work", "estimated_cost": 0, "estimated_hours": 2.5, "assigned_to": tech_id},
    ).json()
    jid = j["id"]

    assert client.patch(f"/api/jobs/{jid}", headers=tech, json={"estimated_cost": -5}).status_code == 422
    assert client.patch(f"/api/jobs/{jid}", headers=tech, json={"estimated_hours": -1}).status_code == 422
    assert client.patch(f"/api/jobs/{jid}", headers=tech, json={"estimated_cost": 100.5, "estimated_hours": 3}).status_code == 200

    assert client.post(f"/api/jobs/{jid}/action/send", headers=tech, json={}).status_code == 200
    assert client.post(f"/api/jobs/{jid}/action/approve", headers=mgr, json={}).status_code == 200
    for st in j["checklists"]:
        client.post(f"/api/jobs/{jid}/checklists/{st['id']}/toggle", headers=tech, json={"completed": True})
    assert client.post(f"/api/jobs/{jid}/action/start", headers=tech, json={}).status_code == 200

    # PUT /api/jobs/{id}/work rejects invalid/negative labour & invoice values
    for bad in (-1, -0.5, "abc", "", None, True, "nan", "inf"):
        assert client.put(f"/api/jobs/{jid}/work", headers=tech, json={"labour_hours": bad}).status_code == 422
        assert client.put(f"/api/jobs/{jid}/work", headers=tech, json={"labour_rate": bad}).status_code == 422
        assert client.put(f"/api/jobs/{jid}/work", headers=tech, json={"contractor_invoice_amount": bad}).status_code == 422
    assert client.put(f"/api/jobs/{jid}/work", headers=tech, json={"contractor_invoice_ref": 123}).status_code == 422

    # Valid save of contractor invoice + labour in_progress
    w_res = client.put(
        f"/api/jobs/{jid}/work",
        headers=tech,
        json={
            "breakdown_reason": "Bearing failure",
            "action_taken": "Replaced bearing",
            "labour_hours": "2.5",
            "labour_rate": 400,
            "contractor_invoice_amount": 1250.75,
            "contractor_invoice_ref": "  INV-WO-101  ",
        },
    )
    assert w_res.status_code == 200
    w_data = w_res.json()
    assert w_data["labour_hours"] == 2.5
    assert w_data["labour_rate"] == 400.0
    assert w_data["contractor_invoice_amount"] == 1250.75
    assert w_data["contractor_invoice_ref"] == "INV-WO-101"
    assert w_data["total_cost"] == 2250.75

    # Review action validates and also saves invoice fields; edit in review still saves
    assert client.post(f"/api/jobs/{jid}/action/review", headers=tech, json={"contractor_invoice_amount": -10}).status_code == 422
    r_rev = client.post(
        f"/api/jobs/{jid}/action/review",
        headers=tech,
        json={"contractor_invoice_amount": 1500, "contractor_invoice_ref": "INV-WO-102"},
    )
    assert r_rev.status_code == 200
    assert r_rev.json()["contractor_invoice_amount"] == 1500.0
    assert r_rev.json()["contractor_invoice_ref"] == "INV-WO-102"

    r_work_rev = client.put(
        f"/api/jobs/{jid}/work",
        headers=mgr,
        json={"contractor_invoice_amount": 0, "contractor_invoice_ref": "INV-ZERO"},
    )
    assert r_work_rev.status_code == 200
    assert r_work_rev.json()["contractor_invoice_amount"] == 0.0
    assert r_work_rev.json()["contractor_invoice_ref"] == "INV-ZERO"

    # Convert request rejects negative estimated_hours
    a2 = _new_asset(client, admin, "NumGuardConv")
    req = client.post("/api/requests", headers=tech, json={"asset_id": a2["id"], "title": "Conv guard"}).json()
    assert client.post(
        f"/api/requests/{req['id']}/convert",
        headers=mgr,
        json={"estimated_hours": -2},
    ).status_code == 422


def test_bug_d_rca_edit_permissions(client):
    admin = login(client, *DEMO_ADMIN)
    mgr = login(client, *DEMO_MGR)
    eng = login(client, *DEMO_ENG)
    tech = login(client, *DEMO_TECH)
    prod = login(client, *DEMO_PROD)
    ph = login(client, *DEMO_PH)
    qa = login(client, *DEMO_QA)
    aud = login(client, *DEMO_AUD)
    store = login(client, *DEMO_STORE)
    purch = login(client, *DEMO_PURCH)

    asset = _new_asset(client, admin, "RCAPerm")
    job = client.post("/api/jobs", headers=tech, json={"asset_id": asset["id"], "type": "repair", "title": "RCA Fault"}).json()
    jid = job["id"]

    # Plant Head, Quality Manager, Auditor, Store Manager, Purchase Manager must be 403
    for hdr in (ph, qa, aud, store, purch):
        r = client.put(f"/api/breakdowns/{jid}/rca", headers=hdr, json={"failure_cause": "Denied"})
        assert r.status_code == 403

    # Roles with job.work / job.create / job.decide(approve) + Admin succeed
    for idx, hdr in enumerate((tech, prod, eng, mgr, admin)):
        r = client.put(f"/api/breakdowns/{jid}/rca", headers=hdr, json={"failure_cause": f"Allowed-{idx}"})
        assert r.status_code == 200
        assert r.json()["failure_cause"] == f"Allowed-{idx}"


def test_bug_e_approval_escalation_uses_sent_for_approval_at(client):
    admin = login(client, *DEMO_ADMIN)
    tech = login(client, *DEMO_TECH)
    asset = _new_asset(client, admin, "EscSentAt")

    # 1. Job created 48h ago, sent just now -> NOT escalated
    j_recent = client.post("/api/jobs", headers=tech, json={"asset_id": asset["id"], "type": "repair", "title": "Old created recent send"}).json()
    with SessionLocal() as db:
        job_row = db.get(m.Job, j_recent["id"])
        job_row.created_at = app_main.utcnow() - timedelta(hours=48)
        db.commit()
    assert client.post(f"/api/jobs/{j_recent['id']}/action/send", headers=tech, json={}).status_code == 200
    with SessionLocal() as db:
        job_row = db.get(m.Job, j_recent["id"])
        assert job_row.sent_for_approval_at is not None
        assert app_main._run_approval_escalation_automation(db, 1, app_main.utcnow()) == 0
        db.commit()
        assert not db.scalar(
            select(m.AuditLog).where(m.AuditLog.action == "auto_approval_escalation", m.AuditLog.entity_id == j_recent["id"])
        )

    # 2. Push sent_for_approval_at > 24h -> escalated once, deduped on second run
    with SessionLocal() as db:
        job_row = db.get(m.Job, j_recent["id"])
        job_row.sent_for_approval_at = app_main.utcnow() - timedelta(hours=25)
        db.commit()
    with SessionLocal() as db:
        count1 = app_main._run_approval_escalation_automation(db, 1, app_main.utcnow())
        db.commit()
        assert count1 >= 1
        assert db.scalar(
            select(m.AuditLog).where(m.AuditLog.action == "auto_approval_escalation", m.AuditLog.entity_id == j_recent["id"])
        )
    with SessionLocal() as db:
        assert app_main._run_approval_escalation_automation(db, 1, app_main.utcnow()) == 0


def test_bug_f_sop_concurrent_edit_content_rev(client):
    eng = login(client, *DEMO_ENG)
    qa = login(client, *DEMO_QA)
    tag = uuid.uuid4().hex[:6].upper()

    sop = client.post(
        "/api/sops",
        headers=eng,
        json={"sop_code": f"SOP-CONC-{tag}", "title": "Draft v1", "version": "1.0", "procedure_steps": ["Step 1"]},
    ).json()
    assert sop["content_rev"] == 1

    # Invalid content_rev -> 422
    for bad in (0, -1, "1", True, 1.5):
        r_bad = client.put(f"/api/sops/{sop['id']}", headers=eng, json={"title": "Bad", "content_rev": bad})
        assert r_bad.status_code == 422

    # Matching content_rev -> 200 and increments content_rev
    r_ok = client.put(f"/api/sops/{sop['id']}", headers=eng, json={"title": "Draft v2", "content_rev": 1})
    assert r_ok.status_code == 200
    assert r_ok.json()["content_rev"] == 2

    # Stale content_rev -> 409
    r_stale = client.put(f"/api/sops/{sop['id']}", headers=qa, json={"title": "Stale Edit", "content_rev": 1})
    assert r_stale.status_code == 409
    assert r_stale.json()["detail"] == "This SOP was changed by someone else. Reload and try again."

    # Edit without content_rev continues working
    r_legacy = client.put(f"/api/sops/{sop['id']}", headers=eng, json={"title": "Draft v3"})
    assert r_legacy.status_code == 200
    assert r_legacy.json()["content_rev"] == 3

    # Approve -> New Rev -> verify same content_rev guard on SOPRevision
    assert client.post(
        f"/api/sops/{sop['id']}/action/approve",
        headers=qa,
        json={"signature_password": DEMO_QA[1], "signature_meaning": "Approve", "content_rev": 3},
    ).status_code == 200
    rev = client.post(f"/api/sops/{sop['id']}/action/revise", headers=eng, json={}).json()
    rev_id = rev["revision_id"]
    assert client.put(
        f"/api/sops/{sop['id']}/revisions/{rev_id}",
        headers=eng,
        json={"title": "Rev 1.1 edit", "content_rev": 1},
    ).status_code == 200
    r_rev_stale = client.put(
        f"/api/sops/{sop['id']}/revisions/{rev_id}",
        headers=qa,
        json={"title": "Rev 1.1 stale", "content_rev": 1},
    )
    assert r_rev_stale.status_code == 409
    assert r_rev_stale.json()["detail"] == "This SOP was changed by someone else. Reload and try again."


def test_vf1_purchase_request_create_audits_and_notifies(client):
    store = login(client, *DEMO_STORE)
    purch = login(client, *DEMO_PURCH)
    parts = client.get("/api/parts", headers=store).json()
    part_id = parts[0]["id"]

    pr = client.post("/api/procurement/requests", headers=store, json={"part_id": part_id, "qty": 3}).json()
    with SessionLocal() as db:
        aud = db.scalar(
            select(m.AuditLog).where(m.AuditLog.action == "create_pr", m.AuditLog.entity == "purchase_request", m.AuditLog.entity_id == pr["id"])
        )
        assert aud is not None
    notifs = client.get("/api/notifications", headers=purch).json()
    assert any(pr["pr_number"] in n["message"] for n in notifs.get("items", []))


def test_vf2_completed_rca_excluded_from_needs_rca(client):
    admin = login(client, *DEMO_ADMIN)
    tech = login(client, *DEMO_TECH)
    mgr = login(client, *DEMO_MGR)
    tech_id = client.get("/api/me", headers=tech).json()["id"]

    a_done = _new_asset(client, admin, "RCADone")
    j_done = client.post("/api/jobs", headers=tech, json={"asset_id": a_done["id"], "type": "repair", "title": "Reason Action Only", "assigned_to": tech_id}).json()
    assert client.post(f"/api/jobs/{j_done['id']}/action/send", headers=tech, json={}).status_code == 200
    assert client.post(f"/api/jobs/{j_done['id']}/action/approve", headers=mgr, json={}).status_code == 200
    assert client.post(f"/api/jobs/{j_done['id']}/action/start", headers=tech, json={}).status_code == 200
    assert client.put(
        f"/api/jobs/{j_done['id']}/work",
        headers=tech,
        json={"breakdown_reason": "Loose coupling", "action_taken": "Tightened coupling"},
    ).status_code == 200

    a_missing = _new_asset(client, admin, "RCAMissing")
    j_missing = client.post("/api/jobs", headers=tech, json={"asset_id": a_missing["id"], "type": "repair", "title": "Cause Only Missing Action"}).json()
    assert client.put(
        f"/api/breakdowns/{j_missing['id']}/rca",
        headers=tech,
        json={"root_cause_analysis": "Fatigue"},
    ).status_code == 200

    needs = client.get("/api/breakdowns?status=needs_rca", headers=mgr).json()["items"]
    need_ids = {x["id"] for x in needs}
    assert j_done["id"] not in need_ids
    assert j_missing["id"] in need_ids


def test_vf3_dashboard_mutually_exclusive_equipment_status(client):
    admin = login(client, *DEMO_ADMIN)
    tech = login(client, *DEMO_TECH)
    mgr = login(client, *DEMO_MGR)

    # Asset with status='degraded' AND an open PM job -> counted only once (under breakdown)
    a_deg = _new_asset(client, admin, "DashDegradedPM", status="degraded")
    client.post(
        "/api/jobs",
        headers=mgr,
        json={"asset_id": a_deg["id"], "type": "scheduled", "din_type": "servicing", "title": "PM on degraded", "due_date": date.today().isoformat()},
    )
    # Asset with status='in_maintenance' AND an open PM job -> counted only once (under in_pm)
    a_maint = _new_asset(client, admin, "DashMaintPM", status="in_maintenance")
    client.post(
        "/api/jobs",
        headers=mgr,
        json={"asset_id": a_maint["id"], "type": "scheduled", "din_type": "inspection", "title": "PM on maint", "due_date": date.today().isoformat()},
    )

    dash = client.get("/api/dashboard", headers=tech).json()
    eq = dash["equipment_status"]
    assert eq["active"] + eq["in_pm"] + eq["in_maintenance"] + eq["breakdown"] == eq["total"]


def test_vf5_kanban_returns_job_actions_matching_work_orders(client):
    admin = login(client, *DEMO_ADMIN)
    tech = login(client, *DEMO_TECH)
    aud = login(client, *DEMO_AUD)
    mgr = login(client, *DEMO_MGR)

    a = _new_asset(client, admin, "KanbanPerms")
    j = client.post("/api/jobs", headers=tech, json={"asset_id": a["id"], "type": "repair", "title": "Kanban Parity"}).json()

    for hdr in (tech, aud, mgr, admin):
        detail = client.get(f"/api/jobs/{j['id']}", headers=hdr).json()
        board = client.get("/api/jobs/kanban", headers=hdr).json()
        card = next(x for x in board["created"] if x["id"] == j["id"])
        assert card["actions"] == detail["actions"]


def test_vf6_operator_request_search_by_reporter_name(client):
    admin = login(client, *DEMO_ADMIN)
    prod = login(client, *DEMO_PROD)
    tech = login(client, *DEMO_TECH)

    a = _new_asset(client, admin, "ReqReporter")
    r_prod = client.post("/api/requests", headers=prod, json={"asset_id": a["id"], "title": f"ProdFault {uuid.uuid4().hex[:5]}"}).json()
    r_tech = client.post("/api/requests", headers=tech, json={"asset_id": a["id"], "title": f"TechFault {uuid.uuid4().hex[:5]}"}).json()

    found = client.get("/api/requests?q=Arjun", headers=admin).json()
    found_ids = {r["id"] for r in found}
    assert r_prod["id"] in found_ids
    assert r_tech["id"] not in found_ids


def test_vf7_plans_summary_counts_all_pages(client):
    admin = login(client, *DEMO_ADMIN)
    mgr = login(client, *DEMO_MGR)
    a1 = _new_asset(client, admin, "PlanSum1")
    a2 = _new_asset(client, admin, "PlanSum2")

    p1 = client.post(
        "/api/plans",
        headers=mgr,
        json={"asset_id": a1["id"], "title": "Cal Sum Plan", "trigger_type": "calendar", "next_due_date": (date.today() - timedelta(days=2)).isoformat()},
    ).json()
    client.post(
        "/api/plans",
        headers=mgr,
        json={"asset_id": a2["id"], "title": "RH Sum Plan", "trigger_type": "running_hours", "interval_hours": 250},
    )
    client.post(f"/api/plans/{p1['id']}/trigger", headers=mgr, json={})

    # Filtered single-item page vs full summary endpoint
    paged = client.get("/api/plans?trigger_type=calendar&limit=1&offset=0", headers=mgr).json()
    assert len(paged) == 1
    summary = client.get("/api/plans/summary", headers=mgr).json()
    assert summary["total"] >= 2
    assert summary["active"] >= 2
    assert summary["overdue"] >= 1
    assert summary["open_wos"] >= 1
    assert summary["trigger_counts"]["calendar"] >= 1
    assert summary["trigger_counts"]["running_hours"] >= 1


def test_unassigned_wo_creation_convert_and_start_permissions(client):
    admin = login(client, *DEMO_ADMIN)
    mgr = login(client, *DEMO_MGR)
    eng = login(client, *DEMO_ENG)
    tech = login(client, *DEMO_TECH)
    prod = login(client, *DEMO_PROD)
    ph = login(client, *DEMO_PH)
    aud = login(client, *DEMO_AUD)

    tech_id = client.get("/api/me", headers=tech).json()["id"]
    prod_id = client.get("/api/me", headers=prod).json()["id"]

    # 1. POST /api/jobs without assignee -> assigned_to and assigned_by_id stay NULL; created_by = creator
    a1 = _new_asset(client, admin, "UnassignedCreate")
    j1_res = client.post(
        "/api/jobs",
        headers=prod,
        json={"asset_id": a1["id"], "type": "repair", "title": "Unassigned Created WO", "priority": "high"},
    )
    assert j1_res.status_code == 201
    j1 = j1_res.json()
    assert j1["assigned_to"] is None
    assert j1["assigned_to_name"] == ""
    assert j1["assigned_by_id"] is None
    assert j1["created_by_id"] == prod_id

    # Appears safely across /api/jobs, Kanban, Assigned-to-me (excluded), and dispatch lists without "None"
    jobs_list = client.get("/api/jobs?status=open", headers=mgr).json()
    j1_list_row = next(x for x in jobs_list if x["id"] == j1["id"])
    assert j1_list_row["assigned_to"] is None
    assert j1_list_row["assigned_to_name"] == ""
    assert "None" not in str(j1_list_row["assigned_to_name"])

    mine_tech = client.get(f"/api/jobs?status=open&assigned_to={tech_id}", headers=tech).json()
    assert all(x["id"] != j1["id"] for x in mine_tech)
    kanban = client.get("/api/jobs/kanban", headers=mgr).json()
    k_card = next(x for x in kanban["created"] if x["id"] == j1["id"])
    assert k_card["assigned_to"] is None and k_card["assigned_to_name"] == ""

    # Approve by manager -> still unassigned; arbitrary Technician CANNOT start (403);
    # roles without start permission (Plant Head, Production, Auditor) still get 403
    assert client.post(f"/api/jobs/{j1['id']}/action/send", headers=prod, json={}).status_code == 200
    assert client.post(f"/api/jobs/{j1['id']}/action/approve", headers=mgr, json={}).status_code == 200

    assert "start" not in client.get(f"/api/jobs/{j1['id']}", headers=tech).json()["actions"]
    assert client.post(f"/api/jobs/{j1['id']}/action/start", headers=tech, json={}).status_code == 403
    for hdr in (ph, prod, aud):
        assert "start" not in client.get(f"/api/jobs/{j1['id']}", headers=hdr).json()["actions"]
        assert client.post(f"/api/jobs/{j1['id']}/action/start", headers=hdr, json={}).status_code == 403

    # Assigning tech via Manager enables start for that Technician cleanly
    assert client.put(f"/api/jobs/{j1['id']}/assign", headers=mgr, json={"assigned_to": tech_id}).status_code == 200
    assert "start" in client.get(f"/api/jobs/{j1['id']}", headers=tech).json()["actions"]
    assert client.post(f"/api/jobs/{j1['id']}/action/start", headers=tech, json={}).status_code == 200

    # 2. Convert operator request without assignee -> assigned_to and assigned_by_id stay NULL; created_by = requester
    a2 = _new_asset(client, admin, "UnassignedConvert")
    op_req = client.post(
        "/api/requests",
        headers=prod,
        json={"asset_id": a2["id"], "title": "Unassigned Convert Fault", "severity": "medium"},
    ).json()
    conv = client.post(
        f"/api/requests/{op_req['id']}/convert",
        headers=mgr,
        json={"priority": "medium", "loto_required": False},
    )
    assert conv.status_code == 200, conv.text
    cj = conv.json()["job"]
    assert cj["status"] == "created"
    assert cj["assigned_to"] is None
    assert cj["assigned_to_name"] == ""
    assert cj["assigned_by_id"] is None
    assert cj["created_by_id"] == prod_id

    # Manager cannot self-approve after assigning? Wait: send and approve by Engineer works;
    # arbitrary tech still cannot start unassigned converted job, while Manager/Engineer (supervisors) can
    assert client.post(f"/api/jobs/{cj['id']}/action/send", headers=mgr, json={}).status_code == 200
    assert client.post(f"/api/jobs/{cj['id']}/action/approve", headers=eng, json={}).status_code == 200
    assert client.post(f"/api/jobs/{cj['id']}/action/start", headers=tech, json={}).status_code == 403
    assert client.post(f"/api/jobs/{cj['id']}/action/start", headers=eng, json={}).status_code == 200
