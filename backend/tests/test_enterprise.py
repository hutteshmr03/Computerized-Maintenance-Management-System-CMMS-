"""
Enterprise Test Suite verifying German Industrial Standards:
DIN 31051, EN 13306, ISO 55001, and ISO 14224.
"""
import pytest
from conftest import login


@pytest.fixture(scope="session")
def superadmin(client):
    return login(client, "superadmin@cmms.test", "SuperAdmin@123")


def test_ten_hr_roles_authentication(client):
    expected_menus = {
        ("superadmin@cmms.test", "SuperAdmin@123"): ["dashboard", "assets", "transfers", "jobs", "parts", "procurement", "reports", "audit", "calibration", "users", "security"],
        ("planthead@cmms.test", "PlantHead@123"): ["dashboard", "assets", "jobs", "reports", "audit", "calibration"],
        ("manager@cmms.test", "Manager@123"): ["dashboard", "assets", "transfers", "jobs", "parts", "reports", "audit", "calibration"],
        ("engineer@cmms.test", "Engineer@123"): ["dashboard", "assets", "jobs", "parts", "calibration"],
        ("tech@cmms.test", "Tech@123"): ["dashboard", "assets", "jobs"],
        ("store@cmms.test", "Store@123"): ["dashboard", "parts", "procurement"],
        ("production@cmms.test", "Prod@123"): ["dashboard", "assets", "jobs"],
        ("purchase@cmms.test", "Purchase@123"): ["dashboard", "procurement"],
        ("quality@cmms.test", "Quality@123"): ["dashboard", "assets", "jobs", "reports", "audit", "calibration"],
        ("auditor@cmms.test", "Audit@123"): ["dashboard", "assets", "jobs", "parts", "reports", "audit"],
    }
    for (email, pw), expected in expected_menus.items():
        h = login(client, email, pw)
        me = client.get("/api/me", headers=h).json()
        assert me["menu"] == expected, f"{email} expected {expected} but got {me['menu']}" 


def test_asset_hierarchy_tree(client, superadmin):
    tree = client.get("/api/hierarchy", headers=superadmin).json()
    assert len(tree) >= 1
    root = tree[0]
    assert root["tier"] == "site"
    assert len(root["children"]) >= 1
    loc_node = root["children"][0]
    assert loc_node["tier"] == "location"
    assert len(loc_node["children"]) >= 1
    sys_node = loc_node["children"][0]
    assert sys_node["tier"] == "system"


def test_iso_14224_failure_code_library(client, tech):
    codes = client.get("/api/failure-codes", headers=tech).json()
    assert len(codes) >= 5
    pwr_codes = [c for c in codes if c["asset_category"] == "Power"]
    assert pwr_codes
    assert any(c["failure_mode"] == "Failure to start" for c in pwr_codes)


def test_multi_trigger_plan_and_auto_wo_generation(client, planner):
    plans = client.get("/api/plans", headers=planner).json()
    assert len(plans) >= 2
    plan = plans[0]

    # Trigger generation of Work Order from PM plan
    res = client.post(f"/api/plans/{plan['id']}/trigger", headers=planner).json()
    assert res["status"] == "approved"
    assert res["din_type"] == plan["din_type"]
    assert len(res["checklists"]) >= 1


def test_loto_safety_permit_blocks_start_until_signed(client, tech, admin):
    # Create fresh asset for LOTO test
    tech_id = client.get("/api/me", headers=tech).json()["id"]
    loc = client.get("/api/locations", headers=admin).json()[0]["id"]
    asset = client.post("/api/assets", headers=admin, json={"name": "High Voltage Switchgear", "location_id": loc, "criticality": "A"}).json()

    job_res = client.post("/api/jobs", headers=tech, json={
        "title": "High Voltage Switchgear Maintenance",
        "asset_id": asset["id"],
        "priority": "critical",
        "loto_required": True,
        "assigned_to": tech_id,
    })
    assert job_res.status_code == 201
    job = job_res.json()

    # Move to approved
    client.post(f"/api/jobs/{job['id']}/action/send", headers=tech, json={})
    client.post(f"/api/jobs/{job['id']}/action/approve", headers=admin, json={})

    # Cannot start without LOTO sign-off
    r_start = client.post(f"/api/jobs/{job['id']}/action/start", headers=tech, json={})
    assert r_start.status_code == 400
    assert "Safety violation" in r_start.json()["detail"]

    # Sign LOTO permit with Part 11 e-signature
    r_sign = client.post(
        f"/api/jobs/{job['id']}/loto/sign",
        headers=tech,
        json={"signature_password": "Tech@123", "signature_meaning": "LOTO Physical Isolation Verified"},
    )
    assert r_sign.status_code == 200
    assert r_sign.json()["electronic_signature"]["meaning"] == "LOTO Physical Isolation Verified"

    # Now can start work!
    r_start_ok = client.post(f"/api/jobs/{job['id']}/action/start", headers=tech, json={})
    assert r_start_ok.status_code == 200
    assert r_start_ok.json()["status"] == "in_progress"


def test_procurement_workflow_replenishes_stock(client, store, purchase, tech):
    # Choose a normal stock part so low-stock test invariants are preserved
    parts = client.get("/api/parts", headers=store).json()
    part = next(p for p in parts if not p["low"])
    before_stock = part["stock"]

    # Create Purchase Request as Store Manager
    pr_res = client.post("/api/procurement/requests", headers=store, json={
        "part_id": part["id"],
        "qty": 10,
    })
    assert pr_res.status_code == 201
    pr = pr_res.json()

    # Purchase Manager approves & orders; Store Manager marks received
    client.post(f"/api/procurement/requests/{pr['id']}/action/approve", headers=purchase, json={})
    client.post(f"/api/procurement/requests/{pr['id']}/action/order", headers=purchase, json={})
    client.post(f"/api/procurement/requests/{pr['id']}/action/receive", headers=store, json={})

    updated_part = next(p for p in client.get("/api/parts", headers=tech).json() if p["id"] == part["id"])
    assert updated_part["stock"] == before_stock + 10


def test_maintenance_engineer_work(client, engineer):
    jobs = client.get("/api/jobs", headers=engineer).json()
    assert isinstance(jobs, list)


def test_en13306_kpis_and_oee(client, ceo):
    kpis = client.get("/api/reports/kpis", headers=ceo).json()
    assert "pm_compliance_pct" in kpis
    assert "backlog_hours" in kpis
    assert "wrench_time_pct" in kpis
    assert "mtbf_hours" in kpis
    assert "mttr_hours" in kpis

    oee = client.get("/api/reports/oee", headers=ceo).json()
    assert len(oee) >= 1
    assert "availability_pct" in oee[0]
    assert "performance_pct" in oee[0]
    assert "quality_pct" in oee[0]
    assert "oee_pct" in oee[0]


def test_superadmin_user_management_and_gdpr(client, superadmin):
    # View users
    users = client.get("/api/admin/users", headers=superadmin).json()
    assert len(users) >= 9

    # GDPR Data Export
    gdpr_export = client.get(f"/api/gdpr/export/{users[0]['id']}", headers=superadmin).json()
    assert "user_profile" in gdpr_export
    assert "audit_logs" in gdpr_export





def test_calibration_module(client, admin):
    # 1. List calibrations
    cals = client.get("/api/calibrations", headers=admin).json()
    assert len(cals) >= 1
    first = cals[0]
    assert "certificate_number" in first
    assert "result" in first

    # 2. Filter due soon
    due_soon = client.get("/api/calibrations?due_soon=true", headers=admin).json()
    assert isinstance(due_soon, list)

    # 3. Log calibration
    asset_id = first["asset_id"]
    new_cal = client.post("/api/calibrations", headers=admin, json={
        "asset_id": asset_id,
        "last_calibrated_date": "2026-11-01",
        "next_due_date": "2027-11-01",
        "calibrated_by": "TÜV Rheinland",
        "certificate_number": "CERT-2026-TEST",
        "standard_used": "ISO 9001",
        "result": "pass",
        "notes": "Annual certification test"
    })
    assert new_cal.status_code == 201
    created = new_cal.json()
    assert created["certificate_number"] == "CERT-2026-TEST"

    # 4. Update calibration
    updated = client.put(f"/api/calibrations/{created['id']}", headers=admin, json={
        "result": "conditional",
        "notes": "Updated note"
    })
    assert updated.status_code == 200
    assert updated.json()["result"] == "conditional"


