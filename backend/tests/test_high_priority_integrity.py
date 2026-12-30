"""Dedicated regression tests for the six high-priority integrity fixes."""
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
import math
import uuid

import pytest
from sqlalchemy import select

from conftest import login
from app import main as app_main
from app import models as m
from app.db import SessionLocal, utcnow


DEMO_ADMIN = ("superadmin@cmms.test", "SuperAdmin@123")
DEMO_MGR = ("manager@cmms.test", "Manager@123")
DEMO_ENG = ("engineer@cmms.test", "Engineer@123")
DEMO_TECH = ("tech@cmms.test", "Tech@123")


_CREATED_ORG_IDS: list[int] = []


@pytest.fixture(autouse=True)
def _cleanup_created_orgs():
    _CREATED_ORG_IDS.clear()
    yield
    if _CREATED_ORG_IDS:
        _cleanup_org(*_CREATED_ORG_IDS)
        _CREATED_ORG_IDS.clear()


def _cleanup_org(*org_ids: int):
    if not org_ids:
        return
    with SessionLocal() as db:
        oid_set = list(org_ids)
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


def _new_org_env(client):
    """Create a fresh isolated organization with admin, manager, tech, location, cost centre, warehouse, and asset."""
    sa_hdr = login(client, *DEMO_ADMIN)
    tag = uuid.uuid4().hex[:6].upper()
    org = client.post(
        "/api/organizations",
        headers=sa_hdr,
        json={"code": f"ZHP{tag}", "name": f"Z_HP Integrity Org {tag}"},
    ).json()
    org_id = org["id"]
    _CREATED_ORG_IDS.append(org_id)
    site = client.post(
        "/api/sites",
        headers=sa_hdr,
        json={"organization_id": org_id, "code": f"ZST{tag}", "name": f"Z_HP Site {tag}"},
    ).json()
    site_id = site["id"]

    with SessionLocal() as db:
        from app.security import hash_password

        pw = hash_password("Pass@12345")
        loc = db.scalar(select(m.Location).where(m.Location.organization_id == org_id, m.Location.site_id == site_id))
        if not loc:
            loc = m.Location(organization_id=org_id, site_id=site_id, name=f"Z_HP Bay {tag}")
            db.add(loc)
            db.flush()
        loc2 = m.Location(organization_id=org_id, site_id=site_id, name=f"Z_HP Dock {tag}")
        db.add(loc2)
        db.flush()

        wh = m.Warehouse(organization_id=org_id, site_id=site_id, code=f"WH-{tag}", name=f"WH {tag}")
        db.add(wh)
        cc = m.CostCentre(organization_id=org_id, code=f"CC-{tag}", name=f"CC {tag}", budget_annual=50000.0)
        db.add(cc)

        u_mgr = m.User(
            organization_id=org_id,
            site_id=site_id,
            name=f"HP Manager {tag}",
            email=f"hp_mgr_{tag.lower()}@cmms.test",
            password_hash=pw,
            role="maintenance_manager",
        )
        u_eng = m.User(
            organization_id=org_id,
            site_id=site_id,
            name=f"HP Engineer {tag}",
            email=f"hp_eng_{tag.lower()}@cmms.test",
            password_hash=pw,
            role="maintenance_engineer",
        )
        u_tech = m.User(
            organization_id=org_id,
            site_id=site_id,
            name=f"HP Tech {tag}",
            email=f"hp_tech_{tag.lower()}@cmms.test",
            password_hash=pw,
            role="technician",
        )
        db.add_all([u_mgr, u_eng, u_tech])
        db.commit()
        ids = {
            "org_id": org_id,
            "site_id": site_id,
            "loc_id": loc.id,
            "loc2_id": loc2.id,
            "wh_id": wh.id,
            "cc_id": cc.id,
            "mgr_email": u_mgr.email,
            "eng_email": u_eng.email,
            "tech_email": u_tech.email,
            "mgr_id": u_mgr.id,
            "eng_id": u_eng.id,
            "tech_id": u_tech.id,
        }

    return {
        **ids,
        "sa": sa_hdr,
        "mgr": login(client, ids["mgr_email"], "Pass@12345"),
        "eng": login(client, ids["eng_email"], "Pass@12345"),
        "tech": login(client, ids["tech_email"], "Pass@12345"),
    }


def _close_wo_flow(client, env, asset_id, *, labour_hours=0.0, labour_rate=0.0, parts=None):
    wo = client.post(
        "/api/jobs",
        headers=env["tech"],
        json={
            "asset_id": asset_id,
            "type": "repair",
            "title": f"WO {uuid.uuid4().hex[:5]}",
            "priority": "high",
            "cost_centre_id": env["cc_id"],
            "assigned_to": env["tech_id"],
        },
    ).json()
    jid = wo["id"]
    assert client.post(f"/api/jobs/{jid}/action/send", headers=env["tech"], json={}).status_code == 200
    assert client.post(f"/api/jobs/{jid}/action/approve", headers=env["mgr"], json={}).status_code == 200
    assert client.post(f"/api/jobs/{jid}/action/start", headers=env["tech"], json={}).status_code == 200

    for pid, qty in (parts or []):
        rp = client.post(
            f"/api/jobs/{jid}/parts",
            headers=env["tech"],
            json={"part_id": pid, "qty": qty, "warehouse_id": env["wh_id"]},
        )
        assert rp.status_code == 201, rp.text

    for step in client.get(f"/api/jobs/{jid}", headers=env["tech"]).json()["checklists"]:
        if step["is_mandatory"] and not step["is_completed"]:
            client.post(f"/api/jobs/{jid}/checklists/{step['id']}/toggle", headers=env["tech"], json={"completed": True})

    w = client.put(
        f"/api/jobs/{jid}/work",
        headers=env["tech"],
        json={
            "breakdown_reason": "Bearing wear",
            "action_taken": "Replaced bearing",
            "labour_hours": labour_hours,
            "labour_rate": labour_rate,
        },
    )
    assert w.status_code == 200
    cls = client.post(
        f"/api/jobs/{jid}/action/close",
        headers=env["mgr"],
        json={"signature_password": "Pass@12345", "signature_meaning": "Verify WO completion"},
    )
    assert cls.status_code == 200, cls.text
    return cls.json()


