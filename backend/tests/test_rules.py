"""Tests for the business rules the POC promises: roles, one open job per asset,
job lifecycle, stock deduction, transfers, lockout and reports."""
import pytest
from conftest import login


def new_asset(client, h, name="Test Lathe", movable=False):
    loc = client.get("/api/locations", headers=h).json()[0]["id"]
    r = client.post("/api/assets", headers=h, json={"name": name, "is_movable": movable, "location_id": loc})
    assert r.status_code == 201, r.text
    return r.json()


def new_job(client, h, asset_id, **kw):
    body = {"type": "repair", "asset_id": asset_id, "title": "Test fault", "priority": "high"}
    body.update(kw)
    return client.post("/api/jobs", headers=h, json=body)


# ------------------------------------------------------------ auth and roles
def test_login_wrong_password_gives_clear_message(client):
    r = client.post("/api/login", json={"email": "tech@cmms.test", "password": "nope"})
    assert r.status_code == 401
    assert "not correct" in r.json()["detail"]


def test_lockout_after_five_wrong_attempts(client):
    for _ in range(5):
        client.post("/api/login", json={"email": "auditor@cmms.test", "password": "bad"})
    r = client.post("/api/login", json={"email": "auditor@cmms.test", "password": "Audit@123"})
    assert r.status_code == 423
    assert "Maximum login attempts reached" in r.json()["detail"]


def test_requires_login(client):
    assert client.get("/api/jobs").status_code == 401


def test_menu_depends_on_role(client, tech, purchase):
    assert "audit" not in client.get("/api/me", headers=tech).json()["menu"]
    assert client.get("/api/me", headers=purchase).json()["menu"] == ["dashboard", "procurement"]


def test_technician_cannot_approve_or_see_audit(client, tech):
    assert client.get("/api/audit", headers=tech).status_code == 403
    sent = [j for j in client.get("/api/jobs?status=sent_for_approval", headers=tech).json()][0]
    r = client.post(f"/api/jobs/{sent['id']}/action/approve", headers=tech, json={})
    assert r.status_code == 403


def test_purchase_manager_cannot_create_job(client, purchase, tech):
    asset = client.get("/api/assets", headers=tech).json()[-1]
    assert new_job(client, purchase, asset["id"]).status_code == 403


# ------------------------------------------------------------ jobs
def test_one_open_job_per_asset(client, superadmin, tech):
    a = new_asset(client, superadmin, "OneJob Machine")
    first = new_job(client, tech, a["id"])
    assert first.status_code == 201
    second = new_job(client, tech, a["id"])
    assert second.status_code == 409
    assert f"#{first.json()['id']}" in second.json()["detail"]


def test_full_lifecycle_and_stock_deduction(client, superadmin, tech, manager):
    a = new_asset(client, superadmin, "Lifecycle Machine")
    tech_id = client.get("/api/me", headers=tech).json()["id"]
    job = new_job(client, tech, a["id"], estimated_cost=1000, assigned_to=tech_id).json()
    assert job["status"] == "created" and "send" in job["actions"]
    jid = job["id"]

    # cannot jump ahead
    assert client.post(f"/api/jobs/{jid}/action/start", headers=tech, json={}).status_code == 409

    assert client.post(f"/api/jobs/{jid}/action/send", headers=tech, json={}).json()["status"] == "sent_for_approval"
    # technician now sees no actions, manager sees approve and reject
    assert client.get(f"/api/jobs/{jid}", headers=tech).json()["actions"] == []
    assert client.get(f"/api/jobs/{jid}", headers=manager).json()["actions"] == ["approve", "reject"]

    assert client.post(f"/api/jobs/{jid}/action/approve", headers=manager, json={}).json()["status"] == "approved"
    assert client.post(f"/api/jobs/{jid}/action/start", headers=tech, json={}).json()["status"] == "in_progress"

    part = next(p for p in client.get("/api/parts", headers=tech).json() if p["sku"] == "FUS-10A")
    before = part["stock"]
    r = client.post(f"/api/jobs/{jid}/parts", headers=tech, json={"part_id": part["id"], "qty": 4})
    assert r.status_code == 201

    for step in client.get(f"/api/jobs/{jid}", headers=tech).json()["checklists"]:
        if step["is_mandatory"] and not step["is_completed"]:
            assert client.post(f"/api/jobs/{jid}/checklists/{step['id']}/toggle", headers=tech, json={"completed": True}).status_code == 200

    # repair job cannot close without a breakdown reason
    assert client.post(f"/api/jobs/{jid}/action/close", headers=tech, json={}).status_code == 422
    client.put(f"/api/jobs/{jid}/work", headers=tech,
               json={"breakdown_reason": "Blown fuse", "action_taken": "Replaced", "labour_hours": 2, "labour_rate": 100})
    done = client.post(
        f"/api/jobs/{jid}/action/close",
        headers=tech,
        json={"signature_password": "Tech@123", "signature_meaning": "Verified fuse replacement"},
    ).json()
    assert done["status"] == "completed"
    assert done["total_cost"] == 4 * 15 + 2 * 100

    after = next(p for p in client.get("/api/parts", headers=tech).json() if p["sku"] == "FUS-10A")["stock"]
    assert after == before - 4

    # asset is free for a new job again
    assert new_job(client, tech, a["id"]).status_code == 201


def test_reject_needs_reason_and_can_be_revised(client, admin, tech, manager):
    a = new_asset(client, admin, "Reject Machine")
    jid = new_job(client, tech, a["id"]).json()["id"]
    client.post(f"/api/jobs/{jid}/action/send", headers=tech, json={})
    assert client.post(f"/api/jobs/{jid}/action/reject", headers=manager, json={}).status_code == 422
    r = client.post(f"/api/jobs/{jid}/action/reject", headers=manager, json={"reason": "Need a quote first"})
    assert r.json()["status"] == "rejected" and r.json()["rejection_reason"] == "Need a quote first"
    assert client.post(f"/api/jobs/{jid}/action/revise", headers=tech, json={}).json()["status"] == "created"


def test_job_editable_only_in_created(client, admin, tech):
    a = new_asset(client, admin, "Edit Machine")
    j = new_job(client, tech, a["id"]).json()
    body = {"type": "repair", "asset_id": a["id"], "title": "Changed title", "priority": "low"}
    assert client.patch(f"/api/jobs/{j['id']}", headers=tech, json=body).status_code == 200
    client.post(f"/api/jobs/{j['id']}/action/send", headers=tech, json={})
    assert client.patch(f"/api/jobs/{j['id']}", headers=tech, json=body).status_code == 409


def test_cannot_use_more_parts_than_in_stock(client, admin, tech, manager):
    a = new_asset(client, admin, "Stock Machine")
    jid = new_job(client, tech, a["id"]).json()["id"]
    client.post(f"/api/jobs/{jid}/action/send", headers=tech, json={})
    client.post(f"/api/jobs/{jid}/action/approve", headers=manager, json={})
    client.post(f"/api/jobs/{jid}/action/start", headers=tech, json={})
    part = client.get("/api/parts", headers=tech).json()[0]
    r = client.post(f"/api/jobs/{jid}/parts", headers=tech, json={"part_id": part["id"], "qty": part["stock"] + 1})
    assert r.status_code == 409 and "in stock" in r.json()["detail"]


def test_scheduled_job_needs_due_date(client, admin, tech):
    a = new_asset(client, admin, "Schedule Machine")
    assert new_job(client, tech, a["id"], type="scheduled").status_code == 422


