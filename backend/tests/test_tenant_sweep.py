"""Comprehensive Route-Sweep Multi-Tenant Isolation Test Suite.

Seeds two full isolated tenants (ORG-A and ORG-B) across all business tables,
programmatically sweeps EVERY route registered on FastAPI `app.routes`, verifies:
1. Unregistered/unclassified routes fail immediately (forces tenancy review on new endpoints).
2. Non-admin ORG-B user never sees ORG-A IDs or sentinel codes on any GET/list/aggregate/CSV route.
3. Non-admin ORG-B user receives 404/403 on all GET/PUT/PATCH/DELETE targeting ORG-A IDs.
4. Non-admin ORG-B POSTs referencing ORG-A IDs are rejected (404/403).
5. Non-admin client-supplied `organization_id` is ignored and auto-stamped from `current_user`.
6. NULL-org non-admin user gets 403 across endpoints (fail closed).
7. Admin (`superadmin`) still sees both ORG-A and ORG-B.
"""
from datetime import date, timedelta
import json
import uuid
import pytest
from fastapi.routing import APIRoute

from conftest import login
from app.db import SessionLocal, utcnow
from app import models as m
from app.main import app
from app.security import hash_password


# Every route registered under /api or /health MUST appear in one of these sets.
# Adding a new route without classifying it here intentionally fails this test suite.
GLOBAL_ALLOWLIST_ROUTES = {
    ("GET", "/health"),
    ("GET", "/api/health"),
    ("GET", "/api/health/ready"),
    ("GET", "/api/admin/system-status"),
    ("POST", "/api/login"),
    ("POST", "/api/auth/sso/callback"),
    ("POST", "/api/auth/reset-password"),
    ("POST", "/api/session/ping"),
    ("GET", "/api/me"),
    ("GET", "/api/failure-codes"),
    ("GET", "/api/roles"),
    ("POST", "/api/roles"),
    ("PUT", "/api/roles/{role_id}"),
    ("DELETE", "/api/roles/{role_id}"),
    ("GET", "/api/roles/privileges"),
    ("GET", "/api/security-settings"),
    ("GET", "/api/security-settings/impact"),
    ("PUT", "/api/security-settings"),
    ("GET", "/api/plans/scheduler-status"),
    ("POST", "/api/organizations"),
    ("POST", "/api/admin/reconcile/sops"),
    ("POST", "/api/admin/reconcile/roles"),
    ("POST", "/api/admin/roles/{role_id}/resolve-ownership"),
    ("GET", "/uploads/{filename}"),  # signature-protected
}

