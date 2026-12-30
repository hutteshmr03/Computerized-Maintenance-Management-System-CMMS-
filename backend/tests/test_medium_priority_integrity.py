"""Dedicated regression tests for the seven medium-priority integrity fixes (Issues 7-13)."""
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
import os
import tempfile
import uuid

from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
import pytest
from sqlalchemy import create_engine, inspect as sa_inspect, select, text

from conftest import login
from app import main as app_main
from app import models as m
from app.db import SessionLocal, normalize_database_url, utcnow


DEMO_ADMIN = ("superadmin@cmms.test", "SuperAdmin@123")
_CREATED_ORG_IDS: list[int] = []


@pytest.fixture(autouse=True)
def _cleanup_created_orgs():
    _CREATED_ORG_IDS.clear()
    yield
    if _CREATED_ORG_IDS:
        with SessionLocal() as db:
            oid_set = list(_CREATED_ORG_IDS)
            uids = [u_id for (u_id,) in db.execute(select(m.User.id).where(m.User.organization_id.in_(oid_set))).all()]
            if uids:
                for tbl in reversed(m.Base.metadata.sorted_tables):
                    if "user_id" in tbl.c and tbl.name not in ("users",):
                        db.execute(tbl.delete().where(tbl.c.user_id.in_(uids)))
            for tbl in reversed(m.Base.metadata.sorted_tables):
                if "organization_id" in tbl.c:
                    db.execute(tbl.delete().where(tbl.c.organization_id.in_(oid_set)))
                elif tbl.name == "organizations":
                    db.execute(tbl.delete().where(tbl.c.id.in_(oid_set)))
            db.commit()
        _CREATED_ORG_IDS.clear()


def _new_org_env(client):
    """Create an isolated organization with users across roles, locations, warehouse, and spares."""
    sa = login(client, *DEMO_ADMIN)
    tag = uuid.uuid4().hex[:6].upper()
    org = client.post(
        "/api/organizations",
        headers=sa,
        json={"code": f"ZMP{tag}", "name": f"Z_MP Integrity Org {tag}"},
    ).json()
    org_id = org["id"]
    _CREATED_ORG_IDS.append(org_id)
    site = client.post(
        "/api/sites",
        headers=sa,
        json={"organization_id": org_id, "code": f"ZMS{tag}", "name": f"Z_MP Site {tag}"},
    ).json()
    site_id = site["id"]

    with SessionLocal() as db:
        from app.security import hash_password

        pw = hash_password("Pass@12345")
        loc_a = db.scalar(select(m.Location).where(m.Location.organization_id == org_id, m.Location.site_id == site_id))
        if not loc_a:
            loc_a = m.Location(organization_id=org_id, site_id=site_id, name=f"Z_MP Loc A {tag}")
            db.add(loc_a)
            db.flush()
        loc_b = m.Location(organization_id=org_id, site_id=site_id, name=f"Z_MP Loc B {tag}")
        loc_c = m.Location(organization_id=org_id, site_id=site_id, name=f"Z_MP Loc C {tag}")
        loc_d = m.Location(organization_id=org_id, site_id=site_id, name=f"Z_MP Loc D {tag}")
        db.add_all([loc_b, loc_c, loc_d])
        db.flush()

        wh = m.Warehouse(organization_id=org_id, site_id=site_id, code=f"ZWH-{tag}", name=f"Z_MP WH {tag}")
        db.add(wh)

        role_users = {}
        for key, role in (
            ("adm", "admin"),
            ("mgr", "maintenance_manager"),
            ("eng", "maintenance_engineer"),
            ("tech", "technician"),
            ("tech2", "technician"),
            ("store", "store_manager"),
            ("purch", "purchase_manager"),
        ):
            u = m.User(
                organization_id=org_id,
                site_id=site_id,
                name=f"Z_{key.upper()} {tag}",
                email=f"zmp_{key}_{tag.lower()}@cmms.test",
                password_hash=pw,
                role=role,
                status="active",
            )
            db.add(u)
            db.flush()
            role_users[key] = (u.id, u.email)
        db.commit()
        ids = {
            "org_id": org_id,
            "site_id": site_id,
            "loc_a": loc_a.id,
            "loc_b": loc_b.id,
            "loc_c": loc_c.id,
            "loc_d": loc_d.id,
            "loc_a_name": loc_a.name,
            "loc_b_name": loc_b.name,
            "loc_c_name": loc_c.name,
            "loc_d_name": loc_d.name,
            "wh_id": wh.id,
        }
        for k, (uid, email) in role_users.items():
            ids[f"{k}_id"] = uid
            ids[f"{k}_email"] = email

    out = {**ids, "sa": sa}
    for k in ("adm", "mgr", "eng", "tech", "tech2", "store", "purch"):
        out[k] = login(client, ids[f"{k}_email"], "Pass@12345")
    return out