# ------------------------------------------------------------ transfers
def test_transfer_flow_updates_location_and_history(client, admin, tech, manager, engineer):
    a = new_asset(client, admin, "Movable Cart", movable=True)
    locs = client.get("/api/locations", headers=tech).json()
    target = next(l for l in locs if l["name"] != a["location"])
    t = client.post(f"/api/assets/{a['id']}/transfer", headers=engineer, json={"to_location_id": target["id"]})
    assert t.status_code == 201
    # second request while pending is refused
    assert client.post(f"/api/assets/{a['id']}/transfer", headers=engineer,
                       json={"to_location_id": target["id"]}).status_code == 409
    assert client.post(f"/api/transfers/{t.json()['id']}/approve", headers=tech, json={}).status_code == 403
    assert client.post(f"/api/transfers/{t.json()['id']}/approve", headers=manager, json={}).json()["status"] == "approved"
    detail = client.get(f"/api/assets/{a['id']}", headers=tech).json()
    assert detail["location"] == target["name"]
    assert detail["history"][0]["to"] == target["name"]


def test_fixed_asset_cannot_be_transferred(client, admin, engineer):
    a = new_asset(client, admin, "Fixed Boiler", movable=False)
    loc = client.get("/api/locations", headers=engineer).json()[-1]["id"]
    assert client.post(f"/api/assets/{a['id']}/transfer", headers=engineer, json={"to_location_id": loc}).status_code == 409


# ------------------------------------------------------------ parts, reports, audit
def test_low_stock_and_purchase_quantity(client, tech):
    low = [p for p in client.get("/api/parts", headers=tech).json() if p["low"]]
    assert low, "seed data should contain low-stock parts"
    for p in low:
        assert p["order_qty"] == p["max_level"] - p["stock"]


def test_mtbf_report_matches_manual_formula(client, manager):
    r = client.get("/api/reports/mtbf?asset_id=1", headers=manager).json()
    assert r["failures"] >= 1
    assert r["mtbf_hours"] == pytest.approx(r["uptime_hours"] / r["failures"], abs=0.1)


def test_downtime_report_has_twelve_months(client, manager):
    r = client.get("/api/reports/downtime?asset_id=1", headers=manager).json()
    assert len(r["months"]) == 12
    assert all(m["total"] == pytest.approx(m["repair"] + m["scheduled"], abs=0.11) for m in r["months"])


def test_audit_log_records_actions(client, manager):
    rows = client.get("/api/audit?q=approve", headers=manager).json()
    assert rows and rows[0]["user"]


def test_notifications_reach_manager(client, manager):
    n = client.get("/api/notifications", headers=manager).json()
    assert n["unread"] >= 1
    client.post("/api/notifications/read-all", headers=manager)
    assert client.get("/api/notifications", headers=manager).json()["unread"] == 0


def test_dashboard_shape_per_role(client, manager, tech, ceo):
    assert "pending_approvals" in client.get("/api/dashboard", headers=manager).json()
    assert "my_tasks" in client.get("/api/dashboard", headers=tech).json()
    assert "kpis" in client.get("/api/dashboard", headers=ceo).json()


def test_kanban_columns_and_wo_self_approval_blocked(client, admin, manager, engineer, tech):
    # 1. Maintenance Engineer creates & sends a WO -> cannot self-approve (403); Manager can approve (200)
    a1 = new_asset(client, admin, "Kanban Pending Asset")
    j1 = new_job(client, engineer, a1["id"]).json()
    assert client.post(f"/api/jobs/{j1['id']}/action/send", headers=engineer, json={}).status_code == 200

    # Pending approval job appears under sent_for_approval (NOT created), and approve is hidden for creator
    j1_eng = client.get(f"/api/jobs/{j1['id']}", headers=engineer).json()
    assert "approve" not in j1_eng["actions"]
    assert client.post(f"/api/jobs/{j1['id']}/action/approve", headers=engineer, json={}).status_code == 403

    board = client.get("/api/jobs/kanban", headers=manager).json()
    assert any(x["id"] == j1["id"] for x in board["sent_for_approval"])
    assert all(x["id"] != j1["id"] for x in board["created"])

    assert client.post(f"/api/jobs/{j1['id']}/action/approve", headers=manager, json={}).status_code == 200

    # 2. Completed WO appears under closed (NOT created), and rejected WO is excluded from created
    tech_id = client.get("/api/me", headers=tech).json()["id"]
    a2 = new_asset(client, admin, "Kanban Closed Asset")
    j2 = new_job(client, tech, a2["id"], assigned_to=tech_id).json()
    client.post(f"/api/jobs/{j2['id']}/action/send", headers=tech, json={})
    client.post(f"/api/jobs/{j2['id']}/action/approve", headers=manager, json={})
    client.post(f"/api/jobs/{j2['id']}/action/start", headers=tech, json={})
    for step in client.get(f"/api/jobs/{j2['id']}", headers=tech).json()["checklists"]:
        if step["is_mandatory"] and not step["is_completed"]:
            assert client.post(f"/api/jobs/{j2['id']}/checklists/{step['id']}/toggle", headers=tech, json={"completed": True}).status_code == 200
    client.put(f"/api/jobs/{j2['id']}/work", headers=tech, json={"breakdown_reason": "Belt worn", "action_taken": "Replaced"})
    assert (
        client.post(
            f"/api/jobs/{j2['id']}/action/close",
            headers=tech,
            json={"signature_password": "Tech@123", "signature_meaning": "Kanban close test"},
        ).status_code
        == 200
    )

    a3 = new_asset(client, admin, "Kanban Rejected Asset")
    j3 = new_job(client, tech, a3["id"]).json()
    client.post(f"/api/jobs/{j3['id']}/action/send", headers=tech, json={})
    assert client.post(f"/api/jobs/{j3['id']}/action/reject", headers=manager, json={"reason": "Invalid scope"}).status_code == 200

    board_after = client.get("/api/jobs/kanban", headers=manager).json()
    assert any(x["id"] == j2["id"] for x in board_after["closed"])
    assert all(x["id"] != j2["id"] for x in board_after["created"])
    assert all(x["id"] != j3["id"] for x in board_after["created"])

    # 3. Maintenance Manager cannot self-approve their own WO either -> 403; Engineer can approve -> 200
    a4 = new_asset(client, admin, "Manager Self-Approve Block")
    j4 = new_job(client, manager, a4["id"]).json()
    client.post(f"/api/jobs/{j4['id']}/action/send", headers=manager, json={})
    assert client.post(f"/api/jobs/{j4['id']}/action/approve", headers=manager, json={}).status_code == 403
    assert client.post(f"/api/jobs/{j4['id']}/action/approve", headers=engineer, json={}).status_code == 200