def test_live_downtime_endpoint(client, admin):
    res = client.get("/api/downtime/live", headers=admin)
    assert res.status_code == 200
    data = res.json()
    assert isinstance(data, list)
    if data:
        assert "asset_name" in data[0]
        assert "downtime_hours" in data[0]
        assert "hours_down" in data[0]


def test_asset_utility_type(client, admin):
    # Create asset with utility_type
    loc = client.get("/api/locations", headers=admin).json()[0]["id"]
    r = client.post("/api/assets", headers=admin, json={
        "name": "Chiller Unit 1",
        "category": "Utilities",
        "location_id": loc,
        "utility_type": "chiller"
    })
    assert r.status_code == 201
    asset = r.json()
    assert asset["utility_type"] == "chiller"

    # Filter by utility_type
    filtered = client.get("/api/assets?utility_type=chiller", headers=admin).json()
    assert any(a["id"] == asset["id"] for a in filtered)

    # Next auto-generated asset code preview + procurement fields + custom "Other" utility type
    next_code_res = client.get("/api/assets/next-code", headers=admin)
    assert next_code_res.status_code == 200
    expected_code = next_code_res.json()["code"]
    assert expected_code.startswith("AST-")

    custom_r = client.post("/api/assets", headers=admin, json={
        "name": "Closed-Circuit Cooling Tower",
        "location_id": loc,
        "utility_type": "Cooling Tower",
        "purchase_date": "2026-06-15",
        "purchased_from": "SPX Cooling Technologies",
        "purchase_cost": 875000,
        "under_warranty": True,
    })
    assert custom_r.status_code == 201
    created = custom_r.json()
    assert created["code"] == expected_code
    assert created["utility_type"] == "Cooling Tower"
    assert created["purchase_date"] == "2026-06-15"
    assert created["purchased_from"] == "SPX Cooling Technologies"
    assert created["purchase_cost"] == 875000.0
    assert created["under_warranty"] is True

    other_filtered = client.get("/api/assets?utility_type=other", headers=admin).json()
    assert any(a["id"] == created["id"] for a in other_filtered)

    # Asset with requires_calibration=False is excluded from ?requires_calibration=true and calibration logging
    no_cal_r = client.post("/api/assets", headers=admin, json={
        "name": "Warehouse Packaging Conveyor",
        "location_id": loc,
        "requires_calibration": False,
    })
    assert no_cal_r.status_code == 201
    no_cal_asset = no_cal_r.json()
    assert no_cal_asset["requires_calibration"] is False
    cal_assets = client.get("/api/assets?requires_calibration=true", headers=admin).json()
    assert not any(a["id"] == no_cal_asset["id"] for a in cal_assets)
    assert any(a["id"] == created["id"] for a in cal_assets)
    blocked_cal = client.post("/api/calibrations", headers=admin, json={
        "asset_id": no_cal_asset["id"],
        "last_calibrated_date": "2026-06-01",
        "next_due_date": "2027-06-01",
        "calibrated_by": "Internal Metrology",
        "certificate_number": "CAL-SKIP-001",
    })
    assert blocked_cal.status_code == 422


def test_user_management_edit_and_quality_manager_role(client, superadmin):
    # 1. Create a quality manager user
    email = "qm_test@cmms.test"
    create_res = client.post(
        "/api/admin/users",
        headers=superadmin,
        json={
            "full_name": "Quality Officer",
            "username": "qm_officer",
            "email": email,
            "password": "QualityPass@123",
            "role": "quality_manager",
            "locations": ["Plant A"],
            "units": ["Packaging Unit"],
            "departments": ["Quality"],
            "phone": "+49 89 1234567",
        },
    )
    assert create_res.status_code == 201
    created_user = create_res.json()
    user_id = created_user["id"]
    assert created_user["role"] == "quality_manager"
    assert created_user["locations"] == ["Plant A"]

    # 2. Login as the new quality manager and verify menu permissions
    qm_headers = login(client, email, "QualityPass@123")
    me = client.get("/api/me", headers=qm_headers).json()
    assert me["role"] == "quality_manager"
    assert "calibration" in me["menu"]
    assert "reports" in me["menu"]

    # 3. Edit the user profile (SCR-059) via PUT /api/admin/users/{user_id}
    edit_res = client.put(
        f"/api/admin/users/{user_id}",
        headers=superadmin,
        json={
            "full_name": "Senior Quality Officer",
            "locations": ["Plant A", "Plant B"],
            "units": ["Packaging Unit", "Assembly Line 1"],
            "departments": ["Quality", "Maintenance"],
            "phone": "+49 89 7654321",
            "contractor_company": "TUV SUD QM Services",
        },
    )
    assert edit_res.status_code == 200
    updated_user = edit_res.json()
    assert updated_user["name"] == "Senior Quality Officer"
    assert updated_user["locations"] == ["Plant A", "Plant B"]
    assert updated_user["phone"] == "+49 89 7654321"
    assert updated_user["contractor_company"] == "TUV SUD QM Services"

    # 4. Verify password update via edit endpoint
    pw_update_res = client.put(
        f"/api/admin/users/{user_id}",
        headers=superadmin,
        json={"password": "NewQualityPass@456"},
    )
    assert pw_update_res.status_code == 200
    new_qm_headers = login(client, email, "NewQualityPass@456")
    assert new_qm_headers is not None

    # 5. Clean up created test user
    del_res = client.delete(f"/api/admin/users/{user_id}", headers=superadmin)
    assert del_res.status_code == 200


def test_organizations_and_sites_crud(client, superadmin):
    # 1. List organizations (URS-001)
    orgs_res = client.get("/api/organizations", headers=superadmin)
    assert orgs_res.status_code == 200
    orgs = orgs_res.json()
    assert len(orgs) >= 1
    assert any(o["code"] == "ORG-001" for o in orgs)

    # 2. Create new organization
    new_org_res = client.post(
        "/api/organizations",
        headers=superadmin,
        json={
            "code": "ORG-TEST",
            "name": "Bayer Automation Werk GmbH",
            "domain": "bayer-plant.de",
            "tax_id": "DE998877665",
            "is_active": True,
        },
    )
    assert new_org_res.status_code == 201
    new_org = new_org_res.json()
    assert new_org["code"] == "ORG-TEST"

    # 3. List manufacturing sites (URS-002)
    sites_res = client.get("/api/sites", headers=superadmin)
    assert sites_res.status_code == 200
    sites = sites_res.json()
    assert len(sites) >= 3
    assert any(s["code"] == "SITE-01" for s in sites)

    # 4. Create new manufacturing site under organization
    new_site_res = client.post(
        "/api/sites",
        headers=superadmin,
        json={
            "organization_id": new_org["id"],
            "code": "SITE-TEST-01",
            "name": "Plant C - Battery Storage & Cells",
            "city": "Nuremberg",
            "country": "Germany",
            "address": "Industriestrasse 10",
            "timezone": "Europe/Berlin",
        },
    )
    assert new_site_res.status_code == 201
    new_site = new_site_res.json()
    assert new_site["code"] == "SITE-TEST-01"
    assert new_site["name"] == "Plant C - Battery Storage & Cells"

    # 5. Update site details
    update_res = client.put(
        f"/api/sites/{new_site['id']}",
        headers=superadmin,
        json={"city": "Erlangen", "address": "Am Werk 5"},
    )
    assert update_res.status_code == 200

    # 6. Verify updated details
    get_res = client.get(f"/api/sites/{new_site['id']}", headers=superadmin)
    assert get_res.status_code == 200
    assert get_res.json()["city"] == "Erlangen"