# =====================================================================
# ISSUE 1 — COMPLETED WORK ORDER INVENTORY AND COST INTEGRITY
# =====================================================================
def test_issue1_exact_700_repro_and_terminal_wo_part_blocks(client):
    env = _new_org_env(client)
    asset = client.post(
        "/api/assets",
        headers=env["mgr"],
        json={"name": "CNC Spindle 1", "location_id": env["loc_id"], "requires_calibration": False, "cost_centre_id": env["cc_id"]},
    ).json()
    p1 = client.post(
        "/api/parts",
        headers=env["mgr"],
        json={"sku": f"SP-600-{uuid.uuid4().hex[:4]}", "name": "Precision Bearing", "stock": 10, "unit_cost": 150.0, "warehouse_id": env["wh_id"]},
    ).json()
    p2 = client.post(
        "/api/parts",
        headers=env["mgr"],
        json={"sku": f"SP-400-{uuid.uuid4().hex[:4]}", "name": "Shaft Seal", "stock": 5, "unit_cost": 200.0, "warehouse_id": env["wh_id"]},
    ).json()

    # Exact ₹700 scenario: 4 * 150 = 600 parts + 1h * 100 = 100 labour = ₹700; warehouse stock becomes 6
    closed_wo = _close_wo_flow(client, env, asset["id"], labour_hours=1.0, labour_rate=100.0, parts=[(p1["id"], 4)])
    assert closed_wo["status"] == "completed"
    assert closed_wo["total_cost"] == 700.0
    jp_id = closed_wo["parts"][0]["id"]

    cc_before = next(c for c in client.get("/api/cost-centres", headers=env["mgr"]).json() if c["id"] == env["cc_id"])
    assert cc_before["budget_spent"] == 700.0
    part_before = client.get("/api/parts", headers=env["mgr"]).json()
    assert next(p for p in part_before if p["id"] == p1["id"])["stock"] == 6

    # Deleting the issued part on the completed WO must fail with 409
    r_del = client.delete(f"/api/jobs/{closed_wo['id']}/parts/{jp_id}", headers=env["tech"])
    assert r_del.status_code == 409

    # Adding another part to the completed WO must fail with 409
    r_add = client.post(
        f"/api/jobs/{closed_wo['id']}/parts",
        headers=env["tech"],
        json={"part_id": p2["id"], "qty": 2, "warehouse_id": env["wh_id"]},
    )
    assert r_add.status_code == 409

    # Physical stock, reservations, WO cost, and cost-centre budget remain untouched
    wo_check = client.get(f"/api/jobs/{closed_wo['id']}", headers=env["mgr"]).json()
    assert wo_check["total_cost"] == 700.0
    assert len(wo_check["parts"]) == 1
    cc_after = next(c for c in client.get("/api/cost-centres", headers=env["mgr"]).json() if c["id"] == env["cc_id"])
    assert cc_after["budget_spent"] == 700.0
    with SessionLocal() as db:
        st1 = db.scalar(select(m.InventoryStock).where(m.InventoryStock.part_id == p1["id"], m.InventoryStock.warehouse_id == env["wh_id"]))
        st2 = db.scalar(select(m.InventoryStock).where(m.InventoryStock.part_id == p2["id"], m.InventoryStock.warehouse_id == env["wh_id"]))
        assert st1.on_hand == 6 and st1.reserved_qty == 0
        assert st2.on_hand == 5 and st2.reserved_qty == 0

    # Legitimate post-closure return via return_job_part still succeeds & credits cost centre once; duplicate fails 409
    r_ret = client.post(f"/api/jobs/{closed_wo['id']}/parts/{jp_id}/return", headers=env["tech"], json={})
    assert r_ret.status_code == 200
    assert client.post(f"/api/jobs/{closed_wo['id']}/parts/{jp_id}/return", headers=env["tech"], json={}).status_code == 409
    cc_credited = next(c for c in client.get("/api/cost-centres", headers=env["mgr"]).json() if c["id"] == env["cc_id"])
    assert cc_credited["budget_spent"] == 100.0  # 700 - 600 credited

    # Deleting a "returned" part is still 409
    assert client.delete(f"/api/jobs/{closed_wo['id']}/parts/{jp_id}", headers=env["tech"]).status_code == 409

    # Test cancelled, rejected, and legacy "closed" WOs block add and delete
    a2 = client.post("/api/assets", headers=env["mgr"], json={"name": "Pump X", "location_id": env["loc_id"], "requires_calibration": False}).json()
    w_cancel = client.post("/api/jobs", headers=env["tech"], json={"asset_id": a2["id"], "type": "repair", "title": "Cancel WO"}).json()
    jp_cancel = client.post(f"/api/jobs/{w_cancel['id']}/parts", headers=env["tech"], json={"part_id": p2["id"], "qty": 1, "warehouse_id": env["wh_id"]}).json()["parts"][0]["id"]
    assert client.post(f"/api/jobs/{w_cancel['id']}/action/cancel", headers=env["mgr"], json={"reason": "No longer needed"}).status_code == 200
    assert client.post(f"/api/jobs/{w_cancel['id']}/parts", headers=env["tech"], json={"part_id": p2["id"], "qty": 1, "warehouse_id": env["wh_id"]}).status_code == 409
    assert client.delete(f"/api/jobs/{w_cancel['id']}/parts/{jp_cancel}", headers=env["tech"]).status_code == 409

    w_rej = client.post("/api/jobs", headers=env["tech"], json={"asset_id": a2["id"], "type": "repair", "title": "Reject WO"}).json()
    jp_rej = client.post(f"/api/jobs/{w_rej['id']}/parts", headers=env["tech"], json={"part_id": p2["id"], "qty": 1, "warehouse_id": env["wh_id"]}).json()["parts"][0]["id"]
    client.post(f"/api/jobs/{w_rej['id']}/action/send", headers=env["tech"], json={})
    assert client.post(f"/api/jobs/{w_rej['id']}/action/reject", headers=env["mgr"], json={"reason": "Duplicate"}).status_code == 200
    assert client.post(f"/api/jobs/{w_rej['id']}/parts", headers=env["tech"], json={"part_id": p2["id"], "qty": 1, "warehouse_id": env["wh_id"]}).status_code == 409
    assert client.delete(f"/api/jobs/{w_rej['id']}/parts/{jp_rej}", headers=env["tech"]).status_code == 409

    # Explicit "closed" status check
    with SessionLocal() as db:
        jb = db.get(m.Job, closed_wo["id"])
        jb.status = "closed"
        db.commit()
    assert client.post(f"/api/jobs/{closed_wo['id']}/parts", headers=env["tech"], json={"part_id": p2["id"], "qty": 1, "warehouse_id": env["wh_id"]}).status_code == 409
    assert client.delete(f"/api/jobs/{closed_wo['id']}/parts/{jp_id}", headers=env["tech"]).status_code == 409