def test_loto_sign_permission_enabled_for_tech_engineer_manager_and_enforced(client, admin, manager, engineer, tech, production):
    from sqlalchemy import select
    from app import models as m
    from app.db import SessionLocal
    from app.main import ensure_builtin_roles

    # 1. Existing DB built-in roles receive job.loto_sign via ensure_builtin_roles
    with SessionLocal() as db:
        for rn in ("technician", "maintenance_engineer", "maintenance_manager"):
            row = db.scalar(select(m.CustomRole).where(m.CustomRole.name == rn))
            row.privileges = [p for p in (row.privileges or []) if p != "job.loto_sign"]
        db.commit()
        ensure_builtin_roles(db)
        for rn in ("technician", "maintenance_engineer", "maintenance_manager"):
            row = db.scalar(select(m.CustomRole).where(m.CustomRole.name == rn))
            assert "job.loto_sign" in (row.privileges or [])

    # 2. Tech sees job.loto_sign in /api/me and can sign LOTO then start work; role without job.loto_sign gets 403
    assert "job.loto_sign" in client.get("/api/me", headers=tech).json()["permissions"]
    tech_id = client.get("/api/me", headers=tech).json()["id"]
    a = new_asset(client, admin, "LOTO Perm Machine")
    j = client.post(
        "/api/jobs",
        headers=engineer,
        json={"type": "repair", "asset_id": a["id"], "title": "LOTO Valve Isolation", "priority": "high", "loto_required": True, "assigned_to": tech_id},
    ).json()
    jid = j["id"]
    client.post(f"/api/jobs/{jid}/action/send", headers=engineer, json={})
    client.post(f"/api/jobs/{jid}/action/approve", headers=manager, json={})

    assert client.post(f"/api/jobs/{jid}/loto/sign", headers=production, json={"signature_password": "Prod@123", "signature_meaning": "Unauthorized"}).status_code == 403
    assert client.post(f"/api/jobs/{jid}/action/start", headers=tech, json={}).status_code == 400
    assert client.post(f"/api/jobs/{jid}/loto/sign", headers=tech, json={"signature_password": "Tech@123", "signature_meaning": "Zero energy verified"}).status_code == 200
    assert client.post(f"/api/jobs/{jid}/action/start", headers=tech, json={}).status_code == 200


def test_wo_work_assign_patch_and_transfer_integrity(client, admin, manager, engineer, tech, production):
    import uuid
    from app import models as m
    from app.db import SessionLocal
    from app.security import hash_password

    tag = uuid.uuid4().hex[:6]
    tech_id = client.get("/api/me", headers=tech).json()["id"]

    # 1. PATCH /api/jobs/{id}: creator or job.approve may edit; others get 403
    a_patch = new_asset(client, admin, f"Patch Integrity {tag}")
    j_patch = new_job(client, tech, a_patch["id"], assigned_to=tech_id).json()
    assert client.patch(f"/api/jobs/{j_patch['id']}", headers=production, json={"title": "Prod hijack"}).status_code == 403

    # Custom role with only job.create cannot edit someone else's job; custom role with only job.approve CAN edit
    r_creator_only = f"wo_creator_{tag}"
    r_approver_only = f"wo_approver_{tag}"
    r_disp_role = f"disp_only_{tag}"
    assert client.post("/api/roles", headers=admin, json={"name": r_creator_only, "display_name": "WO Creator", "privileges": ["job.create", "job.view"]}).status_code == 201
    assert client.post("/api/roles", headers=admin, json={"name": r_approver_only, "display_name": "WO Approver", "privileges": ["job.approve", "job.view"]}).status_code == 201
    assert client.post("/api/roles", headers=admin, json={"name": r_disp_role, "display_name": "Dispatcher", "privileges": ["workforce.dispatch", "job.view"]}).status_code == 201

    with SessionLocal() as db:
        for nm, em, rn in (
            ("Other Creator", f"cr_{tag}@cmms.test", r_creator_only),
            ("Custom Approver", f"ap_{tag}@cmms.test", r_approver_only),
            ("Custom Dispatcher", f"dsp_{tag}@cmms.test", r_disp_role),
        ):
            db.add(
                m.User(
                    name=nm,
                    full_name=nm,
                    username=f"{rn}_{tag}",
                    email=em,
                    password_hash=hash_password("UserPass@123"),
                    role=rn,
                    organization_id=1,
                    site_id=1,
                    status="active",
                    must_reset_password=False,
                )
            )
        db.commit()

    h_other_creator = {"Authorization": f"Bearer {client.post('/api/login', json={'email': f'cr_{tag}@cmms.test', 'password': 'UserPass@123'}).json()['token']}"}
    h_custom_approver = {"Authorization": f"Bearer {client.post('/api/login', json={'email': f'ap_{tag}@cmms.test', 'password': 'UserPass@123'}).json()['token']}"}
    h_dsp = {"Authorization": f"Bearer {client.post('/api/login', json={'email': f'dsp_{tag}@cmms.test', 'password': 'UserPass@123'}).json()['token']}"}

    assert client.patch(f"/api/jobs/{j_patch['id']}", headers=h_other_creator, json={"title": "Other creator blocked"}).status_code == 403
    assert client.patch(f"/api/jobs/{j_patch['id']}", headers=tech, json={"title": "Creator edited"}).status_code == 200
    assert client.patch(f"/api/jobs/{j_patch['id']}", headers=engineer, json={"title": "Engineer edited"}).status_code == 200
    assert client.patch(f"/api/jobs/{j_patch['id']}", headers=manager, json={"title": "Manager edited"}).status_code == 200
    assert client.patch(f"/api/jobs/{j_patch['id']}", headers=admin, json={"title": "Admin edited"}).status_code == 200
    assert client.patch(f"/api/jobs/{j_patch['id']}", headers=h_custom_approver, json={"title": "Approver edited"}).status_code == 200

    # 2. PUT /api/jobs/{id}/work: only in_progress or review allowed; otherwise 409; permission checked
    assert client.put(f"/api/jobs/{j_patch['id']}/work", headers=tech, json={"action_taken": "Too early"}).status_code == 409
    assert client.post(f"/api/jobs/{j_patch['id']}/action/send", headers=tech, json={}).status_code == 200
    assert client.post(f"/api/jobs/{j_patch['id']}/action/approve", headers=manager, json={}).status_code == 200
    assert client.put(f"/api/jobs/{j_patch['id']}/work", headers=tech, json={"action_taken": "Still approved"}).status_code == 409

    assert client.post(f"/api/jobs/{j_patch['id']}/action/start", headers=tech, json={}).status_code == 200
    assert client.put(f"/api/jobs/{j_patch['id']}/work", headers=production, json={"action_taken": "No perm"}).status_code == 403
    assert client.put(f"/api/jobs/{j_patch['id']}/work", headers=tech, json={"breakdown_reason": "Bearing wear", "action_taken": "Replaced"}).status_code == 200

    for step in client.get(f"/api/jobs/{j_patch['id']}", headers=tech).json()["checklists"]:
        if step["is_mandatory"] and not step["is_completed"]:
            assert client.post(f"/api/jobs/{j_patch['id']}/checklists/{step['id']}/toggle", headers=tech, json={"completed": True}).status_code == 200

    assert client.post(f"/api/jobs/{j_patch['id']}/action/review", headers=tech, json={}).status_code == 200
    assert client.put(f"/api/jobs/{j_patch['id']}/work", headers=tech, json={"action_taken": "Refined in review"}).status_code == 200

    # 3. PUT /api/jobs/{id}/assign uses workforce.dispatch and refuses terminal statuses (completed/closed/rejected/cancelled)
    assert client.put(f"/api/jobs/{j_patch['id']}/assign", headers=tech, json={"assigned_to": tech_id}).status_code == 403
    assert client.put(f"/api/jobs/{j_patch['id']}/assign", headers=h_dsp, json={"assigned_to": tech_id}).status_code == 200

    assert client.post(f"/api/jobs/{j_patch['id']}/action/close", headers=manager, json={"signature_password": "Manager@123", "signature_meaning": "Verified"}).status_code == 200
    r_closed_work = client.put(f"/api/jobs/{j_patch['id']}/work", headers=tech, json={"action_taken": "After close"})
    assert r_closed_work.status_code == 409
    assert "closed and cannot be edited" in r_closed_work.json()["detail"].lower()

    for term_status in ("completed", "closed", "rejected", "cancelled"):
        with SessionLocal() as db:
            row = db.get(m.Job, j_patch["id"])
            row.status = term_status
            db.commit()
        assert client.put(f"/api/jobs/{j_patch['id']}/assign", headers=manager, json={"assigned_to": tech_id}).status_code == 409
        assert client.post(f"/api/jobs/{j_patch['id']}/assignments", headers=manager, json={"user_id": tech_id, "role_in_job": "lead"}).status_code == 409

    # 4. Transfers: requester cannot approve or reject (even Admin -> 403); another authorized approver succeeds
    a_tr = new_asset(client, admin, f"Transfer Integrity {tag}", movable=True)
    locs = client.get("/api/locations", headers=admin).json()
    to_loc = next(l for l in locs if l["name"] != a_tr["location"])

    t_adm = client.post(f"/api/assets/{a_tr['id']}/transfer", headers=admin, json={"to_location_id": to_loc["id"], "reason": "Self transfer check"})
    assert t_adm.status_code == 201
    t_adm_id = t_adm.json()["id"]

    tr_list = client.get("/api/transfers", headers=admin).json()
    admin_id = client.get("/api/me", headers=admin).json()["id"]
    assert next(x for x in tr_list if x["id"] == t_adm_id)["requested_by_id"] == admin_id

    for decision in ("approve", "reject"):
        res = client.post(f"/api/transfers/{t_adm_id}/{decision}", headers=admin, json={"reason": "Self decide"})
        assert res.status_code == 403
        assert "Another authorized approver must decide this transfer." in res.json()["detail"]

    assert client.post(f"/api/transfers/{t_adm_id}/approve", headers=manager, json={}).status_code == 200

    # Manager requester also cannot approve or reject own transfer (403); Admin peer approves (200)
    back_loc = next(l for l in locs if l["name"] == a_tr["location"])
    t_mgr = client.post(f"/api/assets/{a_tr['id']}/transfer", headers=manager, json={"to_location_id": back_loc["id"], "reason": "Manager return"})
    assert t_mgr.status_code == 201
    t_mgr_id = t_mgr.json()["id"]
    for decision in ("approve", "reject"):
        res_m = client.post(f"/api/transfers/{t_mgr_id}/{decision}", headers=manager, json={"reason": "Self decide"})
        assert res_m.status_code == 403
        assert "Another authorized approver must decide this transfer." in res_m.json()["detail"]
    assert client.post(f"/api/transfers/{t_mgr_id}/approve", headers=admin, json={}).status_code == 200