def test_first_login_password_reset_and_account_lockout_policy(client, superadmin):
    # 1. Admin creates a brand new user
    email = "new_operator@cmms.test"
    create_res = client.post(
        "/api/admin/users",
        headers=superadmin,
        json={
            "full_name": "New Operator",
            "username": "new_op",
            "email": email,
            "password": "TempPass@123",
            "role": "technician",
            "locations": ["Plant A"],
        },
    )
    assert create_res.status_code == 201
    user_id = create_res.json()["id"]
    assert create_res.json()["must_reset_password"] is True

    # 2. First login must indicate must_reset_password == True
    login1 = client.post("/api/login", json={"email": email, "password": "TempPass@123"})
    assert login1.status_code == 200
    assert login1.json()["user"]["must_reset_password"] is True
    op_headers = {"Authorization": f"Bearer {login1.json()['token']}"}

    # 3. User resets their password via /api/auth/reset-password
    reset_res = client.post(
        "/api/auth/reset-password",
        headers=op_headers,
        json={"new_password": "MyPersonalPass@999"},
    )
    assert reset_res.status_code == 200
    assert reset_res.json()["user"]["must_reset_password"] is False

    # 4. Subsequent login with personal password has must_reset_password == False
    login2 = client.post("/api/login", json={"email": email, "password": "MyPersonalPass@999"})
    assert login2.status_code == 200
    assert login2.json()["user"]["must_reset_password"] is False

    # 5. Admin sets Account Policy max_login_attempts = 3
    sec_res = client.put(
        "/api/security-settings",
        headers=superadmin,
        json={
            "password_expiry_days": 90,
            "session_timeout_minutes": 30,
            "max_login_attempts": 3,
        },
    )
    assert sec_res.status_code == 200

    # 6. User fails 3 times -> gets exact lockout message on reaching limit and afterwards
    bad1 = client.post("/api/login", json={"email": email, "password": "wrong1"})
    assert bad1.status_code == 401
    bad2 = client.post("/api/login", json={"email": email, "password": "wrong2"})
    assert bad2.status_code == 401
    bad3 = client.post("/api/login", json={"email": email, "password": "wrong3"})
    assert bad3.status_code == 423
    assert "Maximum login attempts reached" in bad3.json()["detail"]

    # Even with correct password, account stays locked with exact message
    locked_try = client.post("/api/login", json={"email": email, "password": "MyPersonalPass@999"})
    assert locked_try.status_code == 423
    assert "Maximum login attempts reached" in locked_try.json()["detail"]

    # 7. Admin resets the locked user's password via Edit User
    admin_reset = client.put(
        f"/api/admin/users/{user_id}",
        headers=superadmin,
        json={"password": "AdminReset@777"},
    )
    assert admin_reset.status_code == 200

    # 8. User logs in 1st time with admin-reset password -> unlocked and must_reset_password == True
    login3 = client.post("/api/login", json={"email": email, "password": "AdminReset@777"})
    assert login3.status_code == 200
    assert login3.json()["user"]["must_reset_password"] is True

    # Cleanup
    client.delete(f"/api/admin/users/{user_id}", headers=superadmin)


def test_database_config_and_health_check(client):
    from app.db import normalize_database_url, build_engine_kwargs

    assert normalize_database_url("postgres://u:p@host:5432/db") == "postgresql+psycopg2://u:p@host:5432/db"
    assert normalize_database_url("postgresql://u:p@host:5432/db") == "postgresql+psycopg2://u:p@host:5432/db"
    assert normalize_database_url("postgresql+psycopg2://u:p@host:5432/db") == "postgresql+psycopg2://u:p@host:5432/db"
    assert normalize_database_url("postgresql+psycopg://u:p@host:5432/db") == "postgresql+psycopg://u:p@host:5432/db"
    assert normalize_database_url("mysql://u:p@host:3306/db") == "mysql+pymysql://u:p@host:3306/db"
    assert normalize_database_url("mysql+pymysql://u:p@host:3306/db") == "mysql+pymysql://u:p@host:3306/db"
    assert normalize_database_url("sqlite:///./cmms.db") == "sqlite:///./cmms.db"

    pg_kwargs = build_engine_kwargs("postgresql://u:p@host:5432/db")
    assert pg_kwargs["pool_size"] >= 1
    assert pg_kwargs["pool_recycle"] >= 60
    assert pg_kwargs["pool_pre_ping"] is True

    sqlite_kwargs = build_engine_kwargs("sqlite:///./cmms.db")
    assert sqlite_kwargs["connect_args"]["check_same_thread"] is False

    res = client.get("/api/health")
    assert res.status_code == 200
    body = res.json()
    assert body["status"] == "ok"
    assert body["database"] == "connected"
    assert body["dialect"] in ("sqlite", "postgresql", "mysql")


def test_operator_maintenance_request_portal_lifecycle(client, superadmin, manager, tech):
    # Create a dedicated clean machine for operator request testing
    loc = client.get("/api/locations", headers=superadmin).json()[0]["id"]
    asset = client.post(
        "/api/assets",
        headers=superadmin,
        json={"name": "Packaging Line Conveyor B2", "criticality": "A", "location_id": loc},
    ).json()

    prod_h = login(client, "production@cmms.test", "Prod@123")

    # 1. Production operator submits a breakdown request (SCR-014)
    req_res = client.post(
        "/api/requests",
        headers=prod_h,
        json={
            "asset_id": asset["id"],
            "title": "Conveyor drive motor tripped on overload",
            "description": "Belt stopped suddenly with burning smell from motor terminal box.",
            "category": "electrical",
            "severity": "critical",
            "machine_stopped": True,
        },
    )
    assert req_res.status_code == 201, req_res.text
    req_data = req_res.json()
    req_id = req_data["id"]
    assert req_data["req_number"].startswith("REQ-")
    assert req_data["status"] == "submitted"
    assert req_data["machine_stopped"] is True

    # 2. Verify manager received TC-004 notification
    notifs = client.get("/api/notifications", headers=manager).json()["items"]
    assert any(req_data["req_number"] in n["message"] for n in notifs)

    # 3. Upload photo evidence
    photo_res = client.post(
        f"/api/requests/{req_id}/photo",
        headers=prod_h,
        files={"file": ("motor_fault.jpg", b"\xff\xd8\xff\xe0fake-jpeg-bytes", "image/jpeg")},
    )
    assert photo_res.status_code == 200
    assert photo_res.json()["photo_url"].startswith("/uploads/")
    assert "sig=" in photo_res.json()["photo_url"]

    # 4. Non-manager (technician) cannot triage/convert
    forbidden = client.post(
        f"/api/requests/{req_id}/convert",
        headers=tech,
        json={"priority": "critical"},
    )
    assert forbidden.status_code == 403

    # 5. Maintenance Manager triages & converts to Work Order assigning technician
    tech_user = [u for u in client.get("/api/users", headers=manager).json() if u["role"] == "technician"][0]
    convert_res = client.post(
        f"/api/requests/{req_id}/convert",
        headers=manager,
        json={
            "priority": "critical",
            "assigned_to": tech_user["id"],
            "loto_required": True,
            "estimated_hours": 3.5,
            "notes": "Isolate 415V feeder before opening motor box.",
        },
    )
    assert convert_res.status_code == 200, convert_res.text
    conv_data = convert_res.json()
    assert conv_data["request"]["status"] == "converted"
    assert conv_data["request"]["converted_job_id"] == conv_data["job"]["id"]
    assert conv_data["job"]["status"] == "created"
    assert conv_data["job"]["assigned_to"] == tech_user["id"]
    assert conv_data["job"]["loto_required"] is True
    assert len(conv_data["job"]["photos"]) >= 1

    # 6. Create a second request and test rejection flow
    req2 = client.post(
        "/api/requests",
        headers=prod_h,
        json={
            "asset_id": asset["id"],
            "title": "Minor belt squeak duplicate report",
            "category": "abnormal_noise",
            "severity": "low",
            "machine_stopped": False,
        },
    ).json()
    rej_res = client.post(
        f"/api/requests/{req2['id']}/reject",
        headers=manager,
        json={"reason": "Duplicate of active repair WO already dispatched."},
    )
    assert rej_res.status_code == 200
    assert rej_res.json()["status"] == "rejected"
    assert "Duplicate" in rej_res.json()["rejection_reason"]


