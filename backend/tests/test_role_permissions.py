"""Tests for RBAC read-access gating and procurement state machine / separation of duties."""
import uuid

from sqlalchemy import select

from conftest import login
from app import models as m
from app.db import SessionLocal
from app.main import ensure_builtin_roles
from app.security import hash_password


DEMO_CREDS = {
    "admin": ("superadmin@cmms.test", "SuperAdmin@123"),
    "plant_head": ("planthead@cmms.test", "PlantHead@123"),
    "maintenance_manager": ("manager@cmms.test", "Manager@123"),
    "maintenance_engineer": ("engineer@cmms.test", "Engineer@123"),
    "technician": ("tech@cmms.test", "Tech@123"),
    "store_manager": ("store@cmms.test", "Store@123"),
    "production_manager": ("production@cmms.test", "Prod@123"),
    "purchase_manager": ("purchase@cmms.test", "Purchase@123"),
    "quality_manager": ("quality@cmms.test", "Quality@123"),
    "auditor": ("auditor@cmms.test", "Audit@123"),
}


def test_procurement_separation_of_duties_and_atomic_receive(client):
    admin = login(client, *DEMO_CREDS["admin"])
    store = login(client, *DEMO_CREDS["store_manager"])
    purchase = login(client, *DEMO_CREDS["purchase_manager"])

    # Create a dedicated spare part so stock assertions are isolated
    sku = f"SKU-SOD-{uuid.uuid4().hex[:6].upper()}"
    part = client.post(
        "/api/parts",
        headers=store,
        json={"sku": sku, "name": "SOD Test Bearing", "stock": 3, "min_level": 2, "unit_cost": 50.0},
    ).json()
    part_id = part["id"]

    # Purchase requests must reject non-whole-number, boolean, empty, null, zero, or negative quantities
    for bad_qty in (1.5, "1.5", True, False, "abc", "", None, 0, -1, -5):
        bad_pr = client.post("/api/procurement/requests", headers=store, json={"part_id": part_id, "qty": bad_qty})
        assert bad_pr.status_code == 422, f"Expected 422 for qty={bad_qty!r}, got {bad_pr.status_code}: {bad_pr.text}"
        assert bad_pr.json().get("detail") == "Quantity must be a whole number of at least 1"

    # Whole-number string ("2") is accepted cleanly
    str_pr = client.post("/api/procurement/requests", headers=store, json={"part_id": part_id, "qty": "2"})
    assert str_pr.status_code == 201, str_pr.text
    client.post(f"/api/procurement/requests/{str_pr.json()['id']}/action/reject", headers=purchase, json={})

    # Store manager creates PR for qty=5
    pr_res = client.post("/api/procurement/requests", headers=store, json={"part_id": part_id, "qty": 5})
    assert pr_res.status_code == 201, pr_res.text
    pr_id = pr_res.json()["id"]

    # Store manager cannot approve, reject, or order their own PR
    assert client.post(f"/api/procurement/requests/{pr_id}/action/approve", headers=store, json={}).status_code == 403
    assert client.post(f"/api/procurement/requests/{pr_id}/action/reject", headers=store, json={}).status_code == 403
    assert client.post(f"/api/procurement/requests/{pr_id}/action/order", headers=store, json={}).status_code == 403

    # Unknown action -> 422; order/receive from requested -> 409
    assert client.post(f"/api/procurement/requests/{pr_id}/action/bogus", headers=purchase, json={}).status_code == 422
    assert client.post(f"/api/procurement/requests/{pr_id}/action/order", headers=purchase, json={}).status_code == 409
    assert client.post(f"/api/procurement/requests/{pr_id}/action/receive", headers=store, json={}).status_code == 409

    # Purchase manager approves then orders
    app_res = client.post(f"/api/procurement/requests/{pr_id}/action/approve", headers=purchase, json={})
    assert app_res.status_code == 200, app_res.text
    assert app_res.json()["status"] == "approved"

    # Cannot approve again once approved; store cannot receive before ordered
    assert client.post(f"/api/procurement/requests/{pr_id}/action/approve", headers=purchase, json={}).status_code == 409
    assert client.post(f"/api/procurement/requests/{pr_id}/action/receive", headers=store, json={}).status_code == 409

    ord_res = client.post(f"/api/procurement/requests/{pr_id}/action/order", headers=purchase, json={})
    assert ord_res.status_code == 200, ord_res.text
    assert ord_res.json()["status"] == "ordered"

    # Purchase manager cannot receive (only store/admin with procurement.receive)
    assert client.post(f"/api/procurement/requests/{pr_id}/action/receive", headers=purchase, json={}).status_code == 403

    # Store manager receives once -> stock goes 3 -> 8; second receive -> 409 and stock stays 8
    rec1 = client.post(f"/api/procurement/requests/{pr_id}/action/receive", headers=store, json={})
    assert rec1.status_code == 200, rec1.text
    assert rec1.json()["status"] == "received"

    rec2 = client.post(f"/api/procurement/requests/{pr_id}/action/receive", headers=store, json={})
    assert rec2.status_code == 409, rec2.text

    # Approve / order / reject after received -> 409
    assert client.post(f"/api/procurement/requests/{pr_id}/action/approve", headers=purchase, json={}).status_code == 409
    assert client.post(f"/api/procurement/requests/{pr_id}/action/order", headers=purchase, json={}).status_code == 409
    assert client.post(f"/api/procurement/requests/{pr_id}/action/reject", headers=purchase, json={}).status_code == 409

    parts_now = [p for p in client.get("/api/parts", headers=store).json() if p["id"] == part_id]
    assert len(parts_now) == 1
    assert parts_now[0]["stock"] == 8

    # Audit log recorded approve_pr, order_pr, receive_pr
    audits = client.get("/api/audit?entity=purchase_request&limit=50", headers=admin).json()
    pr_actions = {a["action"] for a in audits if a["entity_id"] == pr_id}
    assert {"approve_pr", "order_pr", "receive_pr"}.issubset(pr_actions)

    # Custom role combining create + approve cannot self-approve own PR; admin CAN self-approve
    role_name = f"pr_combo_{uuid.uuid4().hex[:6]}"
    combo_email = f"{role_name}@cmms.test"
    with SessionLocal() as db:
        db.add(
            m.CustomRole(
                name=role_name,
                display_name="PR Combo",
                privileges=["procurement.view", "procurement.manage", "procurement.approve", "procurement.receive"],
                created_by="test",
            )
        )
        db.add(
            m.User(
                name="Combo Buyer",
                full_name="Combo Buyer",
                username=role_name,
                email=combo_email,
                password_hash=hash_password("ComboPass@123"),
                role=role_name,
                organization_id=1,
                site_id=1,
                status="active",
            )
        )
        db.commit()

    combo_hdrs = login(client, combo_email, "ComboPass@123")
    self_pr = client.post("/api/procurement/requests", headers=combo_hdrs, json={"part_id": part_id, "qty": 2})
    assert self_pr.status_code == 201
    self_pr_id = self_pr.json()["id"]
    assert client.post(f"/api/procurement/requests/{self_pr_id}/action/approve", headers=combo_hdrs, json={}).status_code == 403
    assert client.post(f"/api/procurement/requests/{self_pr_id}/action/reject", headers=combo_hdrs, json={}).status_code == 403

    # Admin can approve and reject PRs (even admin-created)
    adm_pr = client.post("/api/procurement/requests", headers=admin, json={"part_id": part_id, "qty": 1}).json()
    assert client.post(f"/api/procurement/requests/{adm_pr['id']}/action/approve", headers=admin, json={}).status_code == 200

    rej_pr = client.post("/api/procurement/requests", headers=store, json={"part_id": part_id, "qty": 1}).json()
    rej_res = client.post(
        f"/api/procurement/requests/{rej_pr['id']}/action/reject",
        headers=purchase,
        json={"reason": "Use approved alternate vendor"},
    )
    assert rej_res.status_code == 200
    store_prs = client.get("/api/procurement/requests", headers=store).json()
    store_rej = next(r for r in store_prs if r["id"] == rej_pr["id"])
    assert store_rej["status"] == "rejected"
    assert store_rej["rejection_reason"] == "Use approved alternate vendor"
    assert store_rej["approved_by"]
    assert client.post(f"/api/procurement/requests/{rej_pr['id']}/action/order", headers=purchase, json={}).status_code == 409