def test_wo_checklist_gate_on_review_and_close(client, admin, manager, tech):
    import uuid
    from app import models as m
    from app.db import SessionLocal

    tag = uuid.uuid4().hex[:6]
    a = new_asset(client, admin, f"Checklist Gate {tag}")

    # 1. Job with mandatory + optional steps: review blocked (409) until all mandatory steps ticked;
    #    optional (is_mandatory=False) unticked step does NOT block review or close.
    tech_id = client.get("/api/me", headers=tech).json()["id"]
    j1 = new_job(client, tech, a["id"], assigned_to=tech_id).json()
    j1_id = j1["id"]
    with SessionLocal() as db:
        steps = db.query(m.WorkOrderChecklist).filter_by(job_id=j1_id).order_by(m.WorkOrderChecklist.step_number).all()
        assert len(steps) >= 2
        steps[-1].is_mandatory = False  # make last step optional
        db.commit()

    assert client.post(f"/api/jobs/{j1_id}/action/send", headers=tech, json={}).status_code == 200
    assert client.post(f"/api/jobs/{j1_id}/action/approve", headers=manager, json={}).status_code == 200
    assert client.post(f"/api/jobs/{j1_id}/action/start", headers=tech, json={}).status_code == 200
    client.put(f"/api/jobs/{j1_id}/work", headers=tech, json={"breakdown_reason": "Loose bolt", "action_taken": "Tightened"})

    detail = client.get(f"/api/jobs/{j1_id}", headers=tech).json()
    assert detail["all_mandatory_checked"] is False

    # Review blocked with 409 listing mandatory step numbers
    r_rev_block = client.post(f"/api/jobs/{j1_id}/action/review", headers=tech, json={})
    assert r_rev_block.status_code == 409
    assert "Complete all mandatory checklist steps before submitting for review." in r_rev_block.json()["detail"]
    assert "1" in r_rev_block.json()["detail"]
    assert "2" in r_rev_block.json()["detail"]

    # Close blocked BEFORE e-sig check (returns 409 even when no e-sig payload provided)
    r_cls_block = client.post(f"/api/jobs/{j1_id}/action/close", headers=tech, json={})
    assert r_cls_block.status_code == 409
    assert "1" in r_cls_block.json()["detail"]

    # Tick mandatory steps only (leave optional last step unticked)
    for step in detail["checklists"]:
        if step["is_mandatory"]:
            assert client.post(f"/api/jobs/{j1_id}/checklists/{step['id']}/toggle", headers=tech, json={"completed": True}).status_code == 200

    detail_after = client.get(f"/api/jobs/{j1_id}", headers=tech).json()
    assert detail_after["all_mandatory_checked"] is True

    # Review succeeds even with optional step unticked, and close succeeds too
    assert client.post(f"/api/jobs/{j1_id}/action/review", headers=tech, json={}).status_code == 200
    assert (
        client.post(
            f"/api/jobs/{j1_id}/action/close",
            headers=manager,
            json={"signature_password": "Manager@123", "signature_meaning": "Checklist gate verified"},
        ).status_code
        == 200
    )

    # 2. Untick one mandatory step on a new job -> direct close blocked (409), allowed after ticking
    j2 = new_job(client, tech, a["id"], assigned_to=tech_id).json()
    j2_id = j2["id"]
    client.post(f"/api/jobs/{j2_id}/action/send", headers=tech, json={})
    client.post(f"/api/jobs/{j2_id}/action/approve", headers=manager, json={})
    client.post(f"/api/jobs/{j2_id}/action/start", headers=tech, json={})
    client.put(f"/api/jobs/{j2_id}/work", headers=tech, json={"breakdown_reason": "Fuse", "action_taken": "Replaced"})
    steps2 = client.get(f"/api/jobs/{j2_id}", headers=tech).json()["checklists"]
    for s in steps2[:-1]:
        client.post(f"/api/jobs/{j2_id}/checklists/{s['id']}/toggle", headers=tech, json={"completed": True})
    r_cls2_block = client.post(
        f"/api/jobs/{j2_id}/action/close",
        headers=tech,
        json={"signature_password": "Tech@123", "signature_meaning": "Premature close"},
    )
    assert r_cls2_block.status_code == 409
    assert str(steps2[-1]["step_number"]) in r_cls2_block.json()["detail"]
    client.post(f"/api/jobs/{j2_id}/checklists/{steps2[-1]['id']}/toggle", headers=tech, json={"completed": True})
    assert (
        client.post(
            f"/api/jobs/{j2_id}/action/close",
            headers=tech,
            json={"signature_password": "Tech@123", "signature_meaning": "Closed after last mandatory step"},
        ).status_code
        == 200
    )

    # 3. Job with NO checklist steps is unaffected
    j3 = new_job(client, tech, a["id"], assigned_to=tech_id).json()
    j3_id = j3["id"]
    with SessionLocal() as db:
        db.query(m.WorkOrderChecklist).filter_by(job_id=j3_id).delete()
        db.commit()
    assert client.get(f"/api/jobs/{j3_id}", headers=tech).json()["all_mandatory_checked"] is True
    client.post(f"/api/jobs/{j3_id}/action/send", headers=tech, json={})
    client.post(f"/api/jobs/{j3_id}/action/approve", headers=manager, json={})
    client.post(f"/api/jobs/{j3_id}/action/start", headers=tech, json={})
    client.put(f"/api/jobs/{j3_id}/work", headers=tech, json={"breakdown_reason": "Reset", "action_taken": "Reset"})
    assert client.post(f"/api/jobs/{j3_id}/action/review", headers=tech, json={}).status_code == 200
    assert (
        client.post(
            f"/api/jobs/{j3_id}/action/close",
            headers=manager,
            json={"signature_password": "Manager@123", "signature_meaning": "No checklist close"},
        ).status_code
        == 200
    )

    # 4. Reject and revise (reopen) remain unaffected even when mandatory checklist steps are unticked
    j4 = new_job(client, tech, a["id"]).json()
    j4_id = j4["id"]
    client.post(f"/api/jobs/{j4_id}/action/send", headers=tech, json={})
    assert client.post(f"/api/jobs/{j4_id}/action/reject", headers=manager, json={"reason": "Missing info"}).status_code == 200
    assert client.post(f"/api/jobs/{j4_id}/action/revise", headers=tech, json={}).status_code == 200