def test_issue1_active_delete_and_issued_delete_block_and_concurrency(client):
    env = _new_org_env(client)
    asset = client.post("/api/assets", headers=env["mgr"], json={"name": "Lathe C", "location_id": env["loc_id"], "requires_calibration": False}).json()
    part = client.post("/api/parts", headers=env["mgr"], json={"sku": f"SP-CONC-{uuid.uuid4().hex[:4]}", "name": "Bolt Kit", "stock": 10, "unit_cost": 50.0, "warehouse_id": env["wh_id"]}).json()

    # Active WO allows deleting reserved part cleanly
    j = client.post("/api/jobs", headers=env["tech"], json={"asset_id": asset["id"], "type": "repair", "title": "Active del test", "assigned_to": env["tech_id"]}).json()
    jid = j["id"]
    client.post(f"/api/jobs/{jid}/action/send", headers=env["tech"], json={})
    client.post(f"/api/jobs/{jid}/action/approve", headers=env["mgr"], json={})
    client.post(f"/api/jobs/{jid}/action/start", headers=env["tech"], json={})
    add_r = client.post(f"/api/jobs/{jid}/parts", headers=env["tech"], json={"part_id": part["id"], "qty": 2, "warehouse_id": env["wh_id"]})
    assert add_r.status_code == 201
    jp_id = add_r.json()["parts"][0]["id"]
    assert client.delete(f"/api/jobs/{jid}/parts/{jp_id}", headers=env["tech"]).status_code == 200

    # Issued part record directly on active job cannot be deleted via remove_job_part (409)
    add2 = client.post(f"/api/jobs/{jid}/parts", headers=env["tech"], json={"part_id": part["id"], "qty": 1, "warehouse_id": env["wh_id"]}).json()
    jp2_id = add2["parts"][0]["id"]
    with SessionLocal() as db:
        jp2 = db.get(m.JobPart, jp2_id)
        jp2.status = "issued"
        db.commit()
    assert client.delete(f"/api/jobs/{jid}/parts/{jp2_id}", headers=env["tech"]).status_code == 409
    with SessionLocal() as db:
        jp2 = db.get(m.JobPart, jp2_id)
        jp2.status = "reserved"
        db.commit()

    # Complete checklist + work details so close is ready, then race close vs add_job_part
    for step in client.get(f"/api/jobs/{jid}", headers=env["tech"]).json()["checklists"]:
        if step["is_mandatory"] and not step["is_completed"]:
            client.post(f"/api/jobs/{jid}/checklists/{step['id']}/toggle", headers=env["tech"], json={"completed": True})
    client.put(f"/api/jobs/{jid}/work", headers=env["tech"], json={"breakdown_reason": "Loose bolt", "action_taken": "Tightened", "labour_hours": 1.0, "labour_rate": 100.0})

    def do_close():
        return client.post(f"/api/jobs/{jid}/action/close", headers=env["mgr"], json={"signature_password": "Pass@12345", "signature_meaning": "Close"})

    def do_add():
        return client.post(f"/api/jobs/{jid}/parts", headers=env["tech"], json={"part_id": part["id"], "qty": 3, "warehouse_id": env["wh_id"]})

    with ThreadPoolExecutor(max_workers=2) as pool:
        f_close = pool.submit(do_close)
        f_add = pool.submit(do_add)
        r_close = f_close.result()
        r_add = f_add.result()

    assert r_close.status_code == 200
    assert r_add.status_code in (201, 409)
    # Invariant: no dangling reservation remains on the closed job; stock matches exact issued qty
    with SessionLocal() as db:
        st = db.scalar(select(m.InventoryStock).where(m.InventoryStock.part_id == part["id"], m.InventoryStock.warehouse_id == env["wh_id"]))
        jparts = db.scalars(select(m.JobPart).where(m.JobPart.job_id == jid)).all()
        assert st.reserved_qty == 0
        expected_issued = 4 if r_add.status_code == 201 else 1
        assert sum(int(p.qty) for p in jparts if p.status == "issued") == expected_issued
        assert st.on_hand == 10 - expected_issued