TENANT_SCOPED_ROUTES = {
    ("GET", "/api/uat/readiness"),
    ("GET", "/api/users"),
    ("GET", "/api/hierarchy"),
    ("POST", "/api/hierarchy/nodes"),
    ("GET", "/api/organizations"),
    ("GET", "/api/organizations/{org_id}"),
    ("PUT", "/api/organizations/{org_id}"),
    ("GET", "/api/sites"),
    ("POST", "/api/sites"),
    ("GET", "/api/sites/{site_id}"),
    ("PUT", "/api/sites/{site_id}"),
    ("GET", "/api/locations"),
    ("GET", "/api/assets"),
    ("GET", "/api/assets/next-code"),
    ("POST", "/api/assets"),
    ("GET", "/api/assets/by-code/{code}"),
    ("GET", "/api/assets/{asset_id}"),
    ("PUT", "/api/assets/{asset_id}"),
    ("GET", "/api/plans"),
    ("GET", "/api/plans/summary"),
    ("GET", "/api/plans/calendar"),
    ("POST", "/api/plans/evaluate-triggers"),
    ("POST", "/api/plans"),
    ("PUT", "/api/plans/{plan_id}"),
    ("GET", "/api/plans/{plan_id}/history"),
    ("GET", "/api/assets/{asset_id}/pm-history"),
    ("POST", "/api/assets/{asset_id}/running-hours"),
    ("POST", "/api/plans/{plan_id}/trigger"),
    ("GET", "/api/jobs"),
    ("GET", "/api/jobs/kanban"),
    ("GET", "/api/jobs/gantt"),
    ("PUT", "/api/jobs/{job_id}/reschedule"),
    ("POST", "/api/jobs"),
    ("GET", "/api/jobs/{job_id}"),
    ("PATCH", "/api/jobs/{job_id}"),
    ("POST", "/api/jobs/{job_id}/loto/sign"),
    ("POST", "/api/jobs/{job_id}/checklists/{step_id}/toggle"),
    ("POST", "/api/jobs/{job_id}/action/{action}"),
    ("PUT", "/api/jobs/{job_id}/assign"),
    ("GET", "/api/shifts"),
    ("POST", "/api/shifts"),
    ("GET", "/api/technicians"),
    ("PUT", "/api/technicians/{user_id}"),
    ("GET", "/api/jobs/{job_id}/assignments"),
    ("POST", "/api/jobs/{job_id}/assignments"),
    ("DELETE", "/api/jobs/{job_id}/assignments/{assign_id}"),
    ("PUT", "/api/jobs/{job_id}/work"),
    ("POST", "/api/jobs/{job_id}/parts"),
    ("DELETE", "/api/jobs/{job_id}/parts/{jp_id}"),
    ("POST", "/api/jobs/{job_id}/parts/{jp_id}/return"),
    ("POST", "/api/jobs/{job_id}/photos"),
    ("GET", "/api/warehouses"),
    ("POST", "/api/warehouses"),
    ("GET", "/api/inventory/stock"),
    ("GET", "/api/inventory/transactions"),
    ("GET", "/api/inventory/reconciliation"),
    ("POST", "/api/inventory/transfer"),
    ("GET", "/api/spare_parts"),
    ("GET", "/api/parts"),
    ("POST", "/api/parts"),
    ("POST", "/api/parts/{part_id}/stock"),
    ("GET", "/api/assets/{asset_id}/bom"),
    ("POST", "/api/assets/{asset_id}/bom"),
    ("GET", "/api/procurement/requests"),
    ("POST", "/api/procurement/requests"),
    ("POST", "/api/procurement/requests/{pr_id}/action/{action}"),
    ("GET", "/api/condition/readings"),
    ("POST", "/api/condition/readings"),
    ("GET", "/api/utilities/overview"),
    ("POST", "/api/utilities/meters"),
    ("GET", "/api/iot/sensors"),
    ("POST", "/api/iot/sensors"),
    ("PUT", "/api/iot/sensors/{sensor_id}"),
    ("POST", "/api/iot/ingest"),
    ("GET", "/api/iot/dashboard"),
    ("GET", "/api/iot/alerts"),
    ("POST", "/api/iot/alerts/{alert_id}/action/{action}"),
    ("GET", "/api/assets/{asset_id}/documents"),
    ("POST", "/api/assets/{asset_id}/documents"),
    ("GET", "/api/documents"),
    ("POST", "/api/documents"),
    ("GET", "/api/sops"),
    ("GET", "/api/sops/{sop_id}/versions"),
    ("POST", "/api/sops"),
    ("PUT", "/api/sops/{sop_id}"),
    ("PUT", "/api/sops/{sop_id}/revisions/{revision_id}"),
    ("POST", "/api/sops/{sop_id}/action/{action}"),
    ("POST", "/api/sops/{sop_id}/resolve-legacy-review"),
    ("GET", "/api/signatures"),
    ("GET", "/api/vendors"),
    ("POST", "/api/vendors"),
    ("PUT", "/api/vendors/{vendor_id}"),
    ("GET", "/api/contracts"),
    ("POST", "/api/contracts"),
    ("POST", "/api/contracts/check-expiry"),
    ("GET", "/api/cost-centres"),
    ("POST", "/api/cost-centres"),
    ("PUT", "/api/cost-centres/{cc_id}"),
    ("GET", "/api/costing/summary"),
    ("GET", "/api/contractor/jobs"),
    ("GET", "/api/admin/users"),
    ("POST", "/api/users"),
    ("POST", "/api/admin/users"),
    ("PUT", "/api/admin/users/{user_id}"),
    ("PUT", "/api/admin/users/{user_id}/unlock"),
    ("PUT", "/api/admin/users/{user_id}/status"),
    ("DELETE", "/api/admin/users/{user_id}"),
    ("GET", "/api/gdpr/export/{user_id}"),
    ("GET", "/api/reports/kpis"),
    ("GET", "/api/reports/oee"),
    ("GET", "/api/reports/failure-heatmap"),
    ("GET", "/api/reports/downtime"),
    ("GET", "/api/reports/mtbf"),
    ("GET", "/api/reports/breakdown-analysis"),
    ("GET", "/api/reports/export"),
    ("GET", "/api/reports/schedules"),
    ("POST", "/api/reports/schedule-email"),
    ("DELETE", "/api/reports/schedules/{schedule_id}"),
    ("GET", "/api/dashboard"),
    ("GET", "/api/transfers"),
    ("POST", "/api/assets/{asset_id}/transfer"),
    ("POST", "/api/transfers/{transfer_id}/{decision}"),
    ("GET", "/api/audit"),
    ("GET", "/api/notifications"),
    ("POST", "/api/notifications/read-all"),
    ("GET", "/api/calibrations"),
    ("POST", "/api/calibrations"),
    ("PUT", "/api/calibrations/{id}"),
    ("GET", "/api/calibrations/{id}"),
    ("GET", "/api/downtime/live"),
    ("GET", "/api/requests"),
    ("POST", "/api/requests"),
    ("GET", "/api/requests/{req_id}"),
    ("POST", "/api/requests/{req_id}/photo"),
    ("POST", "/api/requests/{req_id}/convert"),
    ("POST", "/api/requests/{req_id}/reject"),
    ("GET", "/api/breakdowns"),
    ("GET", "/api/breakdowns/{job_id}"),
    ("PUT", "/api/breakdowns/{job_id}/rca"),
}