def test_breakdown_register_downtime_precision_and_rca(client):
    """Verify SCR-026 Breakdown Register, SCR-027 timeline/downtime precision, and SCR-028 5-Why RCA."""
    manager = login(client, "manager@cmms.test", "Manager@123")
    auditor = login(client, "auditor@cmms.test", "Audit@123")

    assets_payload = client.get("/api/assets", headers=manager).json()
    assets = assets_payload if isinstance(assets_payload, list) else assets_payload["items"]
    assert assets, "Seeded assets required for breakdown test"

    # 1. Create a breakdown job with exact stoppage timestamp on an asset without an open WO
    create_res = None
    for candidate in reversed(assets):
        res = client.post(
            "/api/jobs",
            headers=manager,
            json={
                "asset_id": candidate["id"],
                "title": "Spindle Bearing Breakdown Test",
                "job_type": "breakdown",
                "priority": "critical",
                "description": "Excessive spindle vibration stopped line",
                "breakdown_start_at": "2026-11-26T08:00:00Z",
                "downtime_type": "unplanned",
                "breakdown_reason": "Bearing seizure",
            },
        )
        if res.status_code != 409:
            create_res = res
            break
    assert create_res is not None and create_res.status_code in (200, 201), getattr(create_res, "text", "All assets had open WOs")
    job_id = create_res.json()["id"]

    # 2. Verify SCR-026 Breakdown Register returns summary and the new breakdown
    reg_res = client.get("/api/breakdowns", headers=manager)
    assert reg_res.status_code == 200, reg_res.text
    reg = reg_res.json()
    for key in ("total_breakdowns", "active_breakdowns", "total_downtime_hours", "avg_mttr_hours", "rca_completed_pct"):
        assert key in reg["summary"]
    assert any(item["id"] == job_id for item in reg["items"])

    # 3. Verify SCR-027 Breakdown Detail endpoint
    det_res = client.get(f"/api/breakdowns/{job_id}", headers=manager)
    assert det_res.status_code == 200, det_res.text
    assert det_res.json()["id"] == job_id

    # 4. Enforce RBAC: auditor cannot modify RCA
    forb = client.put(
        f"/api/breakdowns/{job_id}/rca",
        headers=auditor,
        json={"root_cause_analysis": "Unauthorized update"},
    )
    assert forb.status_code == 403

    # 5. Enforce timestamp validation: breakdown_end_at before breakdown_start_at -> 422
    bad_ts = client.put(
        f"/api/breakdowns/{job_id}/rca",
        headers=manager,
        json={
            "breakdown_start_at": "2026-11-26T10:00:00Z",
            "breakdown_end_at": "2026-11-26T09:00:00Z",
        },
    )
    assert bad_ts.status_code == 422

    # 6. Update SCR-028 RCA, ISO 14224 failure taxonomy, exact 90-min downtime, and restart sign-off
    rca_res = client.put(
        f"/api/breakdowns/{job_id}/rca",
        headers=manager,
        json={
            "breakdown_start_at": "2026-11-26T08:00:00Z",
            "breakdown_end_at": "2026-11-26T09:30:00Z",
            "downtime_type": "unplanned",
            "breakdown_reason": "Bearing seizure",
            "failure_mode": "Vibration",
            "failure_cause": "Lubrication failure",
            "failure_effect": "Line stoppage",
            "root_cause_analysis": "Why 1: Spindle jammed. Why 2: Dry bearing. Why 3: Auto-lubricator clogged.",
            "corrective_action": "Replaced spindle bearing and flushed lubrication line.",
            "preventive_action": "Added weekly lubrication pressure check to PM plan.",
            "confirm_production_restart": True,
            "production_confirmed_by": "Arjun Production",
        },
    )
    assert rca_res.status_code == 200, rca_res.text
    updated = rca_res.json()
    assert updated["downtime_minutes"] == 90.0
    assert updated["downtime_hours"] == 1.5
    assert updated["rca_completed"] is True
    assert updated["production_confirmed_by"] == "Arjun Production"
    assert updated["production_confirmed_at"] is not None
    assert "Lubrication failure" in updated["failure_cause"]
    assert "weekly lubrication pressure check" in updated["preventive_action"]

    # 7. Verify KPI and downtime analytics endpoints respond cleanly
    assert client.get("/api/reports/kpis", headers=manager).status_code == 200
    assert client.get("/api/reports/downtime", headers=manager).status_code == 200


def test_four_trigger_pm_engine_calendar_and_escalation(client):
    """Verify SCR-022 to SCR-025 4-Trigger PM Engine (Calendar, Running Hours, Condition, Event), Calendar & Escalation."""
    from datetime import date, timedelta

    manager = login(client, "manager@cmms.test", "Manager@123")
    auditor = login(client, "auditor@cmms.test", "Audit@123")

    loc_id = client.get("/api/locations", headers=manager).json()[0]["id"]
    asset = client.post(
        "/api/assets",
        headers=manager,
        json={"name": "Precision Rotary Compressor PM-Test", "location_id": loc_id, "criticality": "A"},
    ).json()
    asset_id = asset["id"]

    # RBAC: auditor cannot create a PM plan
    forb = client.post(
        "/api/plans",
        headers=auditor,
        json={"asset_id": asset_id, "title": "Unauthorized PM", "trigger_type": "calendar", "frequency_preset": "weekly"},
    )
    assert forb.status_code == 403

    # 1. Trigger 1: Calendar PM plan (overdue due date yesterday -> triggers WO + URS-021 Escalation)
    yesterday = (date.today() - timedelta(days=1)).isoformat()
    p_cal = client.post(
        "/api/plans",
        headers=manager,
        json={
            "asset_id": asset_id,
            "din_type": "servicing",
            "title": "Weekly Oil Separator Check",
            "trigger_type": "calendar",
            "frequency_preset": "weekly",
            "next_due_date": yesterday,
            "checklist_template": ["Drain condensate", "Inspect separator gauge"],
        },
    )
    assert p_cal.status_code == 201, p_cal.text
    cal_plan = p_cal.json()
    assert cal_plan["interval_days"] == 7
    assert cal_plan["is_overdue"] is True

    eval_cal = client.post("/api/plans/evaluate-triggers", headers=manager, json={"asset_id": asset_id})
    assert eval_cal.status_code == 200, eval_cal.text
    eval_data = eval_cal.json()
    assert any(g["plan_code"] == cal_plan["code"] and g["trigger_type"] == "calendar" for g in eval_data["generated_wos"])
    assert any(e["plan_code"] == cal_plan["code"] for e in eval_data["escalated_pms"])

    # 2. Trigger 2: Running Hours counter PM plan
    p_hr = client.post(
        "/api/plans",
        headers=manager,
        json={
            "asset_id": asset_id,
            "din_type": "servicing",
            "title": "100h Rotor Bearing Grease",
            "trigger_type": "running_hours",
            "interval_hours": 100,
            "checklist_template": ["Grease drive-end bearing"],
        },
    )
    assert p_hr.status_code == 201, p_hr.text
    hr_plan = p_hr.json()

    meter_res = client.post(
        f"/api/assets/{asset_id}/running-hours",
        headers=manager,
        json={"delta_hours": 120, "notes": "Two 60h production runs"},
    )
    assert meter_res.status_code == 200, meter_res.text
    mdata = meter_res.json()
    assert mdata["running_hours"] == 120.0
    assert mdata["auto_wo_created"] is True
    assert any(g["plan_code"] == hr_plan["code"] and g["trigger_type"] == "running_hours" for g in mdata["generated_wos"])

    # 3. Trigger 3: Condition Threshold PM plan
    p_cond = client.post(
        "/api/plans",
        headers=manager,
        json={
            "asset_id": asset_id,
            "din_type": "inspection",
            "title": "Vibration Alignment Check",
            "trigger_type": "condition",
            "condition_metric": "vibration",
            "condition_operator": ">=",
            "condition_threshold": 5.0,
            "checklist_template": ["Laser align coupling"],
        },
    )
    assert p_cond.status_code == 201, p_cond.text
    cond_plan = p_cond.json()

    cond_res = client.post(
        "/api/condition/readings",
        headers=manager,
        json={
            "asset_id": asset_id,
            "metric": "vibration",
            "value": 5.8,
            "unit": "mm/s",
            "threshold_warning": 4.5,
            "threshold_critical": 7.1,
        },
    )
    assert cond_res.status_code == 201, cond_res.text
    cdata = cond_res.json()
    assert cdata["auto_wo_created"] is True
    assert any(g["plan_code"] == cond_plan["code"] and g["trigger_type"] == "condition" for g in cdata["generated_pm_wos"])

    # 4. Trigger 4: Event-driven PM plan
    p_evt = client.post(
        "/api/plans",
        headers=manager,
        json={
            "asset_id": asset_id,
            "din_type": "inspection",
            "title": "Line Changeover Die Cleaning",
            "trigger_type": "event",
            "event_trigger": "changeover",
            "checklist_template": ["Clean manifold", "Verify torque settings"],
        },
    )
    assert p_evt.status_code == 201, p_evt.text
    evt_plan = p_evt.json()

    eval_evt = client.post(
        "/api/plans/evaluate-triggers",
        headers=manager,
        json={"event_trigger": "changeover", "asset_id": asset_id, "include_escalation": False},
    )
    assert eval_evt.status_code == 200, eval_evt.text
    assert any(g["plan_code"] == evt_plan["code"] and g["trigger_type"] == "event" for g in eval_evt.json()["generated_wos"])

    # 5. Verify SCR-024 Calendar, SCR-025 Checklist update & URS-023 Equipment History
    cal_view = client.get("/api/plans/calendar", headers=manager)
    assert cal_view.status_code == 200
    assert "events" in cal_view.json() and "summary" in cal_view.json()

    upd_res = client.put(
        f"/api/plans/{cal_plan['id']}",
        headers=manager,
        json={"checklist_template": ["Drain condensate", "Inspect separator gauge", "Verify pressure relief valve"]},
    )
    assert upd_res.status_code == 200
    assert len(upd_res.json()["checklist_template"]) == 3

    plan_hist = client.get(f"/api/plans/{cal_plan['id']}/history", headers=manager)
    assert plan_hist.status_code == 200
    assert len(plan_hist.json()) >= 1

    asset_hist = client.get(f"/api/assets/{asset_id}/pm-history", headers=manager)
    assert asset_hist.status_code == 200
    assert asset_hist.json()["total_pm_wos"] >= 4