def test_checklist_locked_after_terminal_statuses(client, admin, manager, tech):
    import uuid
    from app import models as m
    from app.db import SessionLocal

    tag = uuid.uuid4().hex[:6]
    a = new_asset(client, admin, f"Checklist Lock {tag}")
    tech_id = client.get("/api/me", headers=tech).json()["id"]
    j = new_job(client, tech, a["id"], assigned_to=tech_id).json()
    jid = j["id"]
    steps = j["checklists"]
    sid = steps[0]["id"]

    # Toggling works in created, approved, in_progress, review
    assert client.post(f"/api/jobs/{jid}/checklists/{sid}/toggle", headers=tech, json={"completed": True}).status_code == 200
    assert client.post(f"/api/jobs/{jid}/action/send", headers=tech, json={}).status_code == 200
    assert client.post(f"/api/jobs/{jid}/action/approve", headers=manager, json={}).status_code == 200
    assert client.post(f"/api/jobs/{jid}/checklists/{sid}/toggle", headers=tech, json={"completed": False}).status_code == 200
    assert client.post(f"/api/jobs/{jid}/action/start", headers=tech, json={}).status_code == 200
    for s in steps:
        assert client.post(f"/api/jobs/{jid}/checklists/{s['id']}/toggle", headers=tech, json={"completed": True}).status_code == 200
    assert client.post(f"/api/jobs/{jid}/action/review", headers=tech, json={}).status_code == 200
    assert client.post(f"/api/jobs/{jid}/checklists/{sid}/toggle", headers=tech, json={"completed": False}).status_code == 200
    assert client.post(f"/api/jobs/{jid}/checklists/{sid}/toggle", headers=tech, json={"completed": True}).status_code == 200

    client.put(f"/api/jobs/{jid}/work", headers=tech, json={"breakdown_reason": "Wear", "action_taken": "Replaced"})
    assert (
        client.post(
            f"/api/jobs/{jid}/action/close",
            headers=manager,
            json={"signature_password": "Manager@123", "signature_meaning": "Close and lock checklist"},
        ).status_code
        == 200
    )

    # Toggling on completed/closed/rejected/cancelled returns 409 and leaves step unchanged
    for term_status in ("completed", "closed", "rejected", "cancelled"):
        with SessionLocal() as db:
            job_row = db.get(m.Job, jid)
            job_row.status = term_status
            db.commit()
        r = client.post(f"/api/jobs/{jid}/checklists/{sid}/toggle", headers=tech, json={"completed": False})
        assert r.status_code == 409
        assert r.json()["detail"] == "This work order is closed; its checklist can no longer be changed."
        with SessionLocal() as db:
            assert db.get(m.WorkOrderChecklist, sid).is_completed is True