@pytest.fixture(scope="module")
def two_tenant_fixture(client):
    """Seed isolated ORG-A and ORG-B full datasets plus a NULL-org non-admin user."""
    db = SessionLocal()
    try:
        # Custom non-admin role with wildcard operational permissions (NOT admin/super_admin role name)
        op_role = db.query(m.CustomRole).filter_by(name="tenant_operator").first()
        if not op_role:
            db.add(m.CustomRole(name="tenant_operator", display_name="Tenant Operator", privileges=["*"], created_by="test"))
            db.flush()

        def _seed_tenant(tag: str) -> dict:
            org = m.Organization(code=f"ORG-{tag}", name=f"{tag} SENTINEL CORP", domain=f"{tag.lower()}.local", tax_id=f"TAX-{tag}")
            db.add(org)
            db.flush()

            site = m.Site(organization_id=org.id, code=f"SITE-{tag}", name=f"{tag} SENTINEL SITE", country="Germany")
            db.add(site)
            db.flush()

            loc = m.Location(organization_id=org.id, site_id=site.id, name=f"{tag}-BAY-01")
            loc2 = m.Location(organization_id=org.id, site_id=site.id, name=f"{tag}-BAY-02")
            db.add_all([loc, loc2])
            db.flush()

            cc = m.CostCentre(organization_id=org.id, code=f"CC-{tag}", name=f"{tag} SENTINEL CC", budget_annual=50000.0, budget_spent=1000.0)
            db.add(cc)
            db.flush()

            email = f"{tag.lower()}_op@cmms.test"
            user = m.User(
                name=f"{tag} SENTINEL USER",
                full_name=f"{tag} SENTINEL USER",
                username=f"{tag.lower()}_op",
                email=email,
                password_hash=hash_password("Sweep@123"),
                role="tenant_operator",
                organization_id=org.id,
                site_id=site.id,
                status="active",
            )
            db.add(user)
            db.flush()

            shift = m.Shift(organization_id=org.id, site_id=site.id, code=f"SHF-{tag}", name=f"{tag} Shift A", start_time="06:00", end_time="14:00")
            db.add(shift)
            db.flush()

            prof = m.TechnicianProfile(organization_id=org.id, site_id=site.id, user_id=user.id, employee_code=f"EMP-{tag}", shift_id=shift.id)
            db.add(prof)

            wh = m.Warehouse(organization_id=org.id, site_id=site.id, code=f"WH-{tag}", name=f"{tag} Warehouse", location_area=loc.name)
            wh2 = m.Warehouse(organization_id=org.id, site_id=site.id, code=f"WH2-{tag}", name=f"{tag} Substore", location_area=loc2.name)
            db.add_all([wh, wh2])
            db.flush()

            part = m.SparePart(organization_id=org.id, sku=f"SKU-{tag}-01", name=f"{tag} SENTINEL PART", stock=10, min_level=2, max_level=20, vendor=f"VND-{tag} Name", unit_cost=125.0)
            db.add(part)
            db.flush()

            stock = m.InventoryStock(organization_id=org.id, site_id=site.id, warehouse_id=wh.id, part_id=part.id, on_hand=10, reserved_qty=0, bin_code=f"BIN-{tag}")
            db.add(stock)
            db.flush()

            tx = m.InventoryTransaction(organization_id=org.id, site_id=site.id, tx_type="stock_in", part_id=part.id, warehouse_id=wh.id, qty=10, reference=f"REF-{tag}", notes=f"{tag} opening", performed_by=user.name)
            db.add(tx)

            asset = m.Asset(
                organization_id=org.id,
                site_id=site.id,
                code=f"AST-{tag}-01",
                name=f"{tag} SENTINEL COMPRESSOR",
                tier="asset",
                criticality="B",
                category="Utilities",
                utility_type="compressor",
                is_movable=True,
                location_id=loc.id,
                cost_centre_id=cc.id,
            )
            db.add(asset)
            db.flush()

            bom = m.BOMItem(organization_id=org.id, asset_id=asset.id, part_id=part.id, qty_recommended=1, notes=f"{tag} BOM")
            vendor = m.Vendor(organization_id=org.id, code=f"VND-{tag}", name=f"{tag} SENTINEL VENDOR")
            db.add_all([bom, vendor])
            db.flush()

            contract = m.Contract(
                organization_id=org.id,
                site_id=site.id,
                contract_number=f"AMC-{tag}-01",
                asset_id=asset.id,
                vendor_id=vendor.id,
                vendor_name=vendor.name,
                contract_type="annual_amc",
                start_date=date.today() - timedelta(days=10),
                end_date=date.today() + timedelta(days=15),
                cost=5000.0,
            )
            plan = m.MaintenancePlan(
                organization_id=org.id,
                site_id=site.id,
                code=f"PM-{tag}-01",
                asset_id=asset.id,
                title=f"{tag} SENTINEL PM",
                trigger_type="calendar",
                interval_days=30,
                next_due_date=date.today() + timedelta(days=15),
                assigned_to=user.id,
            )
            pr = m.PurchaseRequest(
                organization_id=org.id,
                site_id=site.id,
                pr_number=f"PR-{tag}-01",
                part_id=part.id,
                qty=4,
                estimated_cost=500.0,
                vendor=vendor.name,
                requested_by=user.id,
            )
            doc = m.AssetDocument(
                organization_id=org.id,
                site_id=site.id,
                asset_id=asset.id,
                title=f"{tag} SENTINEL MANUAL",
                doc_type="manual",
                filename=f"{tag.lower()}_manual.pdf",
                uploaded_by=user.name,
            )
            sop = m.SOPDocument(
                organization_id=org.id,
                site_id=site.id,
                sop_code=f"SOP-{tag}-01",
                title=f"{tag} SENTINEL SOP",
                asset_id=asset.id,
                author_name=user.name,
            )
            sensor = m.IoTSensor(
                organization_id=org.id,
                site_id=site.id,
                sensor_code=f"SNS-{tag}-01",
                name=f"{tag} SENTINEL SENSOR",
                asset_id=asset.id,
                metric="temperature",
                unit="C",
                warning_threshold=70.0,
                critical_threshold=90.0,
                last_value=65.0,
                last_seen_at=utcnow(),
            )
            reading = m.ConditionReading(
                organization_id=org.id,
                site_id=site.id,
                asset_id=asset.id,
                metric="temperature",
                value=65.0,
                unit="C",
                recorded_by=user.name,
            )
            meter = m.UtilityMeterReading(
                organization_id=org.id,
                site_id=site.id,
                asset_id=asset.id,
                utility_type="compressor",
                meter_name=f"{tag} Meter",
                reading_value=500.0,
                recorded_by=user.name,
            )
            cal = m.Calibration(
                organization_id=org.id,
                site_id=site.id,
                asset_id=asset.id,
                last_calibrated_date=date.today() - timedelta(days=30),
                next_due_date=date.today() + timedelta(days=20),
                calibrated_by=user.name,
                certificate_number=f"CAL-{tag}-01",
                result="pass",
            )
            req = m.MaintenanceRequest(
                organization_id=org.id,
                site_id=site.id,
                req_number=f"REQ-{tag}-01",
                asset_id=asset.id,
                title=f"{tag} SENTINEL REQUEST",
                requested_by=user.id,
            )
            job = m.Job(
                organization_id=org.id,
                site_id=site.id,
                wo_number=f"WO-{tag}-01",
                type="repair",
                din_type="repair",
                asset_id=asset.id,
                title=f"{tag} SENTINEL WO",
                status="created",
                created_by=user.id,
                assigned_to=user.id,
                cost_centre_id=cc.id,
            )
            transfer = m.Transfer(
                organization_id=org.id,
                site_id=site.id,
                asset_id=asset.id,
                to_location_id=loc2.id,
                requested_by=user.id,
                reason=f"{tag} SENTINEL TRANSFER",
            )
            db.add_all([contract, plan, pr, doc, sop, sensor, reading, meter, cal, req, job, transfer])
            db.flush()

            alert = m.SensorAlert(
                organization_id=org.id,
                site_id=site.id,
                sensor_id=sensor.id,
                asset_id=asset.id,
                severity="critical",
                metric="temperature",
                value=95.0,
                threshold=90.0,
                message=f"{tag} SENTINEL ALERT",
                job_id=job.id,
            )
            step = m.WorkOrderChecklist(organization_id=org.id, job_id=job.id, step_number=1, task_description=f"{tag} check")
            loto = m.WorkOrderLOTO(organization_id=org.id, job_id=job.id, step_number=1, hazard_description=f"{tag} loto")
            assign = m.WorkOrderAssignment(organization_id=org.id, job_id=job.id, user_id=user.id, shift_id=shift.id, role_in_job="lead")
            jpart = m.JobPart(organization_id=org.id, job_id=job.id, part_id=part.id, warehouse_id=wh.id, qty=1, unit_cost=part.unit_cost)
            aud = m.AuditLog(organization_id=org.id, user_name=user.name, action="sweep_seed", entity="asset", entity_id=asset.id, detail=f"{tag} SENTINEL AUDIT")
            notif = m.Notification(organization_id=org.id, user_id=user.id, message=f"{tag} SENTINEL NOTIF")
            sched = m.ReportSchedule(organization_id=org.id, recipient_email=f"rep_{tag.lower()}@cmms.test", frequency="weekly", report_type="breakdown", created_by=user.id)
            db.add_all([alert, step, loto, assign, jpart, aud, notif, sched])
            db.commit()

            return {
                "tag": tag,
                "email": email,
                "org_id": org.id,
                "site_id": site.id,
                "loc_id": loc.id,
                "loc2_id": loc2.id,
                "cc_id": cc.id,
                "user_id": user.id,
                "shift_id": shift.id,
                "wh_id": wh.id,
                "wh2_id": wh2.id,
                "part_id": part.id,
                "asset_id": asset.id,
                "asset_code": asset.code,
                "vendor_id": vendor.id,
                "contract_id": contract.id,
                "plan_id": plan.id,
                "pr_id": pr.id,
                "doc_id": doc.id,
                "sop_id": sop.id,
                "sensor_id": sensor.id,
                "sensor_code": sensor.sensor_code,
                "alert_id": alert.id,
                "cal_id": cal.id,
                "req_id": req.id,
                "job_id": job.id,
                "step_id": step.id,
                "assign_id": assign.id,
                "jp_id": jpart.id,
                "transfer_id": transfer.id,
                "schedule_id": sched.id,
            }

        run_id = uuid.uuid4().hex[:5].upper()
        org_a = _seed_tenant(f"OA{run_id}")
        org_b = _seed_tenant(f"OB{run_id}")

        null_email = f"nullorg_{run_id.lower()}@cmms.test"
        null_org_user = m.User(
            name="Null Org Worker",
            full_name="Null Org Worker",
            username=f"nullorg_{run_id.lower()}",
            email=null_email,
            password_hash=hash_password("NullOrg@123"),
            role="technician",
            organization_id=None,
            status="active",
        )
        db.add(null_org_user)
        db.commit()
    finally:
        db.close()

    return {
        "org_a": org_a,
        "org_b": org_b,
        "headers_a": login(client, org_a["email"], "Sweep@123"),
        "headers_b": login(client, org_b["email"], "Sweep@123"),
        "headers_null_org": login(client, null_email, "NullOrg@123"),
    }