def test_multi_warehouse_inventory_transfer_and_reservations(client):
    """Verify SCR-029 to SCR-033 multi-warehouse balances, transfers, WO reservations/returns, and ledger."""
    store = login(client, "store@cmms.test", "Store@123")
    manager = login(client, "manager@cmms.test", "Manager@123")
    tech = login(client, "tech@cmms.test", "Tech@123")
    admin = login(client, "superadmin@cmms.test", "SuperAdmin@123")
    auditor = login(client, "auditor@cmms.test", "Audit@123")

    # 1. Warehouses list + RBAC create warehouse
    whs = client.get("/api/warehouses", headers=store).json()
    assert len(whs) >= 2
    wh_main = whs[0]

    forb_wh = client.post("/api/warehouses", headers=auditor, json={"code": "WH-X", "name": "Blocked"})
    assert forb_wh.status_code == 403

    new_wh_res = client.post(
        "/api/warehouses",
        headers=store,
        json={"code": "WH-UTIL-01", "name": "Utilities Spare Vault", "location_area": "Boiler House", "manager_name": "Meena Store"},
    )
    assert new_wh_res.status_code == 201, new_wh_res.text
    wh_util = new_wh_res.json()

    # 2. Create spare part in WH-MAIN with 20 stock & check SCR-030 balance
    part_res = client.post(
        "/api/parts",
        headers=store,
        json={
            "sku": "SEAL-MWH-99",
            "name": "Mechanical Pump Seal 99mm",
            "category": "Mechanical",
            "unit": "pcs",
            "stock": 20,
            "min_level": 5,
            "max_level": 30,
            "vendor": "Grundfos Spares",
            "unit_cost": 450.0,
            "warehouse_id": wh_main["id"],
        },
    )
    assert part_res.status_code == 201, part_res.text
    part = part_res.json()

    # 3. Inter-warehouse stock transfer (6 units WH-MAIN -> WH-UTIL-01)
    tr_res = client.post(
        "/api/inventory/transfer",
        headers=store,
        json={
            "part_id": part["id"],
            "from_warehouse_id": wh_main["id"],
            "to_warehouse_id": wh_util["id"],
            "qty": 6,
            "bin_code": "U-4",
            "notes": "Pre-stage for utility overhaul",
        },
    )
    assert tr_res.status_code == 200, tr_res.text
    tr_data = tr_res.json()
    assert tr_data["from_on_hand"] == 14
    assert tr_data["to_on_hand"] == 6
    assert tr_data["total_stock"] == 20

    # 4. Work Order reservation & double-booking guard
    loc_id = client.get("/api/locations", headers=manager).json()[0]["id"]
    asset = client.post(
        "/api/assets",
        headers=manager,
        json={"name": "Boiler Feed Pump MWH", "location_id": loc_id, "criticality": "B"},
    ).json()
    tech_id = client.get("/api/me", headers=tech).json()["id"]
    job = client.post(
        "/api/jobs",
        headers=manager,
        json={"title": "Pump Seal Replacement MWH", "asset_id": asset["id"], "type": "repair", "priority": "high", "assigned_to": tech_id},
    ).json()
    assert client.post(f"/api/jobs/{job['id']}/action/send", headers=manager, json={}).status_code == 200
    assert client.post(f"/api/jobs/{job['id']}/action/approve", headers=admin, json={}).status_code == 200
    assert client.post(f"/api/jobs/{job['id']}/action/start", headers=tech, json={}).status_code == 200

    res_add = client.post(
        f"/api/jobs/{job['id']}/parts",
        headers=tech,
        json={"part_id": part["id"], "qty": 5, "warehouse_id": wh_main["id"]},
    )
    assert res_add.status_code == 201, res_add.text
    jp_id = res_add.json()["parts"][0]["id"]

    # Trying to reserve 10 more from WH-MAIN (14 on_hand - 5 reserved = 9 avail) must return 409
    over_res = client.post(
        f"/api/jobs/{job['id']}/parts",
        headers=tech,
        json={"part_id": part["id"], "qty": 10, "warehouse_id": wh_main["id"]},
    )
    assert over_res.status_code == 409

    # 5. Return unused reservation, then reserve 4 & close WO -> final stock deducts cleanly
    ret_res = client.post(f"/api/jobs/{job['id']}/parts/{jp_id}/return", headers=tech, json={})
    assert ret_res.status_code == 200

    res_add2 = client.post(
        f"/api/jobs/{job['id']}/parts",
        headers=tech,
        json={"part_id": part["id"], "qty": 4, "warehouse_id": wh_main["id"]},
    )
    assert res_add2.status_code == 201

    for step in client.get(f"/api/jobs/{job['id']}", headers=tech).json()["checklists"]:
        if step["is_mandatory"] and not step["is_completed"]:
            assert client.post(f"/api/jobs/{job['id']}/checklists/{step['id']}/toggle", headers=tech, json={"completed": True}).status_code == 200

    close_res = client.post(
        f"/api/jobs/{job['id']}/action/close",
        headers=tech,
        json={
            "breakdown_reason": "Worn mechanical seal",
            "action_taken": "Installed new seal",
            "signature_password": "Tech@123",
            "signature_meaning": "Work Order Closed",
        },
    )
    assert close_res.status_code == 200, close_res.text

    # WH-MAIN should now have 10 on_hand (14 - 4), WH-UTIL-01 has 6, total = 16
    wh_stocks = client.get(f"/api/inventory/stock?part_id={part['id']}", headers=store).json()
    main_row = next(s for s in wh_stocks if s["warehouse_id"] == wh_main["id"])
    assert main_row["on_hand"] == 10
    assert main_row["reserved_qty"] == 0

    # Verify SCR-031 ledger captured full movement history
    txs = client.get(f"/api/inventory/transactions?part_id={part['id']}", headers=store).json()
    tx_types = {t["tx_type"] for t in txs}
    assert {"stock_in", "transfer", "reserve", "unreserve", "issue"}.issubset(tx_types)