def test_pm_last_performed_duplicate_trigger_guard_and_cancel_workflow(client, admin, manager, tech, engineer, production):
    import uuid
    from datetime import date, timedelta
    from app import models as m
    from app.db import SessionLocal
    from app.main import run_scheduled_pm_sweep

    tag = uuid.uuid4().hex[:6].upper()
    a = new_asset(client, admin, f"PM Cancel Asset {tag}")
    tech_id = client.get("/api/me", headers=tech).json()["id"]
    yesterday = (date.today() - timedelta(days=1)).isoformat()

    # 1. Generating a PM WO (scheduler or manual) does NOT set last_performed_at or advance next_due_date; closing does
    plan = client.post(
        "/api/plans",
        headers=manager,
        json={
            "asset_id": a["id"],
            "title": f"Calendar Guard {tag}",
            "trigger_type": "calendar",
            "frequency_preset": "weekly",
            "next_due_date": yesterday,
            "assigned_to": tech_id,
        },
    ).json()
    pid = plan["id"]
    assert plan["last_performed_at"] is None

    # Scheduler generates 1 open WO, keeps last_performed_at=None and next_due_date unchanged
    with SessionLocal() as db:
        run_scheduled_pm_sweep(db)

    plan_after_gen = next(p for p in client.get("/api/plans", headers=manager).json() if p["id"] == pid)
    assert plan_after_gen["last_performed_at"] is None
    assert plan_after_gen["next_due_date"] == yesterday
    wo1_num = plan_after_gen["open_wo_number"]
    wo1_id = plan_after_gen["open_wo_id"]
    assert wo1_num and wo1_id

    # Second scheduler run & manual trigger while open do NOT duplicate (manual returns 409 naming open WO)
    with SessionLocal() as db:
        run_scheduled_pm_sweep(db)
    all_plan_jobs = [j for j in client.get(f"/api/jobs?asset_id={a['id']}", headers=manager).json() if f"[{plan['code']}]" in j["title"]]
    assert len(all_plan_jobs) == 1

    r_dup = client.post(f"/api/plans/{pid}/trigger", headers=manager, json={})
    assert r_dup.status_code == 409
    assert f"An open work order already exists for this plan: {wo1_num}." in r_dup.json()["detail"]

    # Complete & close wo1 -> NOW last_performed_at is populated and next_due_date advances
    assert client.post(f"/api/jobs/{wo1_id}/action/start", headers=tech, json={}).status_code == 200
    assert (
        client.post(
            f"/api/jobs/{wo1_id}/action/close",
            headers=manager,
            json={"signature_password": "Manager@123", "signature_meaning": "PM done"},
        ).status_code
        == 200
    )
    plan_after_close = next(p for p in client.get("/api/plans", headers=manager).json() if p["id"] == pid)
    assert plan_after_close["last_performed_at"] is not None
    assert plan_after_close["next_due_date"] == (date.today() + timedelta(days=7)).isoformat()
    assert plan_after_close["open_wo_id"] is None

    # Now manual trigger works again, then blocks second manual trigger with 409
    r_man = client.post(f"/api/plans/{pid}/trigger", headers=manager, json={})
    assert r_man.status_code == 200
    wo2_num = r_man.json()["wo_number"]
    r_man_dup = client.post(f"/api/plans/{pid}/trigger", headers=manager, json={})
    assert r_man_dup.status_code == 409
    assert wo2_num in r_man_dup.json()["detail"]

    # 2. Cancel workflow: created + planned allowed (creator or job.approve), releases reserved parts, notifies assignee, audits reason; in_progress blocked (409)
    a_cancel = new_asset(client, admin, f"Cancel Target Asset {tag}")
    part = next(p for p in client.get("/api/parts", headers=tech).json() if p["stock"] >= 5)
    whs = client.get("/api/warehouses", headers=manager).json()
    wh_id = whs[0]["id"]
    inv_before = next(s for s in client.get(f"/api/inventory/stock?part_id={part['id']}", headers=manager).json() if s["warehouse_id"] == wh_id)

    j_cr = client.post(
        "/api/jobs",
        headers=tech,
        json={"type": "repair", "asset_id": a_cancel["id"], "title": f"Cancel Created {tag}", "priority": "low", "assigned_to": tech_id},
    ).json()
    # Non-creator without job.approve gets 403
    assert client.post(f"/api/jobs/{j_cr['id']}/action/cancel", headers=production, json={"reason": "No perm"}).status_code == 403
    # Missing reason gets 422
    assert client.post(f"/api/jobs/{j_cr['id']}/action/cancel", headers=tech, json={"reason": "  "}).status_code == 422

    # Reserve 2 parts on j_cr then cancel by creator -> parts unreserved, status cancelled, audit recorded
    assert client.post(f"/api/jobs/{j_cr['id']}/parts", headers=tech, json={"part_id": part["id"], "qty": 2, "warehouse_id": wh_id}).status_code == 201
    r_c1 = client.post(f"/api/jobs/{j_cr['id']}/action/cancel", headers=tech, json={"reason": "Duplicate fault report"})
    assert r_c1.status_code == 200
    assert r_c1.json()["status"] == "cancelled"
    assert r_c1.json()["rejection_reason"] == "Duplicate fault report"
    inv_after = next(s for s in client.get(f"/api/inventory/stock?part_id={part['id']}", headers=manager).json() if s["warehouse_id"] == wh_id)
    assert inv_after["reserved_qty"] == inv_before["reserved_qty"]

    # Cancel from planned status by manager (job.approve) notifies assignee and records reason in audit log
    j_pl = client.post(
        "/api/jobs",
        headers=tech,
        json={"type": "repair", "asset_id": a_cancel["id"], "title": f"Cancel Planned {tag}", "priority": "low", "assigned_to": tech_id},
    ).json()
    assert client.post(f"/api/jobs/{j_pl['id']}/action/plan", headers=admin, json={}).status_code == 200
    r_c2 = client.post(f"/api/jobs/{j_pl['id']}/action/cancel", headers=manager, json={"reason": "Machine decommissioned"})
    assert r_c2.status_code == 200
    assert r_c2.json()["status"] == "cancelled"
    tech_notifs = client.get("/api/notifications", headers=tech).json()["items"]
    assert any("cancelled" in n["message"].lower() and "Machine decommissioned" in n["message"] for n in tech_notifs)
    audits = client.get("/api/audit?q=cancel", headers=admin).json()
    assert any(au["action"] == "job_cancel" and "Machine decommissioned" in au["detail"] for au in audits)

    # Cancel from in_progress returns 409 (even for admin/manager)
    j_ip = client.post(
        "/api/jobs",
        headers=tech,
        json={"type": "repair", "asset_id": a_cancel["id"], "title": f"Cancel InProgress {tag}", "priority": "low"},
    ).json()
    client.post(f"/api/jobs/{j_ip['id']}/action/send", headers=tech, json={})
    client.post(f"/api/jobs/{j_ip['id']}/action/approve", headers=manager, json={})
    client.post(f"/api/jobs/{j_ip['id']}/action/start", headers=tech, json={})
    assert client.post(f"/api/jobs/{j_ip['id']}/action/cancel", headers=admin, json={"reason": "Too late"}).status_code == 409