def test_all_registered_routes_classified_for_tenancy():
    """Fail immediately if a new route is added without explicit tenancy classification."""
    discovered = set()
    for route in app.routes:
        if not isinstance(route, APIRoute):
            continue
        if route.path == "/health" or route.path.startswith("/api/") or route.path.startswith("/uploads/"):
            for method in route.methods:
                if method in ("GET", "POST", "PUT", "PATCH", "DELETE"):
                    discovered.add((method, route.path))

    known = GLOBAL_ALLOWLIST_ROUTES | TENANT_SCOPED_ROUTES
    unclassified = sorted(discovered - known)
    stale = sorted(known - discovered)
    assert not unclassified, f"Unclassified API routes detected (add tenant scoping & register in test_tenant_sweep.py): {unclassified}"
    assert not stale, f"Stale route entries no longer present in app: {stale}"


def test_route_sweep_get_and_detail_isolation(client, two_tenant_fixture):
    """ORG-B user sweeping ALL GET routes never receives ORG-A sentinels and gets 404/403 on ORG-A IDs."""
    org_a = two_tenant_fixture["org_a"]
    org_b = two_tenant_fixture["org_b"]
    hb = two_tenant_fixture["headers_b"]

    t = org_a["tag"]
    orga_sentinels = [
        f"{t} SENTINEL",
        f"ORG-{t}",
        org_a["asset_code"],
        f"WO-{t}-01",
        f"SKU-{t}-01",
        f"AMC-{t}-01",
        f"PM-{t}-01",
        f"PR-{t}-01",
        f"REQ-{t}-01",
        f"WH-{t}",
        f"SNS-{t}-01",
        f"VND-{t}",
        f"SOP-{t}-01",
        f"CAL-{t}-01",
        f"CC-{t}",
        f"SHF-{t}",
        f"SITE-{t}",
    ]

    path_params_a = {
        "org_id": org_a["org_id"],
        "site_id": org_a["site_id"],
        "asset_id": org_a["asset_id"],
        "code": org_a["asset_code"],
        "plan_id": org_a["plan_id"],
        "job_id": org_a["job_id"],
        "user_id": org_a["user_id"],
        "id": org_a["cal_id"],
        "req_id": org_a["req_id"],
        "sop_id": org_a["sop_id"],
    }

    for method, path in sorted(TENANT_SCOPED_ROUTES):
        if method != "GET":
            continue

        # 1. Parameterized GET with ORG-A resource ID -> must return 404 (or 403) and leak no sentinels
        if "{" in path:
            resolved = path.format(**path_params_a)
            res = client.get(resolved, headers=hb)
            assert res.status_code in (403, 404), f"GET {resolved} leaked ORG-A resource with status {res.status_code}: {res.text}"
            for tok in orga_sentinels:
                assert tok not in res.text, f"GET {resolved} error body leaked {tok}"
            continue

        # 2. Collection / aggregate / export GET -> must return 200 or 403, NEVER contain ORG-A sentinels
        res = client.get(path, headers=hb)
        assert res.status_code in (200, 403), f"Unexpected status {res.status_code} on GET {path}: {res.text}"
        if res.status_code == 200:
            body_text = res.text
            for tok in orga_sentinels:
                assert tok not in body_text, f"Collection/Aggregate GET {path} leaked ORG-A sentinel '{tok}'!"

    # Also test query-param asset_id / warehouse_id / job_id cross-tenant injection -> 404
    for q_url in [
        f"/api/plans?asset_id={org_a['asset_id']}",
        f"/api/plans/calendar?asset_id={org_a['asset_id']}",
        f"/api/jobs?asset_id={org_a['asset_id']}",
        f"/api/technicians?job_id={org_a['job_id']}",
        f"/api/inventory/stock?warehouse_id={org_a['wh_id']}",
        f"/api/inventory/transactions?part_id={org_a['part_id']}",
        f"/api/condition/readings?asset_id={org_a['asset_id']}",
        f"/api/iot/sensors?asset_id={org_a['asset_id']}",
        f"/api/iot/dashboard?sensor_id={org_a['sensor_id']}",
        f"/api/documents?asset_id={org_a['asset_id']}",
        f"/api/sops?asset_id={org_a['asset_id']}",
        f"/api/reports/downtime?asset_id={org_a['asset_id']}",
        f"/api/reports/mtbf?asset_id={org_a['asset_id']}",
        f"/api/reports/breakdown-analysis?asset_id={org_a['asset_id']}",
        f"/api/calibrations?asset_id={org_a['asset_id']}",
        f"/api/requests?asset_id={org_a['asset_id']}",
        f"/api/breakdowns?asset_id={org_a['asset_id']}",
        f"/api/sites?organization_id={org_a['org_id']}",
    ]:
        r = client.get(q_url, headers=hb)
        if q_url.startswith("/api/sites"):
            assert r.status_code == 200
            assert all(s["organization_id"] == org_b["org_id"] for s in r.json())
        else:
            assert r.status_code == 404, f"Query param cross-tenant check failed on {q_url}: {r.status_code} {r.text}"