# =====================================================================
# ISSUE 7 — INVALID WORK ORDER RESCHEDULING
# =====================================================================
def test_issue7_reschedule_terminal_validation_and_concurrency(client):
    env = _new_org_env(client)
    asset = client.post(
        "/api/assets",
        headers=env["sa"],
        json={"name": "Resched Mill", "location_id": env["loc_a"], "requires_calibration": False},
    ).json()
    wo = client.post(
        "/api/jobs",
        headers=env["tech"],
        json={"asset_id": asset["id"], "type": "repair", "title": "Spindle alignment", "priority": "high"},
    ).json()
    jid = wo["id"]

    # Valid reschedule with fractional hours on active WO -> 200 & recalculates scheduled_end
    # Also verify user without job.plan (e.g. tech) receives 403
    assert client.put(f"/api/jobs/{jid}/reschedule", headers=env["tech"], json={"estimated_hours": 2}).status_code == 403
    r_ok = client.put(
        f"/api/jobs/{jid}/reschedule",
        headers=env["adm"],
        json={"scheduled_start": "2027-02-01T10:00:00Z", "estimated_hours": 1.5, "due_date": "2027-02-02"},
    )
    assert r_ok.status_code == 200, r_ok.text
    assert r_ok.json()["scheduled_start"] == "2027-02-01T10:00:00Z"
    assert r_ok.json()["scheduled_end"] == "2027-02-01T11:30:00Z"
    assert r_ok.json()["estimated_hours"] == 1.5
    assert r_ok.json()["due_date"] == "2027-02-02"

    # Invalid inputs -> 422, original schedule untouched
    bad_payloads = [
        {"estimated_hours": -2},
        {"estimated_hours": 0},
        {"estimated_hours": True},
        {"estimated_hours": "bad"},
        {"estimated_hours": "NaN"},
        {"estimated_hours": "Infinity"},
        {"scheduled_start": "2027-02-01T10:00:00Z", "scheduled_end": "2027-02-01T08:00:00Z"},
        {"scheduled_start": "2027-02-01T10:00:00Z", "end": "2027-02-01T10:00:00Z"},
        {"scheduled_start": "not-a-date"},
        {"scheduled_start": None},
        {"due_date": "2027-99-99"},
    ]
    for bad in bad_payloads:
        res = client.put(f"/api/jobs/{jid}/reschedule", headers=env["adm"], json=bad)
        assert res.status_code == 422, f"Expected 422 for {bad}, got {res.status_code}: {res.text}"

    check = client.get(f"/api/jobs/{jid}", headers=env["adm"]).json()
    assert check["scheduled_start"] == "2027-02-01T10:00:00Z"
    assert check["scheduled_end"] == "2027-02-01T11:30:00Z"
    assert check["estimated_hours"] == 1.5
    assert check["due_date"] == "2027-02-02"

    # Assigner SoD still applies when assigning via reschedule (even Admin cannot self-approve)
    r_assign = client.put(
        f"/api/jobs/{jid}/reschedule",
        headers=env["adm"],
        json={"assigned_to": env["tech_id"]},
    )
    assert r_assign.status_code == 200
    assert r_assign.json()["assigned_by_id"] == env["adm_id"]
    client.post(f"/api/jobs/{jid}/action/send", headers=env["tech"], json={})
    assert client.post(f"/api/jobs/{jid}/action/approve", headers=env["adm"], json={}).status_code == 403

    # Approve by another authorized approver (mgr), start, complete checklist/work, close -> completed WO cannot be rescheduled (409)
    assert client.post(f"/api/jobs/{jid}/action/approve", headers=env["mgr"], json={}).status_code == 200
    assert client.post(f"/api/jobs/{jid}/action/start", headers=env["tech"], json={}).status_code == 200
    for step in client.get(f"/api/jobs/{jid}", headers=env["tech"]).json()["checklists"]:
        if step["is_mandatory"] and not step["is_completed"]:
            client.post(f"/api/jobs/{jid}/checklists/{step['id']}/toggle", headers=env["tech"], json={"completed": True})
    client.put(
        f"/api/jobs/{jid}/work",
        headers=env["tech"],
        json={"breakdown_reason": "Wear", "action_taken": "Aligned", "labour_hours": 1.0, "labour_rate": 100.0},
    )
    assert client.post(
        f"/api/jobs/{jid}/action/close",
        headers=env["mgr"],
        json={"signature_password": "Pass@12345", "signature_meaning": "Close"},
    ).status_code == 200

    assert client.put(
        f"/api/jobs/{jid}/reschedule",
        headers=env["adm"],
        json={"scheduled_start": "2027-03-01T10:00:00Z", "estimated_hours": 2},
    ).status_code == 409

    # Closed / cancelled / rejected WOs also return 409
    with SessionLocal() as db:
        jb = db.get(m.Job, jid)
        jb.status = "closed"
        db.commit()
    assert client.put(f"/api/jobs/{jid}/reschedule", headers=env["adm"], json={"estimated_hours": 2}).status_code == 409

    a2 = client.post("/api/assets", headers=env["sa"], json={"name": "Cancel Resched", "location_id": env["loc_a"], "requires_calibration": False}).json()
    j_cancel = client.post("/api/jobs", headers=env["tech"], json={"asset_id": a2["id"], "type": "repair", "title": "Cancel WO"}).json()
    assert client.post(f"/api/jobs/{j_cancel['id']}/action/cancel", headers=env["mgr"], json={"reason": "Not needed"}).status_code == 200
    assert client.put(f"/api/jobs/{j_cancel['id']}/reschedule", headers=env["adm"], json={"estimated_hours": 2}).status_code == 409

    j_rej = client.post("/api/jobs", headers=env["tech"], json={"asset_id": a2["id"], "type": "repair", "title": "Reject WO"}).json()
    client.post(f"/api/jobs/{j_rej['id']}/action/send", headers=env["tech"], json={})
    assert client.post(f"/api/jobs/{j_rej['id']}/action/reject", headers=env["mgr"], json={"reason": "Dup"}).status_code == 200
    assert client.put(f"/api/jobs/{j_rej['id']}/reschedule", headers=env["adm"], json={"estimated_hours": 2}).status_code == 409

    # Concurrency test: close vs reschedule on active job
    j_conc = client.post("/api/jobs", headers=env["tech"], json={"asset_id": a2["id"], "type": "repair", "title": "Conc Resched", "assigned_to": env["tech_id"]}).json()
    jcid = j_conc["id"]
    client.post(f"/api/jobs/{jcid}/action/send", headers=env["tech"], json={})
    client.post(f"/api/jobs/{jcid}/action/approve", headers=env["mgr"], json={})
    client.post(f"/api/jobs/{jcid}/action/start", headers=env["tech"], json={})
    for step in client.get(f"/api/jobs/{jcid}", headers=env["tech"]).json()["checklists"]:
        if step["is_mandatory"] and not step["is_completed"]:
            client.post(f"/api/jobs/{jcid}/checklists/{step['id']}/toggle", headers=env["tech"], json={"completed": True})
    client.put(f"/api/jobs/{jcid}/work", headers=env["tech"], json={"breakdown_reason": "Loose", "action_taken": "Fixed", "labour_hours": 1.0, "labour_rate": 50.0})

    with ThreadPoolExecutor(max_workers=2) as pool:
        f_cls = pool.submit(client.post, f"/api/jobs/{jcid}/action/close", headers=env["mgr"], json={"signature_password": "Pass@12345", "signature_meaning": "Close"})
        f_res = pool.submit(client.put, f"/api/jobs/{jcid}/reschedule", headers=env["adm"], json={"scheduled_start": "2027-04-01T08:00:00Z", "estimated_hours": 3.0})
        r_cls = f_cls.result()
        r_res = f_res.result()
    assert r_cls.status_code == 200
    assert r_res.status_code in (200, 409)