# =====================================================================
# ISSUE 2 — NEGATIVE INVENTORY AND SPARE PART VALUES
# =====================================================================
def test_issue2_spare_part_validation_and_atomic_stock_adjustments(client):
    env = _new_org_env(client)
    before_count = len(client.get("/api/parts", headers=env["mgr"]).json())

    bad_payloads = [
        {"sku": "B1", "name": "Bad Neg Stock", "stock": -3, "unit_cost": 100},
        {"sku": "B2", "name": "Bad Neg Cost", "stock": 5, "unit_cost": -100},
        {"sku": "B3", "name": "Bad Neg Min", "stock": 5, "min_level": -1, "unit_cost": 10},
        {"sku": "B4", "name": "Bad Neg Max", "stock": 5, "max_level": -2, "unit_cost": 10},
        {"sku": "B5", "name": "Bad Frac Stock", "stock": 1.5, "unit_cost": 10},
        {"sku": "B6", "name": "Bad Str Frac", "stock": "2.5", "unit_cost": 10},
        {"sku": "B7", "name": "Bad Bool Stock", "stock": True, "unit_cost": 10},
        {"sku": "B8", "name": "Bad Bool Cost", "stock": 2, "unit_cost": False},
        {"sku": "B9", "name": "Bad NonNum Stock", "stock": "abc", "unit_cost": 10},
        {"sku": "B10", "name": "Bad Null Stock", "stock": None, "unit_cost": 10},
        {"sku": "B11", "name": "Bad Null Cost", "stock": 2, "unit_cost": None},
        {"sku": "B12", "name": "Bad NaN Cost", "stock": 2, "unit_cost": "NaN"},
        {"sku": "B13", "name": "Bad Inf Cost", "stock": 2, "unit_cost": "Infinity"},
        {"sku": "B14", "name": "Bad Max<Min", "stock": 5, "min_level": 10, "max_level": 4, "unit_cost": 10},
    ]
    for bad in bad_payloads:
        bad["warehouse_id"] = env["wh_id"]
        res = client.post("/api/parts", headers=env["mgr"], json=bad)
        assert res.status_code == 422, f"Expected 422 for {bad}, got {res.status_code}: {res.text}"

    # No partial SparePart rows created
    assert len(client.get("/api/parts", headers=env["mgr"]).json()) == before_count

    # Zero opening stock and zero unit cost allowed; max_level=0 allowed
    p_zero = client.post(
        "/api/parts",
        headers=env["mgr"],
        json={"sku": f"Z-{uuid.uuid4().hex[:4]}", "name": "Zero Part", "stock": 0, "min_level": 2, "max_level": 0, "unit_cost": 0, "warehouse_id": env["wh_id"]},
    )
    assert p_zero.status_code == 201, p_zero.text

    # Decimal unit_cost allowed with valid integer stock
    p_dec = client.post(
        "/api/parts",
        headers=env["mgr"],
        json={"sku": f"D-{uuid.uuid4().hex[:4]}", "name": "Decimal Cost Part", "stock": 10, "min_level": 2, "max_level": 20, "unit_cost": 12.75, "warehouse_id": env["wh_id"]},
    )
    assert p_dec.status_code == 201, p_dec.text
    pid = p_dec.json()["id"]

    # Adjust stock validation
    for bad_qty in (1.5, "2.5", True, False, "abc", None, "NaN", "Infinity"):
        r = client.post(f"/api/parts/{pid}/stock", headers=env["mgr"], json={"qty": bad_qty, "warehouse_id": env["wh_id"]})
        assert r.status_code == 422, f"Expected 422 for qty={bad_qty!r}, got {r.status_code}"
    assert client.post(f"/api/parts/{pid}/stock", headers=env["mgr"], json={"warehouse_id": env["wh_id"]}).status_code == 422

    # Valid signed deduction
    r_sub = client.post(f"/api/parts/{pid}/stock", headers=env["mgr"], json={"qty": -3, "warehouse_id": env["wh_id"]})
    assert r_sub.status_code == 200 and r_sub.json()["stock"] == 7

    # Reserve 4 on a WO, then attempting -5 (would leave 2 < 4 reserved) returns 409
    asset = client.post("/api/assets", headers=env["mgr"], json={"name": "Adj Asset", "location_id": env["loc_id"], "requires_calibration": False}).json()
    wo = client.post("/api/jobs", headers=env["tech"], json={"asset_id": asset["id"], "type": "repair", "title": "Reserve Check"}).json()
    assert client.post(f"/api/jobs/{wo['id']}/parts", headers=env["tech"], json={"part_id": pid, "qty": 4, "warehouse_id": env["wh_id"]}).status_code == 201
    r_below_res = client.post(f"/api/parts/{pid}/stock", headers=env["mgr"], json={"qty": -5, "warehouse_id": env["wh_id"]})
    assert r_below_res.status_code == 409
    r_neg = client.post(f"/api/parts/{pid}/stock", headers=env["mgr"], json={"qty": -10, "warehouse_id": env["wh_id"]})
    assert r_neg.status_code == 409

    # Concurrent stock adjustments preserve exact total (start 7, 8 threads * +2 = +16 -> 23)
    with ThreadPoolExecutor(max_workers=4) as pool:
        futs = [
            pool.submit(client.post, f"/api/parts/{pid}/stock", headers=env["mgr"], json={"qty": 2, "warehouse_id": env["wh_id"]})
            for _ in range(8)
        ]
        results = [f.result() for f in futs]
    assert all(r.status_code == 200 for r in results)
    with SessionLocal() as db:
        st = db.scalar(select(m.InventoryStock).where(m.InventoryStock.part_id == pid, m.InventoryStock.warehouse_id == env["wh_id"]))
        pr = db.get(m.SparePart, pid)
        assert st.on_hand == 23
        assert pr.stock == 23