def test_route_sweep_mutations_reject_org_a_targets(client, two_tenant_fixture):
    """ORG-B non-admin PUT/PATCH/DELETE on ORG-A IDs and POST referencing ORG-A IDs are rejected (404/403)."""
    org_a = two_tenant_fixture["org_a"]
    org_b = two_tenant_fixture["org_b"]
    hb = two_tenant_fixture["headers_b"]

    mutating_cases = [
        # PUT / PATCH / DELETE targeting ORG-A IDs -> expect 404 or 403
        ("PUT", f"/api/organizations/{org_a['org_id']}", {"json": {"name": "Hijacked"}}),
        ("PUT", f"/api/sites/{org_a['site_id']}", {"json": {"name": "Hijacked Site"}}),
        ("PUT", f"/api/plans/{org_a['plan_id']}", {"json": {"title": "Hijacked PM"}}),
        ("PUT", f"/api/jobs/{org_a['job_id']}/reschedule", {"json": {"estimated_hours": 5}}),
        ("PATCH", f"/api/jobs/{org_a['job_id']}", {"json": {"title": "Hijacked WO"}}),
        ("PUT", f"/api/jobs/{org_a['job_id']}/assign", {"json": {"assigned_to": org_b["user_id"]}}),
        ("PUT", f"/api/jobs/{org_a['job_id']}/work", {"json": {"breakdown_reason": "Tampered"}}),
        ("DELETE", f"/api/jobs/{org_a['job_id']}/assignments/{org_a['assign_id']}", {}),
        ("DELETE", f"/api/jobs/{org_a['job_id']}/parts/{org_a['jp_id']}", {}),
        ("DELETE", f"/api/reports/schedules/{org_a['schedule_id']}", {}),
        ("PUT", f"/api/technicians/{org_a['user_id']}", {"json": {"availability": "busy"}}),
        ("PUT", f"/api/iot/sensors/{org_a['sensor_id']}", {"json": {"critical_threshold": 999}}),
        ("PUT", f"/api/vendors/{org_a['vendor_id']}", {"json": {"name": "Hijacked Vendor"}}),
        ("PUT", f"/api/cost-centres/{org_a['cc_id']}", {"json": {"budget_annual": 1.0}}),
        ("PUT", f"/api/admin/users/{org_a['user_id']}", {"json": {"name": "Hijacked User"}}),
        ("PUT", f"/api/admin/users/{org_a['user_id']}/unlock", {}),
        ("PUT", f"/api/admin/users/{org_a['user_id']}/status", {"json": {"status": "inactive"}}),
        ("DELETE", f"/api/admin/users/{org_a['user_id']}", {}),
        ("PUT", f"/api/calibrations/{org_a['cal_id']}", {"json": {"result": "fail"}}),
        ("PUT", f"/api/assets/{org_a['asset_id']}", {"json": {"name": "Hijacked Asset"}}),
        ("PUT", f"/api/breakdowns/{org_a['job_id']}/rca", {"json": {"breakdown_reason": "Tampered"}}),
        # POST actions / creates targeting or referencing ORG-A IDs -> expect 404 or 403
        ("POST", "/api/hierarchy/nodes", {"json": {"name": "Cross Node", "parent_id": org_a["asset_id"], "location_id": org_a["loc_id"]}}),
        ("POST", "/api/assets", {"json": {"name": "Cross Asset", "location_id": org_a["loc_id"]}}),
        ("POST", "/api/plans/evaluate-triggers", {"json": {"asset_id": org_a["asset_id"]}}),
        ("POST", "/api/plans", {"json": {"asset_id": org_a["asset_id"], "title": "Cross PM"}}),
        ("POST", f"/api/assets/{org_a['asset_id']}/running-hours", {"json": {"running_hours": 100}}),
        ("POST", f"/api/plans/{org_a['plan_id']}/trigger", {}),
        ("POST", "/api/jobs", {"json": {"asset_id": org_a["asset_id"], "title": "Cross Job"}}),
        ("POST", f"/api/jobs/{org_a['job_id']}/loto/sign", {"json": {}}),
        ("POST", f"/api/jobs/{org_a['job_id']}/checklists/{org_a['step_id']}/toggle", {"json": {"completed": True}}),
        ("POST", f"/api/jobs/{org_a['job_id']}/action/send", {"json": {}}),
        ("POST", f"/api/jobs/{org_a['job_id']}/assignments", {"json": {"user_id": org_b["user_id"]}}),
        ("POST", f"/api/jobs/{org_b['job_id']}/assignments", {"json": {"user_id": org_a["user_id"]}}),
        ("POST", "/api/shifts", {"json": {"code": "SHF-X", "name": "Cross Shift", "site_id": org_a["site_id"]}}),
        ("POST", f"/api/jobs/{org_a['job_id']}/parts", {"json": {"part_id": org_a["part_id"], "qty": 1}}),
        ("POST", f"/api/jobs/{org_b['job_id']}/parts", {"json": {"part_id": org_a["part_id"], "qty": 1}}),
        ("POST", f"/api/jobs/{org_a['job_id']}/parts/{org_a['jp_id']}/return", {}),
        ("POST", f"/api/jobs/{org_a['job_id']}/photos", {"files": {"file": ("x.jpg", b"abc", "image/jpeg")}}),
        ("POST", "/api/warehouses", {"json": {"code": "WH-CROSS", "name": "Cross WH", "site_id": org_a["site_id"]}}),
        ("POST", "/api/inventory/transfer", {"json": {"part_id": org_a["part_id"], "from_warehouse_id": org_a["wh_id"], "to_warehouse_id": org_b["wh_id"], "qty": 1}}),
        ("POST", "/api/parts", {"json": {"sku": "SKU-CROSS-1", "name": "Cross Part", "warehouse_id": org_a["wh_id"]}}),
        ("POST", f"/api/parts/{org_a['part_id']}/stock", {"json": {"qty": 1}}),
        ("POST", f"/api/assets/{org_a['asset_id']}/bom", {"json": {"part_id": org_b["part_id"]}}),
        ("POST", f"/api/assets/{org_b['asset_id']}/bom", {"json": {"part_id": org_a["part_id"]}}),
        ("POST", "/api/procurement/requests", {"json": {"part_id": org_a["part_id"], "qty": 2}}),
        ("POST", f"/api/procurement/requests/{org_a['pr_id']}/action/approve", {}),
        ("POST", "/api/condition/readings", {"json": {"asset_id": org_a["asset_id"], "metric": "temperature", "value": 55.0}}),
        ("POST", "/api/utilities/meters", {"json": {"asset_id": org_a["asset_id"], "reading_value": 100.0}}),
        ("POST", "/api/iot/sensors", {"json": {"sensor_code": "SNS-X-1", "name": "Cross Sns", "asset_id": org_a["asset_id"], "metric": "temp"}}),
        ("POST", "/api/iot/ingest", {"json": {"sensor_code": org_a["sensor_code"], "value": 99.0}}),
        ("POST", f"/api/iot/alerts/{org_a['alert_id']}/action/acknowledge", {}),
        ("POST", f"/api/assets/{org_a['asset_id']}/documents", {"files": {"file": ("x.pdf", b"pdf", "application/pdf")}, "data": {"title": "Cross Doc"}}),
        ("POST", "/api/documents", {"files": {"file": ("x.pdf", b"pdf", "application/pdf")}, "data": {"asset_id": str(org_a["asset_id"]), "title": "Cross Doc"}}),
        ("POST", "/api/sops", {"json": {"sop_code": "SOP-CROSS", "title": "Cross SOP", "asset_id": org_a["asset_id"]}}),
        ("POST", f"/api/sops/{org_a['sop_id']}/action/approve", {}),
        ("POST", "/api/contracts", {"json": {"asset_id": org_a["asset_id"], "vendor_name": "Cross", "contract_type": "warranty", "start_date": "2026-01-01", "end_date": "2027-01-01"}}),
        ("POST", f"/api/assets/{org_a['asset_id']}/transfer", {"json": {"to_location_id": org_a["loc2_id"]}}),
        ("POST", f"/api/transfers/{org_a['transfer_id']}/approve", {}),
        ("POST", "/api/calibrations", {"json": {"asset_id": org_a["asset_id"], "last_calibrated_date": "2026-01-01", "next_due_date": "2027-01-01", "calibrated_by": "X", "certificate_number": "C-1"}}),
        ("POST", "/api/requests", {"json": {"asset_id": org_a["asset_id"], "title": "Cross Req"}}),
        ("POST", f"/api/requests/{org_a['req_id']}/photo", {"files": {"file": ("x.jpg", b"img", "image/jpeg")}}),
        ("POST", f"/api/requests/{org_a['req_id']}/convert", {"json": {"priority": "high"}}),
        ("POST", f"/api/requests/{org_a['req_id']}/reject", {"json": {"reason": "Cross reject"}}),
    ]

    for method, url, kwargs in mutating_cases:
        res = client.request(method, url, headers=hb, **kwargs)
        assert res.status_code in (403, 404), f"{method} {url} succeeded or leaked ({res.status_code}): {res.text}"