# =====================================================================
# ISSUE 8 — TECHNICIAN REMOVAL & WORKORDERASSIGNMENT CONSISTENCY
# =====================================================================
def test_issue8_assignment_removal_sync_lead_conflict_rbac_and_audit(client):
    env = _new_org_env(client)
    env_other = _new_org_env(client)
    asset = client.post("/api/assets", headers=env["sa"], json={"name": "Assign Lathe 1", "location_id": env["loc_a"], "requires_calibration": False}).json()
    wo = client.post("/api/jobs", headers=env["tech"], json={"asset_id": asset["id"], "type": "repair", "title": "Crew Assignment WO"}).json()
    jid = wo["id"]

    # 1. Assign lead technician -> Job.assigned_to == tech_id; assigned_by_id == eng_id
    r1 = client.post(f"/api/jobs/{jid}/assignments", headers=env["eng"], json={"user_id": env["tech_id"], "role_in_job": "lead"})
    assert r1.status_code == 201 and r1.json()["assigned_to"] == env["tech_id"]
    a1_id = next(a["id"] for a in client.get(f"/api/jobs/{jid}/assignments", headers=env["mgr"]).json() if a["user_id"] == env["tech_id"])

    # Assign helper -> lead remains unchanged; removing helper keeps lead intact
    r2 = client.post(f"/api/jobs/{jid}/assignments", headers=env["eng"], json={"user_id": env["tech2_id"], "role_in_job": "helper"})
    assert r2.status_code == 201 and r2.json()["assigned_to"] == env["tech_id"]
    a2_id = next(a["id"] for a in client.get(f"/api/jobs/{jid}/assignments", headers=env["mgr"]).json() if a["user_id"] == env["tech2_id"])

    # Unauthorized removal by technician -> 403; cross-org removal -> 404; mismatched job_id -> 404
    assert client.delete(f"/api/jobs/{jid}/assignments/{a2_id}", headers=env["tech"]).status_code == 403
    assert client.delete(f"/api/jobs/{jid}/assignments/{a2_id}", headers=env_other["mgr"]).status_code == 404

    asset2 = client.post("/api/assets", headers=env["sa"], json={"name": "Other WO Asset", "location_id": env["loc_a"], "requires_calibration": False}).json()
    wo2 = client.post("/api/jobs", headers=env["tech"], json={"asset_id": asset2["id"], "type": "repair", "title": "WO2"}).json()
    assert client.delete(f"/api/jobs/{wo2['id']}/assignments/{a2_id}", headers=env["mgr"]).status_code == 404

    # Remove helper -> Job.assigned_to stays tech_id
    del_helper = client.delete(f"/api/jobs/{jid}/assignments/{a2_id}", headers=env["mgr"])
    assert del_helper.status_code == 200
    assert client.get(f"/api/jobs/{jid}", headers=env["mgr"]).json()["assigned_to"] == env["tech_id"]

    # Re-add tech2 as helper, then remove ONLY lead tech -> helper is NOT promoted, Job.assigned_to becomes None, assigned_by_id stays eng_id!
    client.post(f"/api/jobs/{jid}/assignments", headers=env["eng"], json={"user_id": env["tech2_id"], "role_in_job": "helper"})
    del_lead = client.delete(f"/api/jobs/{jid}/assignments/{a1_id}", headers=env["mgr"])
    assert del_lead.status_code == 200
    j_after = client.get(f"/api/jobs/{jid}", headers=env["mgr"]).json()
    assert j_after["assigned_to"] is None
    assert j_after["assigned_by_id"] == env["eng_id"]  # SoD accountability preserved!

    # Removed tech no longer sees job as assigned_to == tech_id in /api/jobs; eng still blocked from self-approving!
    jobs_list = client.get("/api/jobs", headers=env["tech"]).json()
    assert next(j for j in jobs_list if j["id"] == jid)["assigned_to"] is None
    client.post(f"/api/jobs/{jid}/action/send", headers=env["tech"], json={})
    assert client.post(f"/api/jobs/{jid}/action/approve", headers=env["eng"], json={}).status_code == 403

    # Audit log recorded assignment removal cleanly
    with SessionLocal() as db:
        rem_logs = db.scalars(
            select(m.AuditLog).where(
                m.AuditLog.organization_id == env["org_id"],
                m.AuditLog.entity == "job",
                m.AuditLog.entity_id == jid,
                m.AuditLog.action == "remove_assignment",
            )
        ).all()
        assert len(rem_logs) == 2

    # Replace lead technician: assigning new lead demotes any existing lead so at most 1 lead exists
    assert client.post(f"/api/jobs/{jid}/assignments", headers=env["mgr"], json={"user_id": env["tech_id"], "role_in_job": "lead"}).status_code == 201
    assert client.post(f"/api/jobs/{jid}/assignments", headers=env["mgr"], json={"user_id": env["tech2_id"], "role_in_job": "lead"}).status_code == 201
    assigns_now = client.get(f"/api/jobs/{jid}/assignments", headers=env["mgr"]).json()
    leads_now = [a for a in assigns_now if a["role_in_job"] == "lead"]
    assert len(leads_now) == 1 and leads_now[0]["user_id"] == env["tech2_id"]
    assert client.get(f"/api/jobs/{jid}", headers=env["mgr"]).json()["assigned_to"] == env["tech2_id"]
    lead_assign_id = leads_now[0]["id"]

    # Approve, start, close -> assignment removal & addition blocked on closed WO (409)
    assert client.post(f"/api/jobs/{jid}/action/approve", headers=env["eng"], json={}).status_code == 200
    assert client.post(f"/api/jobs/{jid}/action/start", headers=env["tech"], json={}).status_code == 200
    for step in client.get(f"/api/jobs/{jid}", headers=env["tech"]).json()["checklists"]:
        if step["is_mandatory"] and not step["is_completed"]:
            client.post(f"/api/jobs/{jid}/checklists/{step['id']}/toggle", headers=env["tech"], json={"completed": True})
    client.put(f"/api/jobs/{jid}/work", headers=env["tech"], json={"breakdown_reason": "Loose", "action_taken": "Tightened", "labour_hours": 1.0, "labour_rate": 50.0})
    assert client.post(f"/api/jobs/{jid}/action/close", headers=env["mgr"], json={"signature_password": "Pass@12345", "signature_meaning": "Done"}).status_code == 200
    assert client.delete(f"/api/jobs/{jid}/assignments/{lead_assign_id}", headers=env["mgr"]).status_code == 409
    assert len(client.get(f"/api/jobs/{jid}/assignments", headers=env["mgr"]).json()) == 2