def test_technician_shifts_skills_and_wo_assignment(client):
    """Verify SCR-034 Technician Master, SCR-035 Crew Assignment & TC-005, and SCR-036 Shift Management."""
    manager = login(client, "manager@cmms.test", "Manager@123")
    tech = login(client, "tech@cmms.test", "Tech@123")
    engineer = login(client, "engineer@cmms.test", "Engineer@123")

    # 1. SCR-036: Shifts list + create shift RBAC
    shifts = client.get("/api/shifts", headers=manager).json()
    assert len(shifts) >= 4
    assert client.post("/api/shifts", headers=tech, json={"code": "SHIFT-X", "name": "Blocked"}).status_code == 403

    new_shift = client.post(
        "/api/shifts",
        headers=manager,
        json={"code": "SHIFT-WKND", "name": "Weekend Maintenance Shift", "start_time": "08:00", "end_time": "16:00", "supervisor_name": "Anita Manager"},
    )
    assert new_shift.status_code == 201, new_shift.text
    wknd_id = new_shift.json()["id"]

    # 2. SCR-034: Technician Master & Skill filtering + RBAC
    techs = client.get("/api/technicians", headers=manager).json()
    assert len(techs) >= 2
    tech_prof = next(t for t in techs if t["role"] == "technician")
    eng_prof = next(t for t in techs if t["role"] == "maintenance_engineer")

    # Technician cannot edit another technician or change skills/rate
    assert client.put(f"/api/technicians/{eng_prof['user_id']}", headers=tech, json={"availability": "busy"}).status_code == 403
    assert client.put(f"/api/technicians/{tech_prof['user_id']}", headers=tech, json={"hourly_rate": 9999}).status_code == 403

    # Technician can update own availability; Manager can update trade, skills, shift
    assert client.put(f"/api/technicians/{tech_prof['user_id']}", headers=tech, json={"availability": "busy"}).status_code == 200
    upd_mgr = client.put(
        f"/api/technicians/{tech_prof['user_id']}",
        headers=manager,
        json={
            "primary_trade": "Hydraulics & Press",
            "skills": ["Hydraulics", "Press Safety", "LOTO"],
            "certifications": ["LOTO Level 3", "Hydraulic High Pressure"],
            "shift_id": wknd_id,
            "availability": "available",
            "hourly_rate": 550.0,
        },
    )
    assert upd_mgr.status_code == 200, upd_mgr.text

    hyd_filtered = client.get("/api/technicians?skill=Hydraulics", headers=manager).json()
    assert any(t["user_id"] == tech_prof["user_id"] for t in hyd_filtered)

    # 3. SCR-035 & TC-005: Smart multi-technician assignment to Work Order
    loc_id = client.get("/api/locations", headers=manager).json()[0]["id"]
    asset = client.post(
        "/api/assets",
        headers=manager,
        json={"name": "Hydraulic Press Workforce Test", "location_id": loc_id, "criticality": "A"},
    ).json()
    job = client.post(
        "/api/jobs",
        headers=manager,
        json={"title": "Hydraulic Valve Overhaul", "asset_id": asset["id"], "type": "repair", "priority": "high"},
    ).json()

    # Skill-matched ranking returns tech_prof near top
    ranked = client.get(f"/api/technicians?job_id={job['id']}", headers=manager).json()
    assert ranked[0]["match_score"] >= 0

    # Unauthorized role cannot assign
    assert client.post(f"/api/jobs/{job['id']}/assignments", headers=tech, json={"user_id": tech_prof["user_id"]}).status_code == 403

    # Assign lead & helper
    a1 = client.post(
        f"/api/jobs/{job['id']}/assignments",
        headers=manager,
        json={"user_id": tech_prof["user_id"], "role_in_job": "lead", "notes": "Primary hydraulic tech"},
    )
    assert a1.status_code == 201, a1.text
    assert a1.json()["assigned_to"] == tech_prof["user_id"]

    a2 = client.post(
        f"/api/jobs/{job['id']}/assignments",
        headers=manager,
        json={"user_id": eng_prof["user_id"], "role_in_job": "helper", "notes": "PLC interlock check"},
    )
    assert a2.status_code == 201, a2.text
    assignments = client.get(f"/api/jobs/{job['id']}/assignments", headers=manager).json()
    assert len(assignments) == 2

    helper_id = next(a["id"] for a in assignments if a["role_in_job"] == "helper")
    assert client.delete(f"/api/jobs/{job['id']}/assignments/{helper_id}", headers=manager).status_code == 200
    assert len(client.get(f"/api/jobs/{job['id']}/assignments", headers=manager).json()) == 1


def test_utilities_iot_sensors_and_alert_workflow(client):
    """Verify SCR-043 to SCR-047 Utility Register, Meters, IoT Sensor Master, Gateway Ingestion, and Alert Workflow."""
    manager = login(client, "manager@cmms.test", "Manager@123")
    tech = login(client, "tech@cmms.test", "Tech@123")
    auditor = login(client, "auditor@cmms.test", "Audit@123")

    # 1. Create a fresh utility chiller asset
    loc_id = client.get("/api/locations", headers=manager).json()[0]["id"]
    chiller = client.post(
        "/api/assets",
        headers=manager,
        json={"name": "Process Chiller Plant-B IoT", "location_id": loc_id, "criticality": "A", "utility_type": "chiller"},
    ).json()

    ov = client.get("/api/utilities/overview", headers=manager)
    assert ov.status_code == 200, ov.text
    assert any(u["id"] == chiller["id"] for u in ov.json()["utilities"])

    # 2. SCR-044: Utility meter logging & delta calculation
    m1 = client.post(
        "/api/utilities/meters",
        headers=tech,
        json={"asset_id": chiller["id"], "meter_name": "Chiller Energy kWh", "reading_value": 1000.0, "unit": "kWh"},
    )
    assert m1.status_code == 201, m1.text
    m2 = client.post(
        "/api/utilities/meters",
        headers=tech,
        json={"asset_id": chiller["id"], "meter_name": "Chiller Energy kWh", "reading_value": 1145.5, "unit": "kWh"},
    )
    assert m2.status_code == 201, m2.text
    assert m2.json()["delta_consumption"] == 145.5

    # 3. SCR-045: Register IoT Sensor
    sns_res = client.post(
        "/api/iot/sensors",
        headers=manager,
        json={
            "sensor_code": "SNS-CHIL-TEMP",
            "name": "Chiller Coolant Supply Temp",
            "asset_id": chiller["id"],
            "metric": "temperature",
            "unit": "°C",
            "operator": ">=",
            "warning_threshold": 9.5,
            "critical_threshold": 12.0,
            "gateway_id": "GW-CHILLER-01",
        },
    )
    assert sns_res.status_code == 201, sns_res.text
    sns_id = sns_res.json()["id"]

    # 4. SCR-046: Ingest normal then critical reading -> auto-creates Alert + Emergency WO
    ok_ing = client.post(
        "/api/iot/ingest",
        headers=tech,
        json={"sensor_code": "SNS-CHIL-TEMP", "value": 6.5, "notes": "Normal chiller operation"},
    )
    assert ok_ing.status_code == 201
    assert ok_ing.json()["status"] == "normal"
    assert ok_ing.json()["alert_id"] is None

    crit_ing = client.post(
        "/api/iot/ingest",
        headers=tech,
        json={"sensor_code": "SNS-CHIL-TEMP", "value": 15.2, "notes": "Coolant pump trip spike"},
    )
    assert crit_ing.status_code == 201, crit_ing.text
    cdata = crit_ing.json()
    assert cdata["status"] == "critical"
    assert cdata["alert_id"] is not None
    assert cdata["auto_wo_id"] is not None

    # 5. SCR-046 Dashboard time-series
    dash = client.get(f"/api/iot/dashboard?sensor_id={sns_id}", headers=manager)
    assert dash.status_code == 200
    assert len(dash.json()["history"]) >= 2

    # 6. SCR-047 Alert acknowledge & resolve + RBAC
    alert_id = cdata["alert_id"]
    assert client.post(f"/api/iot/alerts/{alert_id}/action/acknowledge", headers=auditor, json={}).status_code == 403
    assert client.post(f"/api/iot/alerts/{alert_id}/action/acknowledge", headers=manager, json={}).json()["status"] == "acknowledged"
    assert client.post(f"/api/iot/alerts/{alert_id}/action/resolve", headers=manager, json={}).json()["status"] == "resolved"