def test_role_read_access_matrix_across_all_10_roles(client):
    tokens = {role: login(client, email, pw) for role, (email, pw) in DEMO_CREDS.items()}

    # Ensure at least one calibration exists for /api/calibrations/{id} check
    cals = client.get("/api/calibrations", headers=tokens["admin"]).json()
    cal_id = cals[0]["id"] if cals else None

    expected_allowed = {
        "/api/costing/summary": {"admin", "plant_head", "maintenance_manager", "quality_manager", "auditor"},
        "/api/contracts": {"admin", "plant_head", "maintenance_manager", "purchase_manager", "quality_manager", "auditor"},
        "/api/calibrations": {"admin", "plant_head", "maintenance_manager", "maintenance_engineer", "quality_manager"},
        "/api/procurement/requests": {"admin", "store_manager", "purchase_manager"},
        "/api/condition/readings": {"admin", "maintenance_manager", "maintenance_engineer", "technician", "quality_manager"},
    }
    if cal_id is not None:
        expected_allowed[f"/api/calibrations/{cal_id}"] = expected_allowed["/api/calibrations"]

    for endpoint, allowed_roles in expected_allowed.items():
        for role, hdrs in tokens.items():
            res = client.get(endpoint, headers=hdrs)
            if role in allowed_roles:
                assert res.status_code == 200, f"{role} expected 200 on {endpoint}, got {res.status_code}: {res.text}"
            else:
                assert res.status_code == 403, f"{role} expected 403 on {endpoint}, got {res.status_code}"

    # /api/users returns full profile fields only for user.view (*), minimal list for everyone else
    full_user_roles = {"admin", "maintenance_manager"}
    for role, hdrs in tokens.items():
        res = client.get("/api/users", headers=hdrs)
        assert res.status_code == 200, f"{role} expected 200 on /api/users"
        rows = res.json()
        assert len(rows) > 0
        sample = rows[0]
        assert {"id", "name", "role"}.issubset(sample.keys())
        if role in full_user_roles:
            assert "email" in sample
            assert "contractor_company" in sample
        else:
            assert "email" not in sample
            assert "contractor_company" not in sample
            assert "phone" not in sample

    # /api/security-settings returns full admin policy only to admin; minimal settings to others
    for role, hdrs in tokens.items():
        res = client.get("/api/security-settings", headers=hdrs)
        assert res.status_code == 200
        data = res.json()
        assert "session_timeout_minutes" in data
        assert "password_expiry_days" in data
        if role == "admin":
            assert {"max_login_attempts", "lockout_minutes", "require_part11_esig", "updated_by"}.issubset(data.keys())
        else:
            for hidden in ("max_login_attempts", "lockout_minutes", "require_part11_esig", "updated_by", "updated_at"):
                assert hidden not in data


def test_ensure_builtin_roles_syncs_defaults_without_overwriting_custom_roles(client):
    custom_name = f"custom_keep_{uuid.uuid4().hex[:6]}"
    with SessionLocal() as db:
        store_role = db.scalar(select(m.CustomRole).where(m.CustomRole.name == "store_manager"))
        plant_role = db.scalar(select(m.CustomRole).where(m.CustomRole.name == "plant_head"))
        assert store_role is not None and plant_role is not None

        # Simulate legacy DB state before migration/sync
        store_role.privileges = [p for p in (store_role.privileges or []) if p != "procurement.receive"]
        plant_role.privileges = [p for p in (plant_role.privileges or []) if p != "contract.view"]
        db.add(m.CustomRole(name=custom_name, display_name="Custom Keep", privileges=["asset.view"], created_by="test"))
        db.commit()

        ensure_builtin_roles(db)

        db.refresh(store_role)
        db.refresh(plant_role)
        custom_role = db.scalar(select(m.CustomRole).where(m.CustomRole.name == custom_name))
        assert "procurement.receive" in (store_role.privileges or [])
        assert "contract.view" in (plant_role.privileges or [])
        assert custom_role is not None
        assert custom_role.privileges == ["asset.view"]