# =====================================================================
# ISSUE 9 — INVALID CALIBRATION RECORDS
# =====================================================================
def test_issue9_calibration_dates_assets_results_and_partial_updates(client):
    env = _new_org_env(client)
    cal_asset = client.post("/api/assets", headers=env["sa"], json={"name": "Micrometer 1", "location_id": env["loc_a"], "requires_calibration": True}).json()
    no_cal_asset = client.post("/api/assets", headers=env["sa"], json={"name": "Shelf 1", "location_id": env["loc_a"], "requires_calibration": False}).json()

    base = {
        "asset_id": cal_asset["id"],
        "last_calibrated_date": "2026-06-01",
        "next_due_date": "2027-06-01",
        "calibrated_by": "MetroLab",
        "certificate_number": "CAL-001",
        "result": "pass",
    }
    # Invalid creations -> 422
    for overrides in (
        {"next_due_date": "2026-05-01"},  # earlier than last_calibrated_date
        {"next_due_date": "2026-06-01"},  # equal dates
        {"asset_id": no_cal_asset["id"]},  # requires_calibration=False
        {"result": "invalid_val"},
        {"certificate_number": "   "},
        {"calibrated_by": "  "},
    ):
        payload = {**base, **overrides}
        r_bad = client.post("/api/calibrations", headers=env["sa"], json=payload)
        assert r_bad.status_code == 422, f"Expected 422 for {overrides}, got {r_bad.status_code}: {r_bad.text}"

    # Valid creation -> 201
    created = client.post("/api/calibrations", headers=env["sa"], json=base)
    assert created.status_code == 201, created.text
    cid = created.json()["id"]

    # Invalid partial updates -> 422, original record untouched
    for upd_bad in (
        {"next_due_date": "2026-05-15"},
        {"last_calibrated_date": "2027-06-01"},
        {"asset_id": no_cal_asset["id"]},
        {"result": "unknown"},
        {"certificate_number": ""},
        {"calibrated_by": "   "},
    ):
        r_ub = client.put(f"/api/calibrations/{cid}", headers=env["sa"], json=upd_bad)
        assert r_ub.status_code == 422, f"Expected 422 for {upd_bad}, got {r_ub.status_code}: {r_ub.text}"

    saved = client.get(f"/api/calibrations/{cid}", headers=env["sa"]).json()
    assert saved["asset_id"] == cal_asset["id"]
    assert saved["next_due_date"] == "2027-06-01"
    assert saved["result"] == "pass"

    # Valid partial update + supported results -> 200 & audit persisted
    assert client.put(f"/api/calibrations/{cid}", headers=env["sa"], json={"result": "conditional", "next_due_date": "2027-12-01"}).status_code == 200
    # Preserves historical record if asset later marked requires_calibration=False
    assert client.put(f"/api/assets/{cal_asset['id']}", headers=env["sa"], json={"requires_calibration": False}).status_code == 200
    assert client.get(f"/api/calibrations/{cid}", headers=env["sa"]).status_code == 200

    with SessionLocal() as db:
        cal_logs = db.scalars(
            select(m.AuditLog).where(
                m.AuditLog.organization_id == env["org_id"],
                m.AuditLog.entity == "calibration",
                m.AuditLog.entity_id == cid,
            )
        ).all()
        assert {l.action for l in cal_logs} == {"create", "update"}