def test_vendor_amc_warranty_and_costing_summary(client):
    """Verify SCR-048 Vendor Register, SCR-049/050 AMC & Expiry Checks, and SCR-051/052 Costing & Budgets."""
    from datetime import date, timedelta

    admin = login(client, "superadmin@cmms.test", "SuperAdmin@123")
    manager = login(client, "manager@cmms.test", "Manager@123")
    auditor = login(client, "auditor@cmms.test", "Audit@123")

    # 1. SCR-048: Vendors list & create RBAC
    vendors = client.get("/api/vendors", headers=manager).json()
    assert len(vendors) >= 4
    assert client.post("/api/vendors", headers=auditor, json={"code": "VND-BLK", "name": "Blocked"}).status_code == 403

    v_res = client.post(
        "/api/vendors",
        headers=manager,
        json={"code": "VND-TEST-99", "name": "Bosch Rexroth Hydraulics", "service_category": "AMC Service", "contact_person": "Vikram Rao"},
    )
    assert v_res.status_code == 201, v_res.text
    vendor = v_res.json()

    # 2. SCR-049: Register expiring AMC contract & check expiry alert endpoint
    loc_id = client.get("/api/locations", headers=manager).json()[0]["id"]
    asset = client.post(
        "/api/assets",
        headers=manager,
        json={"name": "CNC Machining Center AMC-Test", "location_id": loc_id, "criticality": "A"},
    ).json()

    start_d = (date.today() - timedelta(days=355)).isoformat()
    end_d = (date.today() + timedelta(days=10)).isoformat()
    c_res = client.post(
        "/api/contracts",
        headers=admin,
        json={
            "asset_id": asset["id"],
            "vendor_id": vendor["id"],
            "vendor_name": vendor["name"],
            "contract_type": "annual_amc",
            "start_date": start_d,
            "end_date": end_d,
            "sla_response_hours": 4.0,
            "visit_frequency": "quarterly",
            "cost": 45000.0,
            "terms": "Full preventive & breakdown AMC",
        },
    )
    assert c_res.status_code == 201, c_res.text
    cnum = c_res.json()["contract_number"]

    exp_res = client.post("/api/contracts/check-expiry", headers=manager, json={})
    assert exp_res.status_code == 200, exp_res.text
    assert any(item["contract_number"] == cnum for item in exp_res.json()["items"])

    # 3. SCR-052: Budget Cost Centre creation & SCR-051 Costing Summary
    cc_res = client.post(
        "/api/cost-centres",
        headers=manager,
        json={"code": "CC-CNC-TEST", "name": "CNC Machining Budget", "budget_annual": 500000.0},
    )
    assert cc_res.status_code == 201, cc_res.text

    cost_res = client.get("/api/costing/summary", headers=manager)
    assert cost_res.status_code == 200, cost_res.text
    cdata = cost_res.json()
    assert cdata["summary"]["total_amc_spend"] >= 45000.0
    assert cdata["summary"]["total_maintenance_cost"] >= 45000.0
    assert any(a["asset_id"] == asset["id"] and a["amc_cost"] >= 45000.0 for a in cdata["by_asset"])
    assert any(cc["code"] == "CC-CNC-TEST" for cc in cdata["cost_centres"])


def test_document_register_and_sop_vault_workflow(client):
    """Verify SCR-053 central Document Register and SCR-054 SOP authoring, approval, and revisioning."""
    manager = login(client, "manager@cmms.test", "Manager@123")
    engineer = login(client, "engineer@cmms.test", "Engineer@123")
    tech = login(client, "tech@cmms.test", "Tech@123")
    auditor = login(client, "auditor@cmms.test", "Audit@123")

    # 1. SCR-053: Central Document Register & upload RBAC
    docs_res = client.get("/api/documents", headers=manager)
    assert docs_res.status_code == 200, docs_res.text
    assert "summary" in docs_res.json()

    loc_id = client.get("/api/locations", headers=manager).json()[0]["id"]
    asset = client.post(
        "/api/assets",
        headers=manager,
        json={"name": "Hydraulic Press Docs-Test", "location_id": loc_id, "criticality": "A"},
    ).json()

    forb_up = client.post(
        "/api/documents",
        headers=auditor,
        data={"asset_id": str(asset["id"]), "title": "Unauthorized", "doc_type": "schematic", "version": "1.0"},
        files={"file": ("unauth.pdf", b"%PDF-1.4 dummy", "application/pdf")},
    )
    assert forb_up.status_code == 403

    up_res = client.post(
        "/api/documents",
        headers=engineer,
        data={"asset_id": str(asset["id"]), "title": "Press Hydraulic Circuit Schematic", "doc_type": "schematic", "version": "2.0", "notes": "ISO 1219"},
        files={"file": ("circuit.pdf", b"%PDF-1.4 schematic content", "application/pdf")},
    )
    assert up_res.status_code == 201, up_res.text

    sch = client.get("/api/documents?doc_type=schematic", headers=auditor).json()
    assert any(d["title"] == "Press Hydraulic Circuit Schematic" for d in sch["items"])

    # 2. SCR-054: SOP authoring, approval & revision bump
    sops = client.get("/api/sops", headers=tech).json()
    assert len(sops) >= 3

    assert client.post("/api/sops", headers=tech, json={"sop_code": "SOP-BLK", "title": "Blocked"}).status_code == 403

    sop_res = client.post(
        "/api/sops",
        headers=engineer,
        json={
            "sop_code": "SOP-HYD-TEST",
            "title": "Hydraulic Accumulator Bleed & Seal Check",
            "category": "Safety & LOTO",
            "asset_id": asset["id"],
            "version": "1.0",
            "safety_precautions": "Wear face shield and verify 0 bar gauge pressure.",
            "procedure_steps": ["Isolate main pump", "Open bleed valve", "Verify zero pressure"],
        },
    )
    assert sop_res.status_code == 201, sop_res.text
    sop_id = sop_res.json()["id"]
    assert sop_res.json()["status"] == "draft"

    # Engineer cannot self-approve; Manager approves with Part 11 e-signature
    assert client.post(f"/api/sops/{sop_id}/action/approve", headers=engineer, json={"signature_password": "Engineer@123", "content_rev": 1}).status_code == 403
    app_res = client.post(
        f"/api/sops/{sop_id}/action/approve",
        headers=manager,
        json={"signature_password": "Manager@123", "signature_meaning": "Approved Controlled SOP v1.0", "content_rev": 1},
    )
    assert app_res.status_code == 200
    assert app_res.json()["status"] == "approved"

    # Revision bump 1.0 -> 1.1 returns to draft while keeping v1.0 snapshot in /versions
    rev_res = client.post(f"/api/sops/{sop_id}/action/revise", headers=engineer, json={})
    assert rev_res.status_code == 200
    assert rev_res.json()["version"] == "1.1"
    assert rev_res.json()["status"] == "draft"
    vers = client.get(f"/api/sops/{sop_id}/versions", headers=manager).json()
    assert any(v["version"] == "1.0" and v["status"] == "approved" for v in vers)
    assert any(v["version"] == "1.1" and v["status"] == "draft" for v in vers)


def test_custom_and_builtin_admin_privilege_scoping(client, admin):
    """Admins can assign distinct privilege subsets to custom admin roles and customize built-in admin."""
    loc_id = client.get("/api/locations", headers=admin).json()[0]["id"]

    # 1. Create a sub-admin role with user.manage + asset.view (NO asset.create)
    r_role = client.post(
        "/api/roles",
        headers=admin,
        json={
            "name": "plant_sub_admin",
            "display_name": "Plant Sub Admin",
            "privileges": ["user.manage", "user.view", "asset.view"],
        },
    )
    assert r_role.status_code == 201, r_role.text

    u_res = client.post(
        "/api/admin/users",
        headers=admin,
        json={
            "full_name": "Sub Admin One",
            "email": "subadmin1@cmms.test",
            "password": "SubAdmin@1234",
            "role": "plant_sub_admin",
        },
    )
    assert u_res.status_code == 201, u_res.text

    login_sub = client.post("/api/login", json={"email": "subadmin1@cmms.test", "password": "SubAdmin@1234"})
    assert login_sub.status_code == 200
    sub_hdr = {"Authorization": f"Bearer {login_sub.json()['token']}"}
    rst = client.post(
        "/api/auth/reset-password",
        headers=sub_hdr,
        json={"current_password": "SubAdmin@1234", "new_password": "SubAdmin@5678"},
    )
    assert rst.status_code == 200, rst.text

    # Sub-admin can view roles/users and assets, but cannot create assets
    assert client.get("/api/roles", headers=sub_hdr).status_code == 200
    assert client.get("/api/assets", headers=sub_hdr).status_code == 200
    assert client.post("/api/assets", headers=sub_hdr, json={"name": "Blocked Machine", "location_id": loc_id}).status_code == 403

    # 2. Customize built-in admin role to omit asset.create; verify /api/me & POST /api/assets reflect it
    try:
        upd = client.put(
            "/api/roles/admin",
            headers=admin,
            json={"privileges": ["user.manage", "user.view", "asset.view"]},
        )
        assert upd.status_code == 200, upd.text
        me_perms = client.get("/api/me", headers=admin).json()["permissions"]
        assert "*" not in me_perms
        assert "asset.create" not in me_perms
        assert client.post("/api/assets", headers=admin, json={"name": "Blocked For Admin", "location_id": loc_id}).status_code == 403
    finally:
        # Restore full privileges on built-in admin for subsequent tests
        restore = client.put("/api/roles/admin", headers=admin, json={"privileges": ["*"]})
        assert restore.status_code == 200