# =====================================================================
# ISSUE 3 — MISSING AUDIT LOG ENTRIES
# =====================================================================
def test_issue3_org_site_and_calibration_audit_persistence_and_rollback(client, monkeypatch):
    sa = login(client, *DEMO_ADMIN)
    tag = uuid.uuid4().hex[:6].upper()

    # 1. Organization create & update
    org_r = client.post("/api/organizations", headers=sa, json={"code": f"AUD{tag}", "name": f"Audit Org {tag}"})
    assert org_r.status_code == 201
    oid = org_r.json()["id"]
    _CREATED_ORG_IDS.append(oid)
    upd_org_r = client.put(f"/api/organizations/{oid}", headers=sa, json={"name": f"Audit Org {tag} v2"})
    assert upd_org_r.status_code == 200

    # 2. Site create & update
    site_r = client.post("/api/sites", headers=sa, json={"organization_id": oid, "code": f"ZSA{tag}", "name": f"Z_Audit Site {tag}"})
    assert site_r.status_code == 201
    sid = site_r.json()["id"]
    upd_site_r = client.put(f"/api/sites/{sid}", headers=sa, json={"name": f"Z_Audit Site {tag} v2"})
    assert upd_site_r.status_code == 200

    # 3. Calibration create & update (requires asset with requires_calibration=True)
    with SessionLocal() as db:
        loc = db.scalar(select(m.Location).where(m.Location.organization_id == oid, m.Location.site_id == sid))
        lid = loc.id
    ast = client.post(
        "/api/assets",
        headers=sa,
        json={"name": f"Cal Gauge {tag}", "location_id": lid, "requires_calibration": True},
    ).json()
    cal_r = client.post(
        "/api/calibrations",
        headers=sa,
        json={
            "asset_id": ast["id"],
            "last_calibrated_date": "2026-01-10",
            "next_due_date": "2027-01-10",
            "calibrated_by": "ISO Lab",
            "certificate_number": f"CERT-{tag}",
            "result": "pass",
        },
    )
    assert cal_r.status_code == 201, cal_r.text
    cid = cal_r.json()["id"]
    upd_cal_r = client.put(f"/api/calibrations/{cid}", headers=sa, json={"result": "conditional", "notes": "Zero offset"})
    assert upd_cal_r.status_code == 200

    # Verify all 6 audit entries persisted in a brand-new database session with exact metadata
    with SessionLocal() as db:
        checks = [
            ("organization", oid, "create_organization"),
            ("organization", oid, "update_organization"),
            ("site", sid, "create_site"),
            ("site", sid, "update_site"),
            ("calibration", cid, "create"),
            ("calibration", cid, "update"),
        ]
        for entity, eid, act in checks:
            logs = db.scalars(
                select(m.AuditLog).where(
                    m.AuditLog.organization_id == oid,
                    m.AuditLog.entity == entity,
                    m.AuditLog.entity_id == eid,
                    m.AuditLog.action == act,
                )
            ).all()
            assert len(logs) == 1, f"Expected 1 audit row for {(entity, eid, act)}, found {len(logs)}"
            assert logs[0].user_name
            assert logs[0].at is not None

    # Failed duplicate org creation must not create spurious audit log
    bad_dup = client.post("/api/organizations", headers=sa, json={"code": f"AUD{tag}", "name": "Dup"})
    assert bad_dup.status_code == 409
    with SessionLocal() as db:
        logs = db.scalars(
            select(m.AuditLog).where(
                m.AuditLog.organization_id == oid,
                m.AuditLog.entity == "organization",
                m.AuditLog.entity_id == oid,
                m.AuditLog.action == "create_organization",
            )
        ).all()
        assert len(logs) == 1

    # Simulated audit failure rolls back organization/site/calibration mutation
    def fail_audit(*args, **kwargs):
        raise RuntimeError("Simulated audit write error")

    monkeypatch.setattr(app_main, "audit", fail_audit)
    with pytest.raises(RuntimeError, match="Simulated audit write error"):
        with SessionLocal() as db:
            u_sa = db.scalar(select(m.User).where(m.User.email == DEMO_ADMIN[0]))
            app_main.create_organization(
                app_main.OrganizationCreateIn(code=f"RB{tag}", name="Rollback Org"),
                db=db,
                user=u_sa,
            )
    with SessionLocal() as db:
        assert db.scalar(select(m.Organization).where(m.Organization.code == f"RB{tag}")) is None


# =====================================================================
# ISSUE 4 — INVALID PREVENTIVE MAINTENANCE PLAN INTERVAL
# =====================================================================
def test_issue4_pm_plan_interval_and_transition_validation(client):
    env = _new_org_env(client)
    asset = client.post(
        "/api/assets",
        headers=env["mgr"],
        json={"name": "PM Comp", "location_id": env["loc_id"], "requires_calibration": False},
    ).json()

    # Running hours create with 0, negative, null -> 422
    for bad_h in (0, -10, None):
        r = client.post(
            "/api/plans",
            headers=env["mgr"],
            json={"asset_id": asset["id"], "title": "Bad RH Plan", "trigger_type": "running_hours", "interval_hours": bad_h},
        )
        assert r.status_code == 422

    # Valid running hours create -> 201
    p_res = client.post(
        "/api/plans",
        headers=env["mgr"],
        json={"asset_id": asset["id"], "title": "Valid RH Plan", "trigger_type": "running_hours", "interval_hours": 100},
    )
    assert p_res.status_code == 201, p_res.text
    plan_id = p_res.json()["id"]

    # Updating running-hours plan to 0, negative, null -> 422, original config untouched
    for bad_upd in (0, -25, None):
        r_upd = client.put(f"/api/plans/{plan_id}", headers=env["mgr"], json={"interval_hours": bad_upd})
        assert r_upd.status_code == 422
    plans = client.get("/api/plans", headers=env["mgr"]).json()
    saved = next(p for p in plans if p["id"] == plan_id)
    assert saved["interval_hours"] == 100.0
    assert saved["active"] is True
    assert saved["trigger_type"] == "running_hours"

    # Invalid fractional / custom interval / trigger transitions
    assert client.post("/api/plans", headers=env["mgr"], json={"asset_id": asset["id"], "title": "Frac days", "trigger_type": "calendar", "frequency_preset": "custom", "interval_days": 1.5}).status_code == 422
    assert client.post("/api/plans", headers=env["mgr"], json={"asset_id": asset["id"], "title": "Bad RH NaN", "trigger_type": "running_hours", "interval_hours": float("nan") if False else "NaN"}).status_code == 422
    assert client.put(f"/api/plans/{plan_id}", headers=env["mgr"], json={"trigger_type": "condition"}).status_code == 422
    assert client.put(f"/api/plans/{plan_id}", headers=env["mgr"], json={"trigger_type": "event", "event_trigger": "   "}).status_code == 422
    assert client.put(f"/api/plans/{plan_id}", headers=env["mgr"], json={"trigger_type": "calendar", "frequency_preset": "custom", "interval_days": 0}).status_code == 422
    saved2 = next(p for p in client.get("/api/plans", headers=env["mgr"]).json() if p["id"] == plan_id)
    assert saved2["trigger_type"] == "running_hours" and saved2["interval_hours"] == 100.0

    # Valid partial update (title only) and valid interval update -> 200
    assert client.put(f"/api/plans/{plan_id}", headers=env["mgr"], json={"title": "Renamed RH Plan"}).status_code == 200
    assert client.put(f"/api/plans/{plan_id}", headers=env["mgr"], json={"interval_hours": 150}).status_code == 200

    # Threshold trigger still generates a PM work order cleanly when runtime increases >= 150h
    rh_r = client.post(f"/api/assets/{asset['id']}/running-hours", headers=env["mgr"], json={"running_hours": 160})
    assert rh_r.status_code == 200, rh_r.text
    assert any(g["plan_code"] == saved["code"] for g in rh_r.json()["generated_wos"])