# =====================================================================
# ISSUE 10 — INCORRECT ASSET TRANSFER HISTORY & MIGRATION 0031
# =====================================================================
def test_issue10_immutable_transfer_history_stale_rejection_and_migration(client):
    env = _new_org_env(client)
    ast = client.post(
        "/api/assets",
        headers=env["sa"],
        json={"name": "Forklift Seq", "is_movable": True, "location_id": env["loc_a"], "requires_calibration": False},
    ).json()

    # Sequential transfers: A -> B, B -> C, C -> D
    t1 = client.post(f"/api/assets/{ast['id']}/transfer", headers=env["eng"], json={"to_location_id": env["loc_b"], "reason": "Move 1"}).json()
    # Pending displays A -> B
    row1 = next(x for x in client.get("/api/transfers", headers=env["mgr"]).json() if x["id"] == t1["id"])
    assert row1["asset"]["from"] == env["loc_a_name"] and row1["to"] == env["loc_b_name"]

    assert client.post(f"/api/transfers/{t1['id']}/approve", headers=env["mgr"], json={}).status_code == 200
    # Approved still displays A -> B
    row1_app = next(x for x in client.get("/api/transfers", headers=env["mgr"]).json() if x["id"] == t1["id"])
    assert row1_app["asset"]["from"] == env["loc_a_name"] and row1_app["to"] == env["loc_b_name"]

    t2 = client.post(f"/api/assets/{ast['id']}/transfer", headers=env["eng"], json={"to_location_id": env["loc_c"], "reason": "Move 2"}).json()
    assert client.post(f"/api/transfers/{t2['id']}/approve", headers=env["mgr"], json={}).status_code == 200

    t3 = client.post(f"/api/assets/{ast['id']}/transfer", headers=env["eng"], json={"to_location_id": env["loc_d"], "reason": "Move 3"}).json()
    assert client.post(f"/api/transfers/{t3['id']}/approve", headers=env["mgr"], json={}).status_code == 200

    all_trs = {x["id"]: x for x in client.get("/api/transfers", headers=env["mgr"]).json()}
    assert (all_trs[t1["id"]]["asset"]["from"], all_trs[t1["id"]]["to"]) == (env["loc_a_name"], env["loc_b_name"])
    assert (all_trs[t2["id"]]["asset"]["from"], all_trs[t2["id"]]["to"]) == (env["loc_b_name"], env["loc_c_name"])
    assert (all_trs[t3["id"]]["asset"]["from"], all_trs[t3["id"]]["to"]) == (env["loc_c_name"], env["loc_d_name"])

    # Rejected transfer preserves its original source D -> A even if another move happens
    t_rej = client.post(f"/api/assets/{ast['id']}/transfer", headers=env["eng"], json={"to_location_id": env["loc_a"], "reason": "Reject check"}).json()
    assert client.post(f"/api/transfers/{t_rej['id']}/reject", headers=env["mgr"], json={"reason": "Stay at D"}).status_code == 200
    t_rej_row = next(x for x in client.get("/api/transfers", headers=env["mgr"]).json() if x["id"] == t_rej["id"])
    assert t_rej_row["asset"]["from"] == env["loc_d_name"] and t_rej_row["to"] == env["loc_a_name"]

    # Stale transfer approval refused (asset moved underneath pending request from D -> A)
    t_stale = client.post(f"/api/assets/{ast['id']}/transfer", headers=env["eng"], json={"to_location_id": env["loc_a"], "reason": "Stale test"}).json()
    with SessionLocal() as db:
        a_db = db.get(m.Asset, ast["id"])
        a_db.location_id = env["loc_b"]
        db.commit()
    stale_res = client.post(f"/api/transfers/{t_stale['id']}/approve", headers=env["mgr"], json={})
    assert stale_res.status_code == 409
    assert "stale" in stale_res.json()["detail"].lower()

    # Legacy ambiguous / unrecorded row renders "Unknown" and reports unresolved count
    with SessionLocal() as db:
        leg = m.Transfer(
            organization_id=env["org_id"],
            site_id=env["site_id"],
            asset_id=ast["id"],
            from_location_id=None,
            from_location_name=None,
            to_location_id=env["loc_c"],
            status="rejected",
            requested_by=env["eng_id"],
            decided_by=env["mgr_id"],
            reason="Legacy unknown source",
        )
        db.add(leg)
        db.commit()
        leg_id = leg.id
    res_list = client.get("/api/transfers", headers=env["mgr"])
    assert int(res_list.headers.get("X-Unresolved-Legacy-Transfers", "0")) >= 1
    leg_row = next(x for x in res_list.json() if x["id"] == leg_id)
    assert leg_row["asset"]["from"] == "Unknown"