def test_assign_does_not_approve_and_separation_of_duties(client, admin, manager, engineer, tech, production):
    tech_id = client.get("/api/me", headers=tech).json()["id"]
    manager_id = client.get("/api/me", headers=manager).json()["id"]

    # 1. Dispatch leaves status unchanged for created, planned, and sent_for_approval
    a1 = new_asset(client, admin, "Dispatch Created Machine")
    j_created = new_job(client, tech, a1["id"]).json()
    r1 = client.post(f"/api/jobs/{j_created['id']}/assignments", headers=manager, json={"user_id": tech_id, "role_in_job": "lead"})
    assert r1.status_code == 201
    assert r1.json()["status"] == "created"
    assert r1.json()["assigned_to"] == tech_id
    assert r1.json()["assigned_by_id"] == manager_id

    # Start on a not-yet-approved job is refused
    assert client.post(f"/api/jobs/{j_created['id']}/action/start", headers=tech, json={}).status_code == 409

    # Send for approval -> assigner (manager) and creator (tech) cannot approve (403); a different Engineer can (200)
    assert client.post(f"/api/jobs/{j_created['id']}/action/send", headers=tech, json={}).status_code == 200
    assert "approve" not in client.get(f"/api/jobs/{j_created['id']}", headers=manager).json()["actions"]
    r_app_mgr = client.post(f"/api/jobs/{j_created['id']}/action/approve", headers=manager, json={})
    assert r_app_mgr.status_code == 403
    assert "Another authorized approver must approve this work order." in r_app_mgr.json()["detail"]

    assert client.post(f"/api/jobs/{j_created['id']}/action/approve", headers=tech, json={}).status_code == 403
    assert client.post(f"/api/jobs/{j_created['id']}/action/approve", headers=engineer, json={}).status_code == 200

    # Planned stays planned after dispatch
    a2 = new_asset(client, admin, "Dispatch Planned Machine")
    j_planned = new_job(client, tech, a2["id"]).json()
    assert client.post(f"/api/jobs/{j_planned['id']}/action/plan", headers=admin, json={}).json()["status"] == "planned"
    r2 = client.post(f"/api/jobs/{j_planned['id']}/assignments", headers=engineer, json={"user_id": tech_id, "role_in_job": "lead"})
    assert r2.status_code == 201
    assert r2.json()["status"] == "planned"

    # Sent_for_approval stays sent_for_approval after dispatch, and Admin (no exemption) cannot approve own created or assigned WO
    a3 = new_asset(client, admin, "Dispatch Sent & Admin Rule Machine")
    j_admin = new_job(client, admin, a3["id"]).json()
    assert client.post(f"/api/jobs/{j_admin['id']}/action/send", headers=admin, json={}).status_code == 200
    assert "approve" not in client.get(f"/api/jobs/{j_admin['id']}", headers=admin).json()["actions"]
    r_adm_self = client.post(f"/api/jobs/{j_admin['id']}/action/approve", headers=admin, json={})
    assert r_adm_self.status_code == 403
    assert "Another authorized approver must approve this work order." in r_adm_self.json()["detail"]

    r3 = client.post(f"/api/jobs/{j_admin['id']}/assignments", headers=engineer, json={"user_id": tech_id, "role_in_job": "lead"})
    assert r3.status_code == 201
    assert r3.json()["status"] == "sent_for_approval"
    assert client.post(f"/api/jobs/{j_admin['id']}/action/approve", headers=engineer, json={}).status_code == 403
    assert client.post(f"/api/jobs/{j_admin['id']}/action/approve", headers=manager, json={}).status_code == 200

    # Admin also cannot approve a job if Admin performed the assignment (even when created by Tech)
    a4 = new_asset(client, admin, "Admin Assigner Block Machine")
    j_adm_assign = new_job(client, tech, a4["id"]).json()
    assert client.post(f"/api/jobs/{j_adm_assign['id']}/action/send", headers=tech, json={}).status_code == 200
    assert client.post(f"/api/jobs/{j_adm_assign['id']}/assignments", headers=admin, json={"user_id": tech_id, "role_in_job": "lead"}).status_code == 201
    assert "approve" not in client.get(f"/api/jobs/{j_adm_assign['id']}", headers=admin).json()["actions"]
    assert client.post(f"/api/jobs/{j_adm_assign['id']}/action/approve", headers=admin, json={}).status_code == 403
    assert client.post(f"/api/jobs/{j_adm_assign['id']}/action/approve", headers=manager, json={}).status_code == 200

    # 2. Convert with technician gives status created; LOTO start blocked unsigned (400), allowed after sign (200)
    a5 = new_asset(client, admin, "Convert Status & LOTO Machine")
    req = client.post(
        "/api/requests",
        headers=production,
        json={"asset_id": a5["id"], "title": "Press safety switch fault", "category": "electrical", "severity": "critical", "machine_stopped": True},
    )
    assert req.status_code == 201
    conv = client.post(
        f"/api/requests/{req.json()['id']}/convert",
        headers=manager,
        json={"priority": "critical", "assigned_to": tech_id, "loto_required": True},
    )
    assert conv.status_code == 200
    conv_job = conv.json()["job"]
    assert conv_job["status"] == "created"
    assert conv_job["assigned_to"] == tech_id
    assert client.post(f"/api/jobs/{conv_job['id']}/action/start", headers=tech, json={}).status_code == 409

    assert client.post(f"/api/jobs/{conv_job['id']}/action/send", headers=tech, json={}).status_code == 200
    assert client.post(f"/api/jobs/{conv_job['id']}/action/approve", headers=manager, json={}).status_code == 403
    assert client.post(f"/api/jobs/{conv_job['id']}/action/approve", headers=engineer, json={}).status_code == 200

    assert client.post(f"/api/jobs/{conv_job['id']}/action/start", headers=tech, json={}).status_code == 400
    assert client.post(f"/api/jobs/{conv_job['id']}/loto/sign", headers=tech, json={"signature_password": "Tech@123", "signature_meaning": "LOTO isolated"}).status_code == 200
    assert client.post(f"/api/jobs/{conv_job['id']}/action/start", headers=tech, json={}).status_code == 200

    # 3. PUT /api/jobs/{id}/assign also leaves status created/planned unchanged and blocks assigner from approving
    a6 = new_asset(client, admin, "PUT Assign Separation Machine")
    j_put = new_job(client, tech, a6["id"]).json()
    r_put = client.put(f"/api/jobs/{j_put['id']}/assign", headers=manager, json={"assigned_to": tech_id})
    assert r_put.status_code == 200
    assert r_put.json()["status"] == "created"
    assert r_put.json()["assigned_by_id"] == manager_id
    assert client.post(f"/api/jobs/{j_put['id']}/action/send", headers=tech, json={}).status_code == 200
    assert client.post(f"/api/jobs/{j_put['id']}/action/approve", headers=manager, json={}).status_code == 403
    assert client.post(f"/api/jobs/{j_put['id']}/action/approve", headers=engineer, json={}).status_code == 200


