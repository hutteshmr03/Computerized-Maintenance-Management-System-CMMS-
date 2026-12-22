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
    job = new_job(client, tech, a["id"], estimated_cost=1000).json()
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
    a2 = new_asset(client, admin, "Kanban Closed Asset")
    j2 = new_job(client, tech, a2["id"]).json()
    client.post(f"/api/jobs/{j2['id']}/action/send", headers=tech, json={})
    client.post(f"/api/jobs/{j2['id']}/action/approve", headers=manager, json={})
    client.post(f"/api/jobs/{j2['id']}/action/start", headers=tech, json={})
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
    a = new_asset(client, admin, "LOTO Perm Machine")
    j = client.post(
        "/api/jobs",
        headers=engineer,
        json={"type": "repair", "asset_id": a["id"], "title": "LOTO Valve Isolation", "priority": "high", "loto_required": True},
    ).json()
    jid = j["id"]
    client.post(f"/api/jobs/{jid}/action/send", headers=engineer, json={})
    client.post(f"/api/jobs/{jid}/action/approve", headers=manager, json={})

    assert client.post(f"/api/jobs/{jid}/loto/sign", headers=production, json={"signature_password": "Prod@123", "signature_meaning": "Unauthorized"}).status_code == 403
    assert client.post(f"/api/jobs/{jid}/action/start", headers=tech, json={}).status_code == 400
    assert client.post(f"/api/jobs/{jid}/loto/sign", headers=tech, json={"signature_password": "Tech@123", "signature_meaning": "Zero energy verified"}).status_code == 200
    assert client.post(f"/api/jobs/{jid}/action/start", headers=tech, json={}).status_code == 200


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