def test_issue10_alembic_0031_single_head_legacy_reconciliation_and_downgrade(monkeypatch):
    backend_dir = os.path.dirname(os.path.dirname(__file__))
    cfg = Config(os.path.join(backend_dir, "alembic.ini"))
    cfg.set_main_option("script_location", os.path.join(backend_dir, "alembic"))
    script = ScriptDirectory.from_config(cfg)
    assert len(script.get_heads()) == 1
    assert any(r.revision == "0031_transfer_from_location" for r in script.walk_revisions())

    with tempfile.TemporaryDirectory() as tmpdir:
        db_url = normalize_database_url(f"sqlite:///{os.path.join(tmpdir, 'mig0031.db')}")
        monkeypatch.setenv("DATABASE_URL", db_url)
        cfg.set_main_option("sqlalchemy.url", db_url)
        eng = create_engine(db_url)
        try:
            with eng.begin() as conn:
                conn.execute(text("CREATE TABLE locations (id INTEGER PRIMARY KEY, organization_id INTEGER, name VARCHAR(100))"))
                conn.execute(text("CREATE TABLE location_history (id INTEGER PRIMARY KEY, organization_id INTEGER, asset_id INTEGER, from_location VARCHAR(100), to_location VARCHAR(100), moved_at DATETIME)"))
                conn.execute(text("CREATE TABLE transfers (id INTEGER PRIMARY KEY, organization_id INTEGER, site_id INTEGER, asset_id INTEGER, to_location_id INTEGER, status VARCHAR(20), requested_by INTEGER, decided_by INTEGER, reason TEXT, created_at DATETIME)"))
                conn.execute(text("INSERT INTO locations (id, organization_id, name) VALUES (1, 1, 'Bay A'), (2, 1, 'Bay B'), (3, 1, 'Bay C')"))
                # Unambiguous approved transfer (matched via location_history) vs ambiguous rejected transfer
                conn.execute(text("INSERT INTO transfers (id, organization_id, asset_id, to_location_id, status, requested_by, reason, created_at) VALUES (10, 1, 1, 2, 'approved', 1, 'L1', '2026-02-01 10:00:00')"))
                conn.execute(text("INSERT INTO location_history (id, organization_id, asset_id, from_location, to_location, moved_at) VALUES (10, 1, 1, 'Bay A', 'Bay B', '2026-02-01 11:00:00')"))
                conn.execute(text("INSERT INTO transfers (id, organization_id, asset_id, to_location_id, status, requested_by, reason, created_at) VALUES (11, 1, 1, 3, 'rejected', 1, 'L2', '2026-03-01 10:00:00')"))

            command.stamp(cfg, "0030_sop_contributors")
            command.upgrade(cfg, "0031_transfer_from_location")
            cols = {c["name"] for c in sa_inspect(eng).get_columns("transfers")}
            assert {"from_location_id", "from_location_name"}.issubset(cols)
            with eng.connect() as conn:
                r10 = conn.execute(text("SELECT from_location_id, from_location_name FROM transfers WHERE id = 10")).fetchone()
                r11 = conn.execute(text("SELECT from_location_id, from_location_name FROM transfers WHERE id = 11")).fetchone()
                assert r10 == (1, "Bay A")
                assert r11 == (None, None)

            command.downgrade(cfg, "0030_sop_contributors")
            cols_down = {c["name"] for c in sa_inspect(eng).get_columns("transfers")}
            assert "from_location_id" not in cols_down and "from_location_name" not in cols_down
            command.upgrade(cfg, "head")
        finally:
            eng.dispose()
            app_main.configure_logging()