# =====================================================================
# ISSUE 5 — FIXED ASSET TRANSFER APPROVAL
# =====================================================================
def test_issue5_fixed_asset_transfer_approval_and_concurrency(client):
    env = _new_org_env(client)
    fixed_ast = client.post(
        "/api/assets",
        headers=env["mgr"],
        json={"name": "Fixed Boiler", "is_movable": False, "location_id": env["loc_id"], "requires_calibration": False},
    ).json()
    assert client.post(
        f"/api/assets/{fixed_ast['id']}/transfer",
        headers=env["eng"],
        json={"to_location_id": env["loc2_id"], "reason": "Move fixed"},
    ).status_code == 409

    # Movable asset -> pending transfer -> mark fixed -> approval must fail with 409
    mob_ast = client.post(
        "/api/assets",
        headers=env["mgr"],
        json={"name": "Mobile Forklift", "is_movable": True, "location_id": env["loc_id"], "requires_calibration": False},
    ).json()
    tr = client.post(
        f"/api/assets/{mob_ast['id']}/transfer",
        headers=env["eng"],
        json={"to_location_id": env["loc2_id"], "reason": "Move to dock"},
    )
    assert tr.status_code == 201
    tid = tr.json()["id"]

    # Direct location change via asset edit still rejected 409
    assert client.put(f"/api/assets/{mob_ast['id']}", headers=env["sa"], json={"location_id": env["loc2_id"]}).status_code == 409

    # Mark asset fixed
    assert client.put(f"/api/assets/{mob_ast['id']}", headers=env["sa"], json={"is_movable": False}).status_code == 200

    # Approval must be blocked (409) without mutating asset or transfer or history
    app_r = client.post(f"/api/transfers/{tid}/approve", headers=env["mgr"], json={})
    assert app_r.status_code == 409
    assert app_r.json()["detail"] == "This asset is now fixed and cannot be transferred."

    ast_after = client.get(f"/api/assets/{mob_ast['id']}", headers=env["mgr"]).json()
    assert ast_after["location_id"] == env["loc_id"]
    with SessionLocal() as db:
        a_db = db.get(m.Asset, mob_ast["id"])
        t_db = db.get(m.Transfer, tid)
        hist = db.scalars(select(m.LocationHistory).where(m.LocationHistory.asset_id == mob_ast["id"])).all()
        assert a_db.location_id == env["loc_id"]
        assert t_db.status == "pending" and t_db.decided_by is None
        assert len(hist) == 1  # only initial creation entry

    # Authorized rejection of the invalid pending transfer succeeds cleanly
    rej_r = client.post(f"/api/transfers/{tid}/reject", headers=env["mgr"], json={"reason": "Asset bolted down"})
    assert rej_r.status_code == 200 and rej_r.json()["status"] == "rejected"

    # Normal movable asset transfer approval succeeds, and concurrent fix vs approve preserves integrity
    mob2 = client.post(
        "/api/assets",
        headers=env["mgr"],
        json={"name": "Mobile Cart", "is_movable": True, "location_id": env["loc_id"], "requires_calibration": False},
    ).json()
    tr2 = client.post(
        f"/api/assets/{mob2['id']}/transfer",
        headers=env["eng"],
        json={"to_location_id": env["loc2_id"], "reason": "Move cart"},
    ).json()
    assert client.post(f"/api/transfers/{tr2['id']}/approve", headers=env["mgr"], json={}).status_code == 200

    mob3 = client.post(
        "/api/assets",
        headers=env["mgr"],
        json={"name": "Concurrent Cart", "is_movable": True, "location_id": env["loc2_id"], "requires_calibration": False},
    ).json()
    tr3 = client.post(
        f"/api/assets/{mob3['id']}/transfer",
        headers=env["eng"],
        json={"to_location_id": env["loc_id"], "reason": "Move back"},
    ).json()

    with ThreadPoolExecutor(max_workers=2) as pool:
        f_fix = pool.submit(client.put, f"/api/assets/{mob3['id']}", headers=env["sa"], json={"is_movable": False})
        f_app = pool.submit(client.post, f"/api/transfers/{tr3['id']}/approve", headers=env["mgr"], json={})
        r_fix = f_fix.result()
        r_app = f_app.result()

    assert r_fix.status_code == 200
    assert r_app.status_code in (200, 409)
    with SessionLocal() as db:
        a3 = db.get(m.Asset, mob3["id"])
        t3 = db.get(m.Transfer, tr3["id"])
        if r_app.status_code == 409:
            assert a3.location_id == env["loc2_id"]
            assert t3.status == "pending"
        else:
            assert a3.location_id == env["loc_id"]
            assert t3.status == "approved"