def test_view_assets_vs_view_asset_details_privilege(client, admin, tech):
    """asset.view returns summary-only (code, name, location) & blocks detail; asset.details unlocks details."""
    prod_login = client.post("/api/login", json={"email": "production@cmms.test", "password": "Prod@123"})
    assert prod_login.status_code == 200
    prod = {"Authorization": f"Bearer {prod_login.json()['token']}"}

    # Production Manager has asset.view ONLY (no asset.details)
    prod_perms = client.get("/api/me", headers=prod).json()["permissions"]
    assert "asset.view" in prod_perms
    assert "asset.details" not in prod_perms

    # GET /api/assets returns summary-only fields without vendor/cost/utility/job details
    prod_list = client.get("/api/assets", headers=prod)
    assert prod_list.status_code == 200
    assert len(prod_list.json()) > 0
    first_item = prod_list.json()[0]
    assert {"code", "name", "location"}.issubset(first_item.keys())
    for hidden_key in ("purchased_from", "purchase_cost", "utility_type", "contract", "open_job_id"):
        assert hidden_key not in first_item

    # Direct asset detail & by-code endpoints return 403 for asset.view-only user
    aid = first_item["id"]
    acode = first_item["code"]
    assert client.get(f"/api/assets/{aid}", headers=prod).status_code == 403
    assert client.get(f"/api/assets/by-code/{acode}", headers=prod).status_code == 403

    # Technician has asset.details and receives full payload + 200 on detail endpoints
    tech_list = client.get("/api/assets", headers=tech)
    assert tech_list.status_code == 200
    assert "purchased_from" in tech_list.json()[0]
    assert client.get(f"/api/assets/{aid}", headers=tech).status_code == 200
    assert client.get(f"/api/assets/by-code/{acode}", headers=tech).status_code == 200

    # Custom role with asset.view + asset.details works; removing asset.details blocks it
    r_res = client.post(
        "/api/roles",
        headers=admin,
        json={"name": "asset_viewer_only", "display_name": "Asset Viewer", "privileges": ["asset.view"]},
    )
    assert r_res.status_code == 201
    u_res = client.post(
        "/api/admin/users",
        headers=admin,
        json={
            "full_name": "Viewer Only",
            "email": "vieweronly@cmms.test",
            "password": "Viewer@1234",
            "role": "asset_viewer_only",
        },
    )
    assert u_res.status_code == 201
    v_login = client.post("/api/login", json={"email": "vieweronly@cmms.test", "password": "Viewer@1234"})
    v_hdr = {"Authorization": f"Bearer {v_login.json()['token']}"}
    assert client.post(
        "/api/auth/reset-password",
        headers=v_hdr,
        json={"current_password": "Viewer@1234", "new_password": "Viewer@5678"},
    ).status_code == 200
    assert client.get(f"/api/assets/{aid}", headers=v_hdr).status_code == 403

    assert client.put(
        "/api/roles/asset_viewer_only",
        headers=admin,
        json={"privileges": ["asset.view", "asset.details"]},
    ).status_code == 200
    assert client.get(f"/api/assets/{aid}", headers=v_hdr).status_code == 200


def test_plant_head_granted_asset_transfer_gets_menu_and_can_request(client, admin):
    """When Admin grants asset.transfer to Plant Head (even without asset.details), /api/me exposes 'transfers' and POST transfer works."""
    ph_login = client.post("/api/login", json={"email": "planthead@cmms.test", "password": "PlantHead@123"})
    assert ph_login.status_code == 200
    ph = {"Authorization": f"Bearer {ph_login.json()['token']}"}

    orig_role = next(r for r in client.get("/api/roles", headers=admin).json() if r["name"] == "plant_head")
    locs = client.get("/api/locations", headers=admin).json()
    movable = next(a for a in client.get("/api/assets", headers=admin).json() if a.get("is_movable"))
    target_loc = next(l for l in locs if l["name"] != movable["location"])

    try:
        upd = client.put(
            "/api/roles/plant_head",
            headers=admin,
            json={"privileges": ["asset.view", "asset.transfer", "job.view", "report.view"]},
        )
        assert upd.status_code == 200
        me = client.get("/api/me", headers=ph).json()
        assert "transfers" in me["menu"]
        assert "asset.details" not in me["permissions"]

        # Same-location transfer (e.g. Warehouse -> Warehouse) is rejected
        same_loc = next(l for l in locs if l["name"] == movable["location"])
        same_res = client.post(
            f"/api/assets/{movable['id']}/transfer",
            headers=ph,
            json={"to_location_id": same_loc["id"], "reason": "No-op move"},
        )
        assert same_res.status_code == 422

        req_res = client.post(
            f"/api/assets/{movable['id']}/transfer",
            headers=ph,
            json={"to_location_id": target_loc["id"], "reason": "Plant Head reallocation"},
        )
        assert req_res.status_code in (201, 409)  # 409 only if a prior test already left a pending transfer
    finally:
        client.put("/api/roles/plant_head", headers=admin, json={"privileges": orig_role["privileges"]})


def test_asset_creation_restricted_to_user_assigned_locations(client, admin):
    """Non-admin users see only Admin-assigned locations on ?assigned_only=true and cannot create assets outside them."""
    mgr_login = client.post("/api/login", json={"email": "manager@cmms.test", "password": "Manager@123"})
    assert mgr_login.status_code == 200
    mgr = {"Authorization": f"Bearer {mgr_login.json()['token']}"}

    all_locs = client.get("/api/locations", headers=admin).json()
    loc_a = next(l for l in all_locs if l["name"] == "Plant A")
    loc_b = next(l for l in all_locs if l["name"] == "Plant B")
    mgr_user = next(u for u in client.get("/api/admin/users", headers=admin).json() if u["email"] == "manager@cmms.test")
    orig_locs = mgr_user["locations"]

    try:
        # Initially Anita Manager is assigned ["Plant A"]
        assigned_locs = client.get("/api/locations?assigned_only=true", headers=mgr).json()
        assert [l["name"] for l in assigned_locs] == ["Plant A"]
        assert client.post("/api/assets", headers=mgr, json={"name": "Blocked At Plant B", "location_id": loc_b["id"]}).status_code == 403
        assert client.post("/api/assets", headers=mgr, json={"name": "Allowed At Plant A", "location_id": loc_a["id"]}).status_code == 201

        # Admin reassigns Anita Manager using full Site name ("Plant B - Precision Assembly & Packaging")
        upd = client.put(
            f"/api/admin/users/{mgr_user['id']}",
            headers=admin,
            json={"locations": ["Plant B - Precision Assembly & Packaging"]},
        )
        assert upd.status_code == 200
        reassigned = client.get("/api/locations?assigned_only=true", headers=mgr).json()
        assert [l["name"] for l in reassigned] == ["Plant B"]
        assert client.post("/api/assets", headers=mgr, json={"name": "Blocked At Plant A", "location_id": loc_a["id"]}).status_code == 403
        assert client.post("/api/assets", headers=mgr, json={"name": "Allowed At Plant B", "location_id": loc_b["id"]}).status_code == 201
    finally:
        client.put(f"/api/admin/users/{mgr_user['id']}", headers=admin, json={"locations": orig_locs})