# =====================================================================
# ISSUE 11 — PURCHASE REJECTION REASON TYPE CHECK
# =====================================================================
def test_issue11_purchase_reject_reason_type_validation(client):
    env = _new_org_env(client)
    part = client.post(
        "/api/parts",
        headers=env["mgr"],
        json={"sku": f"PRJ-{uuid.uuid4().hex[:4]}", "name": "PR Valve", "stock": 5, "unit_cost": 50.0, "warehouse_id": env["wh_id"]},
    ).json()
    pr = client.post(
        "/api/procurement/requests",
        headers=env["store"],
        json={"part_id": part["id"], "qty": 3, "notes": "Need valves"},
    ).json()
    pr_id = pr["id"]

    # Non-string reason payloads must return 422 (never 500) and preserve requested status
    for bad_reason in (123, 45.6, True, False, ["bad"], {"k": "v"}):
        res = client.post(
            f"/api/procurement/requests/{pr_id}/action/reject",
            headers=env["purch"],
            json={"reason": bad_reason},
        )
        assert res.status_code == 422, f"Expected 422 for {bad_reason!r}, got {res.status_code}: {res.text}"

    with SessionLocal() as db:
        pr_row = db.get(m.PurchaseRequest, pr_id)
        assert pr_row.status == "requested"
        assert db.scalar(select(m.AuditLog).where(m.AuditLog.entity == "purchase_request", m.AuditLog.entity_id == pr_id, m.AuditLog.action == "reject_pr")) is None

    # Valid rejection with text succeeds cleanly; null/missing reason also stays supported on a second PR
    pr2 = client.post("/api/procurement/requests", headers=env["store"], json={"part_id": part["id"], "qty": 2}).json()
    assert client.post(f"/api/procurement/requests/{pr_id}/action/reject", headers=env["purch"], json={"reason": "  Over budget  "}).status_code == 200
    assert client.post(f"/api/procurement/requests/{pr2['id']}/action/reject", headers=env["purch"], json={}).status_code == 200