# =====================================================================
# ISSUE 6 — MAINTENANCE KPI CALCULATIONS
# =====================================================================
def test_issue6_kpi_accuracy_empty_leap_partial_overlap_crew_and_pm_obligations(client):
    env_empty = _new_org_env(client)
    # 1. Empty org: no fake 65%, 100%, or 61320 MTBF
    k_empty = client.get("/api/reports/kpis", headers=env_empty["mgr"]).json()
    assert k_empty["pm_compliance_pct"] is None
    assert k_empty["pm_on_time"] == 0 and k_empty["pm_total"] == 0
    assert k_empty["wrench_time_pct"] is None
    assert k_empty["mtbf_hours"] is None
    assert k_empty["mttr_hours"] is None
    assert k_empty["mtta_hours"] is None
    assert k_empty["availability"] is None
    assert k_empty["backlog_hours"] == 0.0
    assert k_empty["total_cost"] == 0.0
    assert k_empty["failure_count"] == 0

    csv_empty = client.get("/api/reports/export?report_type=kpis", headers=env_empty["mgr"]).text
    assert "N/A" in csv_empty and "None" not in csv_empty

    # 2. Known assets in Leap Year (2024 = 8784h) vs Non-Leap Year (2025 = 8760h) with zero vs overlapping failures
    env = _new_org_env(client)
    with SessionLocal() as db:
        a1 = m.Asset(
            organization_id=env["org_id"],
            site_id=env["site_id"],
            code=f"KPI-A1-{uuid.uuid4().hex[:4]}",
            name="KPI Asset 1",
            tier="asset",
            install_date=date(2023, 1, 1),
            location_id=env["loc_id"],
        )
        a2 = m.Asset(
            organization_id=env["org_id"],
            site_id=env["site_id"],
            code=f"KPI-A2-{uuid.uuid4().hex[:4]}",
            name="KPI Asset 2",
            tier="asset",
            install_date=date(2023, 6, 1),
            location_id=env["loc_id"],
        )
        db.add_all([a1, a2])
        db.commit()
        a1_id, a2_id = a1.id, a2.id

    # Zero failures -> MTBF/MTTR must be null, availability 100.0%, exposure exact 2 * 8784 = 17568.0 in leap year 2024
    k24_0 = client.get("/api/reports/kpis?year=2024", headers=env["mgr"]).json()
    assert k24_0["scheduled_exposure_hours"] == 17568.0
    assert k24_0["mtbf_hours"] is None
    assert k24_0["mttr_hours"] is None
    assert k24_0["availability"] == 100.0

    k25_0 = client.get("/api/reports/kpis?year=2025", headers=env["mgr"]).json()
    assert k25_0["scheduled_exposure_hours"] == 17520.0
    assert k25_0["mtbf_hours"] is None

    # Overlapping repairs on a1 in 2024: [10:00-14:00] (4h) and [12:00-16:00] (4h)
    # Total repair event hours = 8.0h -> MTTR = 4.0h
    # Merged asset downtime = 6.0h (NOT 8.0h!) -> Uptime = 17568 - 6 = 17562.0h -> MTBF = 17562 / 2 = 8781.0h
    with SessionLocal() as db:
        j1 = m.Job(
            organization_id=env["org_id"],
            site_id=env["site_id"],
            wo_number=f"WO-K24-1-{uuid.uuid4().hex[:4]}",
            type="repair",
            din_type="repair",
            asset_id=a1_id,
            title="Repair Overlap 1",
            status="completed",
            created_by=env["tech_id"],
            assigned_to=env["tech_id"],
            breakdown_start_at=datetime(2024, 2, 29, 10, 0),
            breakdown_end_at=datetime(2024, 2, 29, 14, 0),
            start_time=datetime(2024, 2, 29, 10, 0),
            end_time=datetime(2024, 2, 29, 14, 0),
            labour_hours=6.0,  # 2 crew * 4h elapsed = 8 person-h -> 75.0% wrench time
            created_at=datetime(2024, 2, 29, 9, 0),
        )
        j2 = m.Job(
            organization_id=env["org_id"],
            site_id=env["site_id"],
            wo_number=f"WO-K24-2-{uuid.uuid4().hex[:4]}",
            type="repair",
            din_type="repair",
            asset_id=a1_id,
            title="Repair Overlap 2",
            status="completed",
            created_by=env["tech_id"],
            assigned_to=env["tech_id"],
            breakdown_start_at=datetime(2024, 2, 29, 12, 0),
            breakdown_end_at=datetime(2024, 2, 29, 16, 0),
            start_time=datetime(2024, 2, 29, 12, 0),
            end_time=datetime(2024, 2, 29, 16, 0),
            labour_hours=0.0,  # zero recorded on 4h 1-tech job
            created_at=datetime(2024, 2, 29, 11, 0),
        )
        db.add_all([j1, j2])
        db.flush()
        # Add 2-tech crew assignment to j1 (4h * 2 = 8 person-h; j2 4h * 1 = 4 person-h -> total denom 12 person-h, labour 6.0 -> 50.0%)
        db.add(m.WorkOrderAssignment(organization_id=env["org_id"], job_id=j1.id, user_id=env["tech_id"], role_in_job="lead"))
        db.add(m.WorkOrderAssignment(organization_id=env["org_id"], job_id=j1.id, user_id=env["eng_id"], role_in_job="helper"))
        db.commit()

    k24 = client.get("/api/reports/kpis?year=2024", headers=env["mgr"]).json()
    assert k24["failure_count"] == 2
    assert k24["downtime_hours"] == 6.0
    assert k24["mttr_hours"] == 4.0
    assert k24["mtbf_hours"] == 8781.0
    assert k24["operating_hours_basis"] == "estimated"
    assert k24["wrench_time_pct"] == 50.0
    assert k24["mtta_hours"] == 1.0  # both created 1h before start_time

    # Recorded running_hours readings on all eligible assets -> basis switches to "recorded"
    with SessionLocal() as db:
        db.add_all([
            m.ConditionReading(organization_id=env["org_id"], asset_id=a1_id, metric="running_hours", value=1000.0, unit="h", recorded_at=datetime(2024, 1, 2, 0, 0)),
            m.ConditionReading(organization_id=env["org_id"], asset_id=a1_id, metric="running_hours", value=3500.0, unit="h", recorded_at=datetime(2024, 12, 30, 0, 0)),
            m.ConditionReading(organization_id=env["org_id"], asset_id=a2_id, metric="running_hours", value=500.0, unit="h", recorded_at=datetime(2024, 1, 2, 0, 0)),
            m.ConditionReading(organization_id=env["org_id"], asset_id=a2_id, metric="running_hours", value=2000.0, unit="h", recorded_at=datetime(2024, 12, 30, 0, 0)),
        ])
        db.commit()
    k24_rec = client.get("/api/reports/kpis?year=2024", headers=env["mgr"]).json()
    assert k24_rec["operating_hours_basis"] == "recorded"
    assert k24_rec["operating_hours"] == 4000.0  # (3500-1000) + (2000-500)
    assert k24_rec["mtbf_hours"] == 2000.0

    # Zero-duration repair & genuine zero labour -> MTTR = 0.0 and Wrench Time = 0.0 (preserved!)
    with SessionLocal() as db:
        j_zero = m.Job(
            organization_id=env["org_id"],
            site_id=env["site_id"],
            wo_number=f"WO-Z25-{uuid.uuid4().hex[:4]}",
            type="repair",
            din_type="repair",
            asset_id=a1_id,
            title="Zero Duration Reset",
            status="completed",
            created_by=env["tech_id"],
            assigned_to=env["tech_id"],
            breakdown_start_at=datetime(2025, 3, 1, 10, 0),
            breakdown_end_at=datetime(2025, 3, 1, 10, 0),
            start_time=datetime(2025, 3, 1, 10, 0),
            end_time=datetime(2025, 3, 1, 11, 0),
            labour_hours=0.0,
            created_at=datetime(2025, 3, 1, 10, 0),
        )
        db.add(j_zero)
        db.commit()
    k25 = client.get("/api/reports/kpis?year=2025", headers=env["mgr"]).json()
    assert k25["mttr_hours"] == 0.0
    assert k25["wrench_time_pct"] == 0.0

    # PM Compliance: 1 on-time, 1 late, 1 overdue open, 1 future open (ignored), 1 cancelled (ignored) => 1/3 = 33.3%
    cur_yr = utcnow().year
    today = date.today()
    past_due = max(date(cur_yr, 1, 1), today - timedelta(days=5))
    if today > date(cur_yr, 1, 1):
        with SessionLocal() as db:
            db.add_all([
                m.Job(
                    organization_id=env["org_id"],
                    site_id=env["site_id"],
                    wo_number=f"WO-PM1-{uuid.uuid4().hex[:4]}",
                    type="scheduled",
                    din_type="servicing",
                    asset_id=a1_id,
                    title="PM On Time",
                    status="completed",
                    created_by=env["tech_id"],
                    due_date=past_due,
                    end_time=datetime(past_due.year, past_due.month, past_due.day, 12, 0),
                ),
                m.Job(
                    organization_id=env["org_id"],
                    site_id=env["site_id"],
                    wo_number=f"WO-PM2-{uuid.uuid4().hex[:4]}",
                    type="scheduled",
                    din_type="servicing",
                    asset_id=a1_id,
                    title="PM Late",
                    status="completed",
                    created_by=env["tech_id"],
                    due_date=past_due,
                    end_time=datetime(past_due.year, past_due.month, past_due.day, 12, 0) + timedelta(days=2),
                ),
                m.Job(
                    organization_id=env["org_id"],
                    site_id=env["site_id"],
                    wo_number=f"WO-PM3-{uuid.uuid4().hex[:4]}",
                    type="scheduled",
                    din_type="servicing",
                    asset_id=a1_id,
                    title="PM Overdue Open",
                    status="created",
                    created_by=env["tech_id"],
                    due_date=past_due,
                ),
                m.Job(
                    organization_id=env["org_id"],
                    site_id=env["site_id"],
                    wo_number=f"WO-PM4-{uuid.uuid4().hex[:4]}",
                    type="scheduled",
                    din_type="servicing",
                    asset_id=a1_id,
                    title="PM Future Open",
                    status="created",
                    created_by=env["tech_id"],
                    due_date=today + timedelta(days=10),
                ),
                m.Job(
                    organization_id=env["org_id"],
                    site_id=env["site_id"],
                    wo_number=f"WO-PM5-{uuid.uuid4().hex[:4]}",
                    type="scheduled",
                    din_type="servicing",
                    asset_id=a1_id,
                    title="PM Cancelled",
                    status="cancelled",
                    created_by=env["tech_id"],
                    due_date=past_due,
                ),
            ])
            db.commit()
        k_cur = client.get(f"/api/reports/kpis?year={cur_yr}", headers=env["mgr"]).json()
        assert k_cur["pm_on_time"] == 1
        assert k_cur["pm_total"] == 3
        assert k_cur["pm_compliance_pct"] == 33.3
        # Partial current year exposure < 2 * 365 * 24 (17520h) if evaluated before Dec 31 23:59
        assert 0 < k_cur["scheduled_exposure_hours"] <= 17568.0

    # Cross-org isolation: empty org still sees null KPIs
    assert client.get("/api/reports/kpis?year=2024", headers=env_empty["mgr"]).json()["failure_count"] == 0