def test_auto_stamp_ignores_client_organization_id(client, two_tenant_fixture):
    """Non-admin CREATE endpoints ignore client-supplied organization_id and stamp caller's org."""
    org_a = two_tenant_fixture["org_a"]
    org_b = two_tenant_fixture["org_b"]
    hb = two_tenant_fixture["headers_b"]
    uid = uuid.uuid4().hex[:6].upper()

    r_part = client.post(
        "/api/parts",
        headers=hb,
        json={"sku": f"SKU-STAMP-{uid}", "name": "Auto Stamped Part", "stock": 2, "organization_id": org_a["org_id"]},
    )
    assert r_part.status_code == 201, r_part.text
    part_id = r_part.json()["id"]

    r_site = client.post(
        "/api/sites",
        headers=hb,
        json={"organization_id": org_a["org_id"], "code": f"SITE-STAMP-{uid}", "name": "Stamped B Site"},
    )
    assert r_site.status_code == 201, r_site.text
    assert r_site.json()["organization_id"] == org_b["org_id"]

    # ORG-A must NOT see the part created by ORG-B even though ORG-A id was passed in body
    assert client.post(f"/api/parts/{part_id}/stock", headers=two_tenant_fixture["headers_a"], json={"qty": 1}).status_code == 404


def test_null_org_non_admin_fails_closed_403_and_admin_sees_both(client, admin, two_tenant_fixture):
    """Non-admin with organization_id NULL gets 403 everywhere; admin retains cross-org visibility."""
    h_null = two_tenant_fixture["headers_null_org"]
    org_a = two_tenant_fixture["org_a"]
    org_b = two_tenant_fixture["org_b"]

    for url in [
        "/api/me",
        "/api/assets",
        "/api/jobs",
        "/api/plans",
        "/api/parts",
        "/api/dashboard",
        "/api/notifications",
        "/api/requests",
    ]:
        r = client.get(url, headers=h_null)
        assert r.status_code == 403, f"NULL-org user did not receive 403 on GET {url}: {r.status_code} {r.text}"

    # Admin sees records from BOTH ORG-A and ORG-B
    admin_asset_ids = {a["id"] for a in client.get("/api/assets", headers=admin).json()}
    admin_job_ids = {j["id"] for j in client.get("/api/jobs", headers=admin).json()}
    assert org_a["asset_id"] in admin_asset_ids and org_b["asset_id"] in admin_asset_ids
    assert org_a["job_id"] in admin_job_ids and org_b["job_id"] in admin_job_ids