# =====================================================================
# ISSUE 13 — BACKEND GANTT UTC SERIALIZATION & TIMEZONE ROUNDTRIP
# =====================================================================
def test_issue13_gantt_utc_serialization_and_roundtrip_stability(client):
    env = _new_org_env(client)
    asset = client.post("/api/assets", headers=env["sa"], json={"name": "Gantt Lathe", "location_id": env["loc_a"], "requires_calibration": False}).json()
    wo = client.post("/api/jobs", headers=env["tech"], json={"asset_id": asset["id"], "type": "repair", "title": "TZ Roundtrip WO"}).json()
    jid = wo["id"]

    # Schedule at 09:00 Asia/Kolkata (+05:30) == 03:30:00Z UTC
    r1 = client.put(
        f"/api/jobs/{jid}/reschedule",
        headers=env["adm"],
        json={"scheduled_start": "2026-12-28T09:00:00+05:30", "estimated_hours": 4},
    )
    assert r1.status_code == 200
    assert r1.json()["scheduled_start"] == "2026-12-28T03:30:00Z"
    assert r1.json()["scheduled_end"] == "2026-12-28T07:30:00Z"

    gantt_row = next(g for g in client.get("/api/jobs/gantt", headers=env["adm"]).json() if g["id"] == jid)
    assert gantt_row["start"] == "2026-12-28T03:30:00Z"
    assert gantt_row["end"] == "2026-12-28T07:30:00Z"

    # Repeatedly saving the exact returned UTC timestamp leaves start/end completely unchanged
    for _ in range(2):
        r_again = client.put(
            f"/api/jobs/{jid}/reschedule",
            headers=env["adm"],
            json={"scheduled_start": gantt_row["start"], "estimated_hours": 4},
        )
        assert r_again.status_code == 200
        assert r_again.json()["scheduled_start"] == "2026-12-28T03:30:00Z"
        assert r_again.json()["scheduled_end"] == "2026-12-28T07:30:00Z"