def test_returned_parts_excluded_from_all_costs(client, admin):
    """Returned parts contribute 0 across job cost, cost-centre budget, costing summary, KPIs, and breakdown/CSV."""
    import uuid
    from sqlalchemy import select
    from conftest import login
    from app import models as m
    from app.db import SessionLocal
    from app.security import hash_password

    tag = uuid.uuid4().hex[:6].upper()

    # Create an isolated org so costing/KPI totals match exact job math
    org_res = client.post(
        "/api/organizations",
        headers=admin,
        json={"code": f"ORGR-{tag}", "name": f"Returned Parts Org {tag}", "domain": f"ret-{tag.lower()}.local", "tax_id": f"27RET{tag}"},
    )
    assert org_res.status_code in (200, 201), org_res.text
    org_id = org_res.json()["id"]

    with SessionLocal() as db:
        site = m.Site(organization_id=org_id, code=f"SR-{tag}", name=f"Ret Site {tag}", country="India", timezone="Asia/Kolkata")
        db.add(site)
        db.flush()
        loc = m.Location(organization_id=org_id, site_id=site.id, name=f"Ret Bay {tag}")
        db.add(loc)
        cc = m.CostCentre(organization_id=org_id, code=f"CCR-{tag}", name="Return Test CC", budget_annual=10000.0, budget_spent=0.0)
        db.add(cc)
        wh = m.Warehouse(organization_id=org_id, site_id=site.id, code=f"WHR-{tag}", name=f"Ret Store {tag}")
        db.add(wh)
        mgr_u = m.User(
            name=f"Ret Mgr {tag}", full_name=f"Ret Mgr {tag}", username=f"retmgr_{tag}",
            email=f"retmgr_{tag.lower()}@cmms.test", password_hash=hash_password("Pass@12345"),
            role="maintenance_manager", organization_id=org_id, site_id=site.id, status="active", must_reset_password=False,
        )
        tech_u = m.User(
            name=f"Ret Tech {tag}", full_name=f"Ret Tech {tag}", username=f"rettech_{tag}",
            email=f"rettech_{tag.lower()}@cmms.test", password_hash=hash_password("Pass@12345"),
            role="technician", organization_id=org_id, site_id=site.id, status="active", must_reset_password=False,
        )
        db.add_all([mgr_u, tech_u])
        db.flush()
        asset = m.Asset(
            organization_id=org_id, site_id=site.id, code=f"AR-{tag}", name="Return Test Lathe",
            location_id=loc.id, cost_centre_id=cc.id, tier="asset", criticality="B",
        )
        part = m.SparePart(
            organization_id=org_id, sku=f"PR-{tag}", name="Bearing Unit", category="Mechanical",
            unit="pcs", stock=20, min_level=2, max_level=30, unit_cost=100.0,
        )
        db.add_all([asset, part])
        db.flush()
        db.add(m.InventoryStock(organization_id=org_id, warehouse_id=wh.id, part_id=part.id, on_hand=20, reserved_qty=0))
        db.commit()
        aid, pid, wh_id, cc_id, tech_uid = asset.id, part.id, wh.id, cc.id, tech_u.id

    try:
        h_mgr = login(client, f"retmgr_{tag.lower()}@cmms.test", "Pass@12345")
        h_tech = login(client, f"rettech_{tag.lower()}@cmms.test", "Pass@12345")

        # Job 1: 5 part rows of 1 unit @ ₹100 each; return 2 -> only 3 used parts (₹300) count
        j1 = client.post(
            "/api/jobs",
            headers=h_tech,
            json={"type": "repair", "asset_id": aid, "title": "5 parts, 2 returned", "priority": "medium", "cost_centre_id": cc_id, "assigned_to": tech_uid},
        ).json()
        j1_id = j1["id"]
        client.post(f"/api/jobs/{j1_id}/action/send", headers=h_tech, json={})
        client.post(f"/api/jobs/{j1_id}/action/approve", headers=h_mgr, json={})
        client.post(f"/api/jobs/{j1_id}/action/start", headers=h_tech, json={})

        jp_ids = []
        for _ in range(5):
            r_p = client.post(f"/api/jobs/{j1_id}/parts", headers=h_tech, json={"part_id": pid, "qty": 1, "warehouse_id": wh_id})
            assert r_p.status_code == 201
            jp_ids = [x["id"] for x in r_p.json()["parts"]]
        assert client.get(f"/api/jobs/{j1_id}", headers=h_tech).json()["parts_cost"] == 500.0

        for ret_jp_id in jp_ids[:2]:
            assert client.post(f"/api/jobs/{j1_id}/parts/{ret_jp_id}/return", headers=h_tech, json={}).status_code == 200

        j1_after = client.get(f"/api/jobs/{j1_id}", headers=h_tech).json()
        assert j1_after["parts_cost"] == 300.0
        assert j1_after["total_cost"] == 300.0

        for s in client.get(f"/api/jobs/{j1_id}", headers=h_tech).json()["checklists"]:
            if s["is_mandatory"]:
                client.post(f"/api/jobs/{j1_id}/checklists/{s['id']}/toggle", headers=h_tech, json={"completed": True})
        client.put(f"/api/jobs/{j1_id}/work", headers=h_tech, json={"breakdown_reason": "Wear", "action_taken": "Replaced 3", "labour_hours": 1.0, "labour_rate": 50.0})
        r_cls1 = client.post(
            f"/api/jobs/{j1_id}/action/close",
            headers=h_mgr,
            json={"signature_password": "Pass@12345", "signature_meaning": "Closed partial return"},
        )
        assert r_cls1.status_code == 200
        assert r_cls1.json()["parts_cost"] == 300.0
        assert r_cls1.json()["total_cost"] == 350.0  # 300 parts + 50 labour

        # Cost centre budget spent == 350.0 (not 550.0)
        cc_row = next(c for c in client.get("/api/cost-centres", headers=h_mgr).json() if c["id"] == cc_id)
        assert cc_row["budget_spent"] == 350.0

        # Costing summary, EN 13306 KPI, and CSV export reflect 300.0 parts & 350.0 total
        csum = client.get("/api/costing/summary", headers=h_mgr).json()
        assert csum["summary"]["total_parts_cost"] == 300.0
        assert csum["by_asset"][0]["parts_cost"] == 300.0
        assert csum["by_asset"][0]["total_cost"] == 350.0

        kpis = client.get("/api/reports/kpis", headers=h_mgr).json()
        assert kpis["total_cost"] == 350.0
        csv_kpis = client.get("/api/reports/export?report_type=kpis", headers=h_mgr).text
        assert "350.0" in csv_kpis

        bd_row = next(b for b in client.get("/api/breakdowns", headers=h_mgr).json()["items"] if b["id"] == j1_id)
        assert bd_row["parts_cost"] == 300.0
        assert client.get(f"/api/breakdowns/{j1_id}", headers=h_mgr).json()["parts_cost"] == 300.0

        # Job 2: fully returned part costs 0
        j2 = client.post(
            "/api/jobs",
            headers=h_tech,
            json={"type": "repair", "asset_id": aid, "title": "Fully returned part", "priority": "medium", "cost_centre_id": cc_id, "assigned_to": tech_uid},
        ).json()
        j2_id = j2["id"]
        client.post(f"/api/jobs/{j2_id}/action/send", headers=h_tech, json={})
        client.post(f"/api/jobs/{j2_id}/action/approve", headers=h_mgr, json={})
        client.post(f"/api/jobs/{j2_id}/action/start", headers=h_tech, json={})
        rp2 = client.post(f"/api/jobs/{j2_id}/parts", headers=h_tech, json={"part_id": pid, "qty": 4, "warehouse_id": wh_id})
        jp2_id = rp2.json()["parts"][0]["id"]
        assert client.post(f"/api/jobs/{j2_id}/parts/{jp2_id}/return", headers=h_tech, json={}).status_code == 200
        j2_after = client.get(f"/api/jobs/{j2_id}", headers=h_tech).json()
        assert j2_after["parts_cost"] == 0.0
        for s in client.get(f"/api/jobs/{j2_id}", headers=h_tech).json()["checklists"]:
            if s["is_mandatory"]:
                client.post(f"/api/jobs/{j2_id}/checklists/{s['id']}/toggle", headers=h_tech, json={"completed": True})
        client.put(f"/api/jobs/{j2_id}/work", headers=h_tech, json={"breakdown_reason": "False alarm", "action_taken": "No parts"})
        assert client.post(
            f"/api/jobs/{j2_id}/action/close",
            headers=h_mgr,
            json={"signature_password": "Pass@12345", "signature_meaning": "Closed full return"},
        ).status_code == 200

        # Job 3: job without returned parts counts full cost (2 * 100 = 200)
        j3 = client.post(
            "/api/jobs",
            headers=h_tech,
            json={"type": "repair", "asset_id": aid, "title": "Normal used part", "priority": "medium", "cost_centre_id": cc_id, "assigned_to": tech_uid},
        ).json()
        j3_id = j3["id"]
        client.post(f"/api/jobs/{j3_id}/action/send", headers=h_tech, json={})
        client.post(f"/api/jobs/{j3_id}/action/approve", headers=h_mgr, json={})
        client.post(f"/api/jobs/{j3_id}/action/start", headers=h_tech, json={})
        assert client.post(f"/api/jobs/{j3_id}/parts", headers=h_tech, json={"part_id": pid, "qty": 2, "warehouse_id": wh_id}).status_code == 201
        for s in client.get(f"/api/jobs/{j3_id}", headers=h_tech).json()["checklists"]:
            if s["is_mandatory"]:
                client.post(f"/api/jobs/{j3_id}/checklists/{s['id']}/toggle", headers=h_tech, json={"completed": True})
        client.put(f"/api/jobs/{j3_id}/work", headers=h_tech, json={"breakdown_reason": "Worn", "action_taken": "Replaced"})
        assert client.post(
            f"/api/jobs/{j3_id}/action/close",
            headers=h_mgr,
            json={"signature_password": "Pass@12345", "signature_meaning": "Closed normal parts"},
        ).status_code == 200

        # Final totals across all 3 jobs: 300 + 0 + 200 = 500 parts, + 50 labour = 550 total
        assert client.get("/api/costing/summary", headers=h_mgr).json()["summary"]["total_parts_cost"] == 500.0
        assert client.get("/api/reports/kpis", headers=h_mgr).json()["total_cost"] == 550.0
        assert next(c for c in client.get("/api/cost-centres", headers=h_mgr).json() if c["id"] == cc_id)["budget_spent"] == 550.0
    finally:
        with SessionLocal() as db:
            uids = [u_id for (u_id,) in db.execute(select(m.User.id).where(m.User.organization_id == org_id)).all()]
            if uids:
                for tbl in reversed(m.Base.metadata.sorted_tables):
                    if "user_id" in tbl.c and tbl.name != "users":
                        db.execute(tbl.delete().where(tbl.c.user_id.in_(uids)))
            for tbl in reversed(m.Base.metadata.sorted_tables):
                if "organization_id" in tbl.c:
                    db.execute(tbl.delete().where(tbl.c.organization_id == org_id))
                elif tbl.name == "organizations":
                    db.execute(tbl.delete().where(tbl.c.id == org_id))
            db.commit()




