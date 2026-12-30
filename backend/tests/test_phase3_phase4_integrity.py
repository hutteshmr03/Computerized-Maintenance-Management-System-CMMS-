"""Dedicated regression tests for CMMS Phase 3 (Issues 1-6) and Phase 4 (Issues 7-10)."""
from datetime import date, datetime, timedelta
from pathlib import Path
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
from app.db import SessionLocal, normalize_database_url


DEMO_ADMIN = ("superadmin@cmms.test", "SuperAdmin@123")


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
    """Create an isolated organization with users, locations, warehouse, cost centre, and asset."""
    sa_hdr = login(client, *DEMO_ADMIN)
    tag = uuid.uuid4().hex[:6].upper()
    org = client.post(
        "/api/organizations",
        headers=sa_hdr,
        json={"code": f"ZP3{tag}", "name": f"Z_P34 Org {tag}"},
    ).json()
    org_id = org["id"]
    _CREATED_ORG_IDS.append(org_id)
    site = client.post(
        "/api/sites",
        headers=sa_hdr,
        json={"organization_id": org_id, "code": f"ZPS{tag}", "name": f"Z_P34 Site {tag}"},
    ).json()
    site_id = site["id"]

    with SessionLocal() as db:
        from app.security import hash_password

        pw = hash_password("Pass@12345")
        loc_a = db.scalar(select(m.Location).where(m.Location.organization_id == org_id, m.Location.site_id == site_id))
        if not loc_a:
            loc_a = m.Location(organization_id=org_id, site_id=site_id, name=f"Z_P34 BayA {tag}")
            db.add(loc_a)
            db.flush()
        loc_b = m.Location(organization_id=org_id, site_id=site_id, name=f"Z_P34 BayB {tag}")
        loc_c = m.Location(organization_id=org_id, site_id=site_id, name=f"Z_P34 BayC {tag}")
        db.add_all([loc_b, loc_c])
        db.flush()

        wh = m.Warehouse(organization_id=org_id, site_id=site_id, code=f"WH-{tag}", name=f"WH {tag}")
        cc = m.CostCentre(organization_id=org_id, code=f"CC-{tag}", name=f"CC {tag}", budget_annual=50000.0)
        db.add_all([wh, cc])

        u_adm = m.User(organization_id=org_id, site_id=site_id, name=f"P34 Admin {tag}", email=f"p34_adm_{tag.lower()}@cmms.test", password_hash=pw, role="admin")
        u_mgr = m.User(organization_id=org_id, site_id=site_id, name=f"P34 Manager {tag}", email=f"p34_mgr_{tag.lower()}@cmms.test", password_hash=pw, role="maintenance_manager")
        u_eng = m.User(organization_id=org_id, site_id=site_id, name=f"P34 Engineer {tag}", email=f"p34_eng_{tag.lower()}@cmms.test", password_hash=pw, role="maintenance_engineer")
        u_tech = m.User(organization_id=org_id, site_id=site_id, name=f"P34 Tech1 {tag}", email=f"p34_tech1_{tag.lower()}@cmms.test", password_hash=pw, role="technician")
        u_tech2 = m.User(organization_id=org_id, site_id=site_id, name=f"P34 Tech2 {tag}", email=f"p34_tech2_{tag.lower()}@cmms.test", password_hash=pw, role="technician")
        db.add_all([u_adm, u_mgr, u_eng, u_tech, u_tech2])
        db.flush()
        db.commit()

        loc_a_id, loc_a_name = loc_a.id, loc_a.name
        loc_b_id, loc_b_name = loc_b.id, loc_b.name
        loc_c_id, loc_c_name = loc_c.id, loc_c.name
        wh_id, cc_id = wh.id, cc.id
        adm_id, adm_email = u_adm.id, u_adm.email
        mgr_id, mgr_email = u_mgr.id, u_mgr.email
        eng_id, eng_email = u_eng.id, u_eng.email
        tech_id, tech_email = u_tech.id, u_tech.email
        tech2_id, tech2_email = u_tech2.id, u_tech2.email

    return {
        "org_id": org_id,
        "site_id": site_id,
        "loc_a": loc_a_id,
        "loc_a_name": loc_a_name,
        "loc_b": loc_b_id,
        "loc_b_name": loc_b_name,
        "loc_c": loc_c_id,
        "loc_c_name": loc_c_name,
        "wh_id": wh_id,
        "cc_id": cc_id,
        "sa": sa_hdr,
        "adm_id": adm_id,
        "adm": login(client, adm_email, "Pass@12345"),
        "mgr_id": mgr_id,
        "mgr": login(client, mgr_email, "Pass@12345"),
        "eng_id": eng_id,
        "eng": login(client, eng_email, "Pass@12345"),
        "tech_id": tech_id,
        "tech": login(client, tech_email, "Pass@12345"),
        "tech2_id": tech2_id,
        "tech2": login(client, tech2_email, "Pass@12345"),
    }


def _seed_asset(db, env, name: str, install_date: date = date(2024, 1, 1), is_movable: bool = True) -> m.Asset:
    a = m.Asset(
        organization_id=env["org_id"],
        site_id=env["site_id"],
        location_id=env["loc_a"],
        code=f"AST-{uuid.uuid4().hex[:6].upper()}",
        name=name,
        tier="asset",
        criticality="B",
        status="operational",
        install_date=install_date,
        requires_calibration=False,
        is_movable=is_movable,
    )
    db.add(a)
    db.flush()
    return a


# =====================================================================
# PHASE 3 — ISSUE 1: CROSS-YEAR BREAKDOWN DOWNTIME
# =====================================================================
def test_p3_issue1_cross_year_and_multiyear_downtime_and_no_double_counting(client):
    env = _new_org_env(client)
    with SessionLocal() as db:
        a = _seed_asset(db, env, "CrossYear CNC", install_date=date(2024, 1, 1))
        # Dec 31 2024 22:00 -> Jan 1 2025 10:00 (2h in 2024 leap year, 10h in 2025)
        j1 = m.Job(
            organization_id=env["org_id"],
            site_id=env["site_id"],
            wo_number=f"WO-CY1-{uuid.uuid4().hex[:5]}",
            type="repair",
            din_type="repair",
            asset_id=a.id,
            title="New Year Breakdown",
            status="completed",
            created_by=env["tech_id"],
            assigned_to=env["tech_id"],
            breakdown_start_at=datetime(2024, 12, 31, 22, 0),
            breakdown_end_at=datetime(2025, 1, 1, 10, 0),
            start_time=datetime(2024, 12, 31, 22, 0),
            end_time=datetime(2025, 1, 1, 10, 0),
            labour_hours=4.0,
            labour_rate=100.0,
            contractor_invoice_amount=250.0,
            created_at=datetime(2024, 12, 31, 22, 0),
        )
        # Midnight boundary: ends exactly at 2025-01-01 00:00 -> 2h in 2024, 0h in 2025
        j_mid = m.Job(
            organization_id=env["org_id"],
            site_id=env["site_id"],
            wo_number=f"WO-MID-{uuid.uuid4().hex[:5]}",
            type="repair",
            din_type="repair",
            asset_id=a.id,
            title="Midnight Exact Stop",
            status="completed",
            created_by=env["tech_id"],
            assigned_to=env["tech_id"],
            breakdown_start_at=datetime(2024, 12, 31, 20, 0),
            breakdown_end_at=datetime(2025, 1, 1, 0, 0),
            start_time=datetime(2024, 12, 31, 20, 0),
            end_time=datetime(2025, 1, 1, 0, 0),
            created_at=datetime(2024, 12, 31, 20, 0),
        )
        db.add_all([j1, j_mid])
        db.commit()

    with SessionLocal() as db:
        k24 = app_main._compute_en13306_kpis(db, None, year=2024, organization_id=env["org_id"], as_of=datetime(2026, 6, 1))
        k25 = app_main._compute_en13306_kpis(db, None, year=2025, organization_id=env["org_id"], as_of=datetime(2026, 6, 1))

    # 2024: [20:00..24:00) merged with [22:00..24:00) -> 4.0h downtime; leap year exposure = 8784h; failure_count = 2
    assert k24["scheduled_exposure_hours"] == 8784.0
    assert k24["downtime_hours"] == 4.0
    assert k24["failure_count"] == 2
    assert k24["total_cost"] == 650.0
    assert k24["maintenance_hours"] == 4.0
    assert k24["availability"] == round(((8784.0 - 4.0) / 8784.0) * 100.0, 1)

    # 2025: 10.0h downtime from Dec31->Jan1 breakdown, 0h from midnight stop; NOT double-counted in failure_count/cost/labour
    assert k25["scheduled_exposure_hours"] == 8760.0
    assert k25["downtime_hours"] == 10.0
    assert k25["failure_count"] == 0
    assert k25["total_cost"] == 0.0
    assert k25["maintenance_hours"] == 0.0
    assert k25["mttr_hours"] is None
    assert k25["availability"] == round(((8760.0 - 10.0) / 8760.0) * 100.0, 1)

    # Multi-year span (2024-12-31 12:00 -> 2026-01-01 06:00) allocates each year accurately
    with SessionLocal() as db:
        a2 = _seed_asset(db, env, "MultiYear Mill", install_date=date(2024, 1, 1))
        j_span = m.Job(
            organization_id=env["org_id"],
            site_id=env["site_id"],
            wo_number=f"WO-SPAN-{uuid.uuid4().hex[:5]}",
            type="repair",
            din_type="repair",
            asset_id=a2.id,
            title="Full 2025 Outage",
            status="completed",
            created_by=env["tech_id"],
            breakdown_start_at=datetime(2024, 12, 31, 12, 0),
            breakdown_end_at=datetime(2026, 1, 1, 6, 0),
            created_at=datetime(2024, 12, 31, 12, 0),
        )
        db.add(j_span)
        db.commit()
        k25_multi = app_main._compute_en13306_kpis(db, None, year=2025, organization_id=env["org_id"], as_of=datetime(2026, 6, 1))
        k26_multi = app_main._compute_en13306_kpis(db, None, year=2026, organization_id=env["org_id"], as_of=datetime(2026, 6, 1))

    assert k25_multi["downtime_hours"] == round(10.0 + 8760.0, 1)
    assert k26_multi["downtime_hours"] == 6.0


# =====================================================================
# PHASE 3 — ISSUE 2: ONGOING BREAKDOWNS & GENUINE EQUIPMENT DOWNTIME
# =====================================================================
def test_p3_issue2_ongoing_breakdowns_availability_and_exclusions(client):
    env = _new_org_env(client)
    as_of = datetime(2025, 1, 2, 0, 0)  # 24h into 2025
    with SessionLocal() as db:
        a1 = _seed_asset(db, env, "Ongoing Press 1", install_date=date(2025, 1, 1))
        a2 = _seed_asset(db, env, "Ongoing Press 2", install_date=date(2025, 1, 1))
        a3 = _seed_asset(db, env, "NoDowntime Lathe", install_date=date(2025, 1, 1))

        # Asset 1: completed breakdown 00:00..04:00 (4h) overlapping ongoing breakdown starting 02:00..open (22h) -> merged 24h!
        j_done = m.Job(
            organization_id=env["org_id"],
            site_id=env["site_id"],
            wo_number=f"WO-DN-{uuid.uuid4().hex[:5]}",
            type="repair",
            din_type="repair",
            asset_id=a1.id,
            title="Completed Stop",
            status="completed",
            created_by=env["tech_id"],
            breakdown_start_at=datetime(2025, 1, 1, 0, 0),
            breakdown_end_at=datetime(2025, 1, 1, 4, 0),
            created_at=datetime(2025, 1, 1, 0, 0),
        )
        j_open1 = m.Job(
            organization_id=env["org_id"],
            site_id=env["site_id"],
            wo_number=f"WO-OG1-{uuid.uuid4().hex[:5]}",
            type="repair",
            din_type="repair",
            asset_id=a1.id,
            title="Ongoing Overlap",
            status="in_progress",
            created_by=env["tech_id"],
            breakdown_start_at=datetime(2025, 1, 1, 2, 0),
            start_time=datetime(2025, 1, 1, 2, 0),
            created_at=datetime(2025, 1, 1, 2, 0),
        )
        # Asset 2: ongoing previous-year breakdown (2024-12-31 18:00 -> open at 2025-01-02 00:00 = 24h in 2025)
        j_open2 = m.Job(
            organization_id=env["org_id"],
            site_id=env["site_id"],
            wo_number=f"WO-OG2-{uuid.uuid4().hex[:5]}",
            type="repair",
            din_type="repair",
            asset_id=a2.id,
            title="Cross-Year Ongoing",
            status="approved",
            created_by=env["tech_id"],
            breakdown_start_at=datetime(2024, 12, 31, 18, 0),
            created_at=datetime(2024, 12, 31, 18, 0),
        )
        # Asset 3 non-downtime WOs that MUST NOT count:
        # - open repair with downtime_type == "none"
        # - open backlog repair with no breakdown_start_at / start_time
        # - cancelled / rejected repair with breakdown_start_at
        j_none = m.Job(
            organization_id=env["org_id"],
            site_id=env["site_id"],
            wo_number=f"WO-NON-{uuid.uuid4().hex[:5]}",
            type="repair",
            din_type="repair",
            asset_id=a3.id,
            title="Production Running",
            status="in_progress",
            downtime_type="none",
            created_by=env["tech_id"],
            breakdown_start_at=datetime(2025, 1, 1, 5, 0),
            start_time=datetime(2025, 1, 1, 5, 0),
            created_at=datetime(2025, 1, 1, 5, 0),
        )
        j_backlog = m.Job(
            organization_id=env["org_id"],
            site_id=env["site_id"],
            wo_number=f"WO-BKL-{uuid.uuid4().hex[:5]}",
            type="repair",
            din_type="repair",
            asset_id=a3.id,
            title="Planned Backlog Only",
            status="created",
            created_by=env["tech_id"],
            created_at=datetime(2025, 1, 1, 1, 0),
        )
        j_cancel = m.Job(
            organization_id=env["org_id"],
            site_id=env["site_id"],
            wo_number=f"WO-CAN-{uuid.uuid4().hex[:5]}",
            type="repair",
            din_type="repair",
            asset_id=a3.id,
            title="Cancelled Stop",
            status="cancelled",
            created_by=env["tech_id"],
            breakdown_start_at=datetime(2025, 1, 1, 0, 0),
            created_at=datetime(2025, 1, 1, 0, 0),
        )
        db.add_all([j_done, j_open1, j_open2, j_none, j_backlog, j_cancel])
        db.commit()

    with SessionLocal() as db:
        k25 = app_main._compute_en13306_kpis(db, None, year=2025, organization_id=env["org_id"], as_of=as_of)
        k26 = app_main._compute_en13306_kpis(db, None, year=2026, organization_id=env["org_id"], as_of=as_of)

    # Scheduled exposure in 2025 at as_of = 3 assets * 24h = 72h
    # Downtime: Asset 1 = 24h merged, Asset 2 = 24h ongoing capped at as_of, Asset 3 = 0h -> total 48h!
    assert k25["scheduled_exposure_hours"] == 72.0
    assert k25["downtime_hours"] == 48.0
    assert k25["availability"] == round(((72.0 - 48.0) / 72.0) * 100.0, 1)
    # Ongoing repairs must NOT pollute completed-repair MTTR (only j_done = 4.0h)
    assert k25["mttr_hours"] == 4.0
    # Future year 2026 must never count future downtime
    assert k26["scheduled_exposure_hours"] == 0.0
    assert k26["downtime_hours"] == 0.0
    assert k26["availability"] is None


# =====================================================================
# PHASE 3 — ISSUE 3: ZERO METER USAGE & MONOTONIC VALIDATION
# =====================================================================
def test_p3_issue3_zero_meter_usage_resets_and_mtbf_edge_cases(client):
    env = _new_org_env(client)
    with SessionLocal() as db:
        a1 = _seed_asset(db, env, "ZeroRun Pump", install_date=date(2024, 1, 1))
        a2 = _seed_asset(db, env, "Active Pump", install_date=date(2024, 1, 1))
        db.add_all([
            m.ConditionReading(organization_id=env["org_id"], asset_id=a1.id, metric="running_hours", value=60.0, unit="h", recorded_at=datetime(2024, 2, 1)),
            m.ConditionReading(organization_id=env["org_id"], asset_id=a1.id, metric="running_hours", value=60.0, unit="h", recorded_at=datetime(2024, 10, 1)),
            m.ConditionReading(organization_id=env["org_id"], asset_id=a2.id, metric="running_hours", value=100.0, unit="h", recorded_at=datetime(2024, 2, 1)),
            m.ConditionReading(organization_id=env["org_id"], asset_id=a2.id, metric="running_hours", value=100.0, unit="h", recorded_at=datetime(2024, 10, 1)),
        ])
        db.commit()

    # Valid zero delta across fleet: operating_hours = 0.0, basis = "recorded", 0 failures -> mtbf = None
    k0 = client.get("/api/reports/kpis?year=2024", headers=env["mgr"]).json()
    assert k0["operating_hours"] == 0.0
    assert k0["operating_hours_basis"] == "recorded"
    assert k0["mtbf_hours"] is None

    # Asset 1 has 0 delta + Asset 2 has 50h delta + 1 failure -> total recorded 50.0h, MTBF = 50.0
    with SessionLocal() as db:
        db.add(m.ConditionReading(organization_id=env["org_id"], asset_id=a2.id, metric="running_hours", value=150.0, unit="h", recorded_at=datetime(2024, 11, 1)))
        db.add(
            m.Job(
                organization_id=env["org_id"],
                site_id=env["site_id"],
                wo_number=f"WO-MT-{uuid.uuid4().hex[:5]}",
                type="repair",
                din_type="repair",
                asset_id=a2.id,
                title="Failure 1",
                status="completed",
                created_by=env["tech_id"],
                breakdown_start_at=datetime(2024, 6, 1, 10, 0),
                breakdown_end_at=datetime(2024, 6, 1, 12, 0),
                created_at=datetime(2024, 6, 1, 10, 0),
            )
        )
        db.commit()
    k50 = client.get("/api/reports/kpis?year=2024", headers=env["mgr"]).json()
    assert k50["operating_hours"] == 50.0
    assert k50["operating_hours_basis"] == "recorded"
    assert k50["mtbf_hours"] == 50.0

    # Decreasing / meter reset on a1 (60 -> 60 -> 10) must NOT fabricate recorded difference
    with SessionLocal() as db:
        db.add(m.ConditionReading(organization_id=env["org_id"], asset_id=a1.id, metric="running_hours", value=10.0, unit="h", recorded_at=datetime(2024, 12, 1)))
        db.commit()
    k_reset = client.get("/api/reports/kpis?year=2024", headers=env["mgr"]).json()
    assert k_reset["operating_hours_basis"] == "estimated"


# =====================================================================
# PHASE 3 — ISSUE 4: TECHNICIAN REASSIGNMENT & LEAD CONSISTENCY
# =====================================================================
def test_p3_issue4_reassignment_promotes_helper_and_preserves_sod(client):
    env = _new_org_env(client)
    ast = client.post("/api/assets", headers=env["sa"], json={"name": "Reassign Mill", "location_id": env["loc_a"], "requires_calibration": False}).json()
    wo = client.post("/api/jobs", headers=env["tech"], json={"asset_id": ast["id"], "type": "repair", "title": "Lead Sync WO"}).json()
    jid = wo["id"]

    # tech1 = lead, tech2 = helper
    assert client.post(f"/api/jobs/{jid}/assignments", headers=env["eng"], json={"user_id": env["tech_id"], "role_in_job": "lead"}).status_code == 201
    assert client.post(f"/api/jobs/{jid}/assignments", headers=env["eng"], json={"user_id": env["tech2_id"], "role_in_job": "helper"}).status_code == 201

    # Reassign directly to helper tech2 via PUT /assign -> tech2 becomes lead, tech1 becomes helper (NOT 0 leads!)
    r_put = client.put(f"/api/jobs/{jid}/assign", headers=env["mgr"], json={"assigned_to": env["tech2_id"]})
    assert r_put.status_code == 200 and r_put.json()["assigned_to"] == env["tech2_id"]
    assigns = client.get(f"/api/jobs/{jid}/assignments", headers=env["mgr"]).json()
    by_uid = {a["user_id"]: a for a in assigns}
    assert by_uid[env["tech2_id"]]["role_in_job"] == "lead"
    assert by_uid[env["tech_id"]]["role_in_job"] == "helper"

    # Reschedule back to tech1 via Gantt -> tech1 becomes lead, tech2 becomes helper, assigned_by_id = adm_id
    r_resched = client.put(f"/api/jobs/{jid}/reschedule", headers=env["adm"], json={"assigned_to": env["tech_id"]})
    assert r_resched.status_code == 200 and r_resched.json()["assigned_to"] == env["tech_id"]
    assert r_resched.json()["assigned_by_id"] == env["adm_id"]
    assigns2 = client.get(f"/api/jobs/{jid}/assignments", headers=env["mgr"]).json()
    leads2 = [a for a in assigns2 if a["role_in_job"] == "lead"]
    assert len(leads2) == 1 and leads2[0]["user_id"] == env["tech_id"]

    # Assigner (Admin) cannot self-approve! Another approver (Engineer) can.
    assert client.post(f"/api/jobs/{jid}/action/send", headers=env["tech"], json={}).status_code == 200
    assert client.post(f"/api/jobs/{jid}/action/approve", headers=env["adm"], json={}).status_code == 403
    assert client.post(f"/api/jobs/{jid}/action/approve", headers=env["eng"], json={}).status_code == 200


# =====================================================================
# PHASE 3 — ISSUE 5: HISTORICAL TRANSFER DESTINATION SNAPSHOT & MIGRATION
# =====================================================================
def test_p3_issue5_transfer_destination_snapshot_and_migration(client):
    env = _new_org_env(client)
    ast = client.post(
        "/api/assets",
        headers=env["sa"],
        json={"name": "Snapshot Cart", "is_movable": True, "location_id": env["loc_a"], "requires_calibration": False},
    ).json()

    tr = client.post(f"/api/assets/{ast['id']}/transfer", headers=env["eng"], json={"to_location_id": env["loc_b"], "reason": "Move BayB"}).json()
    assert client.post(f"/api/transfers/{tr['id']}/approve", headers=env["mgr"], json={}).status_code == 200

    # Rename destination location in DB (simulates location master rename after transfer)
    with SessionLocal() as db:
        loc_b_row = db.get(m.Location, env["loc_b"])
        loc_b_row.name = "Renamed Destination Bay"
        db.commit()

    listed = next(x for x in client.get("/api/transfers", headers=env["mgr"]).json() if x["id"] == tr["id"])
    assert listed["asset"]["from"] == env["loc_a_name"]
    assert listed["to"] == env["loc_b_name"]

    # Legacy unrecorded row missing to_location_name stays Unknown without guessing
    with SessionLocal() as db:
        leg = m.Transfer(
            organization_id=env["org_id"],
            site_id=env["site_id"],
            asset_id=ast["id"],
            from_location_id=env["loc_a"],
            from_location_name=env["loc_a_name"],
            to_location_id=env["loc_c"],
            to_location_name=None,
            status="rejected",
            requested_by=env["eng_id"],
            decided_by=env["mgr_id"],
            reason="Legacy missing dest",
        )
        db.add(leg)
        db.commit()
        leg_id = leg.id
    res_trs = client.get("/api/transfers", headers=env["mgr"])
    assert int(res_trs.headers.get("X-Unresolved-Legacy-Transfers", "0")) >= 1
    assert next(x for x in res_trs.json() if x["id"] == leg_id)["to"] == "Unknown"


def test_p3_issue5_alembic_0032_upgrade_downgrade_and_reconcile(monkeypatch):
    backend_dir = Path(__file__).resolve().parents[1]
    cfg = Config(str(backend_dir / "alembic.ini"))
    cfg.set_main_option("script_location", str(backend_dir / "alembic"))
    script = ScriptDirectory.from_config(cfg)
    heads = script.get_heads()
    assert len(heads) == 1
    assert any(rev.revision == "0032_transfer_dest_snapshot" for rev in script.walk_revisions())

    with tempfile.TemporaryDirectory() as tmpdir:
        db_url = normalize_database_url(str(Path(tmpdir) / "mig0032.db"))
        db_url = f"sqlite:///{Path(tmpdir) / 'mig0032.db'}"
        cfg.set_main_option("sqlalchemy.url", db_url)
        monkeypatch.setenv("DATABASE_URL", db_url)
        eng = create_engine(db_url)
        try:
            with eng.begin() as conn:
                conn.execute(text("CREATE TABLE locations (id INTEGER PRIMARY KEY, organization_id INTEGER, name VARCHAR(100))"))
                conn.execute(text("CREATE TABLE location_history (id INTEGER PRIMARY KEY, organization_id INTEGER, asset_id INTEGER, from_location VARCHAR(100), to_location VARCHAR(100), moved_at DATETIME)"))
                conn.execute(text("CREATE TABLE transfers (id INTEGER PRIMARY KEY, organization_id INTEGER, site_id INTEGER, asset_id INTEGER, from_location_id INTEGER, from_location_name VARCHAR(100), to_location_id INTEGER, status VARCHAR(20), requested_by INTEGER, decided_by INTEGER, reason TEXT, created_at DATETIME)"))
                conn.execute(text("INSERT INTO locations (id, organization_id, name) VALUES (1, 1, 'Bay A'), (2, 1, 'Bay B Renamed'), (3, 1, 'Bay C')"))
                # Historical approved transfer where destination Bay B was later renamed; LocationHistory preserves Bay B
                conn.execute(text("INSERT INTO transfers (id, organization_id, asset_id, from_location_id, from_location_name, to_location_id, status, requested_by, reason, created_at) VALUES (20, 1, 1, 1, 'Bay A', 2, 'approved', 1, 'L1', '2026-02-01 10:00:00')"))
                conn.execute(text("INSERT INTO location_history (id, organization_id, asset_id, from_location, to_location, moved_at) VALUES (20, 1, 1, 'Bay A', 'Bay B', '2026-02-01 11:00:00')"))
                # Rejected legacy transfer without LocationHistory stays NULL (Unknown) without guessing
                conn.execute(text("INSERT INTO transfers (id, organization_id, asset_id, from_location_id, from_location_name, to_location_id, status, requested_by, reason, created_at) VALUES (21, 1, 1, 1, 'Bay A', 3, 'rejected', 1, 'L2', '2026-03-01 10:00:00')"))

            command.stamp(cfg, "0031_transfer_from_location")
            command.upgrade(cfg, "0032_transfer_dest_snapshot")
            assert len(script.get_heads()) == 1
            command.upgrade(cfg, "head")
            cols = {c["name"] for c in sa_inspect(eng).get_columns("transfers")}
            assert "to_location_name" in cols
            with eng.connect() as conn:
                r20 = conn.execute(text("SELECT to_location_name FROM transfers WHERE id = 20")).fetchone()
                r21 = conn.execute(text("SELECT to_location_name FROM transfers WHERE id = 21")).fetchone()
                assert r20 == ("Bay B",)
                assert r21 == (None,)

            command.downgrade(cfg, "0031_transfer_from_location")
            cols_down = {c["name"] for c in sa_inspect(eng).get_columns("transfers")}
            assert "to_location_name" not in cols_down

            command.upgrade(cfg, "head")
            assert "to_location_name" in {c["name"] for c in sa_inspect(eng).get_columns("transfers")}
        finally:
            eng.dispose()
            app_main.configure_logging()


# =====================================================================
# PHASE 3 — ISSUE 6: GANTT UNCHANGED SAVE & DURATION PRESERVATION
# =====================================================================
def test_p3_issue6_gantt_reschedule_preserves_unchanged_end_and_span(client):
    env = _new_org_env(client)
    ast = client.post("/api/assets", headers=env["sa"], json={"name": "Schedule Lathe", "location_id": env["loc_a"], "requires_calibration": False}).json()
    wo = client.post("/api/jobs", headers=env["tech"], json={"asset_id": ast["id"], "type": "repair", "title": "Custom Span WO"}).json()
    jid = wo["id"]

    # Set explicit 8h span while estimated_hours = 4
    with SessionLocal() as db:
        j = db.get(m.Job, jid)
        j.scheduled_start = datetime(2027, 4, 1, 8, 0)
        j.scheduled_end = datetime(2027, 4, 1, 16, 0)
        j.estimated_hours = 4.0
        db.commit()

    # Save unchanged -> scheduled_end stays 16:00:00Z (NOT overwritten to 12:00:00Z!)
    r_same = client.put(
        f"/api/jobs/{jid}/reschedule",
        headers=env["adm"],
        json={"scheduled_start": "2027-04-01T08:00:00Z", "estimated_hours": 4.0},
    )
    assert r_same.status_code == 200
    assert r_same.json()["scheduled_end"] == "2027-04-01T16:00:00Z"

    # Empty unchanged payload -> also preserves 16:00:00Z
    r_empty = client.put(f"/api/jobs/{jid}/reschedule", headers=env["adm"], json={})
    assert r_empty.status_code == 200
    assert r_empty.json()["scheduled_end"] == "2027-04-01T16:00:00Z"

    # Move ONLY scheduled_start by +2h -> preserves 8h duration -> 18:00:00Z
    r_move = client.put(
        f"/api/jobs/{jid}/reschedule",
        headers=env["adm"],
        json={"scheduled_start": "2027-04-01T10:00:00Z"},
    )
    assert r_move.status_code == 200
    assert r_move.json()["scheduled_start"] == "2027-04-01T10:00:00Z"
    assert r_move.json()["scheduled_end"] == "2027-04-01T18:00:00Z"

    # Explicitly change estimated_hours to 6.0 -> updates scheduled_end to 16:00:00Z
    r_est = client.put(
        f"/api/jobs/{jid}/reschedule",
        headers=env["adm"],
        json={"estimated_hours": 6.0},
    )
    assert r_est.status_code == 200
    assert r_est.json()["scheduled_end"] == "2027-04-01T16:00:00Z"



# =====================================================================
# PHASE 4 — ISSUE 7: POST-CLOSURE RETURN API INTEGRITY & ISOLATION
# =====================================================================
def test_p4_issue7_post_closure_return_cost_credit_and_isolation(client):
    env = _new_org_env(client)
    part = client.post(
        "/api/parts",
        headers=env["adm"],
        json={"sku": f"P4R-{uuid.uuid4().hex[:4]}", "name": "Seal Kit", "stock": 10, "unit_cost": 150.0, "warehouse_id": env["wh_id"]},
    ).json()
    with SessionLocal() as db:
        ast = _seed_asset(db, env, "Return Seal Pump")
        from app.security import hash_password
        u_aud = m.User(organization_id=env["org_id"], site_id=env["site_id"], name="P4 Auditor", email=f"p4_aud_{uuid.uuid4().hex[:5]}@cmms.test", password_hash=hash_password("Pass@12345"), role="auditor")
        u_c1 = m.User(organization_id=env["org_id"], site_id=env["site_id"], name="P4 Contractor 1", email=f"p4_c1_{uuid.uuid4().hex[:5]}@cmms.test", password_hash=hash_password("Pass@12345"), role="contractor")
        u_c2 = m.User(organization_id=env["org_id"], site_id=env["site_id"], name="P4 Contractor 2", email=f"p4_c2_{uuid.uuid4().hex[:5]}@cmms.test", password_hash=hash_password("Pass@12345"), role="contractor")
        db.add_all([u_aud, u_c1, u_c2])
        db.commit()
        ast_id, aud_email, c1_id, c2_email = ast.id, u_aud.email, u_c1.id, u_c2.email

    aud_hdr = login(client, aud_email, "Pass@12345")
    c2_hdr = login(client, c2_email, "Pass@12345")

    wo = client.post("/api/jobs", headers=env["tech"], json={"asset_id": ast_id, "type": "repair", "title": "Post Closure Return WO", "cost_centre_id": env["cc_id"], "contractor_id": c1_id, "assigned_to": env["tech_id"]}).json()
    jid = wo["id"]
    client.post(f"/api/jobs/{jid}/action/send", headers=env["tech"], json={})
    client.post(f"/api/jobs/{jid}/action/approve", headers=env["eng"], json={})
    client.post(f"/api/jobs/{jid}/action/start", headers=env["tech"], json={})

    jp_res = client.post(f"/api/jobs/{jid}/parts", headers=env["tech"], json={"part_id": part["id"], "qty": 2, "warehouse_id": env["wh_id"]})
    assert jp_res.status_code == 201
    jp_id = jp_res.json()["parts"][0]["id"]
    for step in jp_res.json().get("checklists", []):
        if step.get("is_mandatory") and not step.get("is_completed"):
            client.post(f"/api/jobs/{jid}/checklists/{step['id']}/toggle", headers=env["tech"], json={"completed": True})
    assert client.put(f"/api/jobs/{jid}/work", headers=env["tech"], json={"breakdown_reason": "Wear", "action_taken": "Replaced"}).status_code == 200

    close_res = client.post(f"/api/jobs/{jid}/action/close", headers=env["mgr"], json={"signature_password": "Pass@12345", "signature_meaning": "Closed"})
    assert close_res.status_code == 200
    assert close_res.json()["parts_cost"] == 300.0
    assert close_res.json()["parts"][0]["status"] == "issued"

    # Another contractor gets 404; auditor without job.work cannot return (403)
    assert client.post(f"/api/jobs/{jid}/parts/{jp_id}/return", headers=c2_hdr, json={}).status_code == 404
    assert client.post(f"/api/jobs/{jid}/parts/{jp_id}/return", headers=aud_hdr, json={}).status_code == 403

    # Authorized technician returns issued part AFTER closure -> 200, stock restored, budget credited once
    ret1 = client.post(f"/api/jobs/{jid}/parts/{jp_id}/return", headers=env["tech"], json={})
    assert ret1.status_code == 200
    assert ret1.json()["parts"][0]["status"] == "returned"
    assert ret1.json()["parts_cost"] == 0.0

    # Duplicate return blocked 409, no double credit
    assert client.post(f"/api/jobs/{jid}/parts/{jp_id}/return", headers=env["tech"], json={}).status_code == 409

    with SessionLocal() as db:
        cc = db.get(m.CostCentre, env["cc_id"])
        p_row = db.get(m.SparePart, part["id"])
        assert cc.budget_spent == 0.0
        assert p_row.stock == 10


# =====================================================================
# PHASE 4 — ISSUE 8: ASSET EDIT WITHOUT LOCATION_ID SUCCEEDS & BLOCKS MOVES
# =====================================================================
def test_p4_issue8_asset_edit_omits_location_and_rejects_changes(client):
    env = _new_org_env(client)
    ast = client.post("/api/assets", headers=env["sa"], json={"name": "Movable Lathe", "is_movable": True, "location_id": env["loc_a"], "requires_calibration": False}).json()

    # Updating specs without location_id succeeds cleanly and preserves location_id
    r_ok = client.put(f"/api/assets/{ast['id']}", headers=env["sa"], json={"name": "Movable Lathe v2", "criticality": "A", "requires_calibration": True, "oee_performance_pct": 96.0})
    assert r_ok.status_code == 200
    assert r_ok.json()["name"] == "Movable Lathe v2"
    assert r_ok.json()["location_id"] == env["loc_a"]

    # Attempting location move via PUT still rejected 409
    r_bad = client.put(f"/api/assets/{ast['id']}", headers=env["sa"], json={"location_id": env["loc_b"]})
    assert r_bad.status_code == 409


# =====================================================================
# PHASE 4 — ISSUE 9: PAGINATION >1,000 RECORDS & SERVER-SIDE FILTERS
# =====================================================================
def test_p4_issue9_pagination_beyond_1000_jobs_assets_parts_and_filters(client):
    env = _new_org_env(client)
    with SessionLocal() as db:
        base_ast = _seed_asset(db, env, "Pagination Base Asset")
        assets_bulk = [
            m.Asset(
                organization_id=env["org_id"],
                site_id=env["site_id"],
                location_id=env["loc_a"],
                code=f"PG-{i:04d}",
                name=f"Paginated Machine {i:04d}" if i != 1042 else "NeedleAsset 1042",
                tier="asset",
                criticality="B",
                status="operational",
                requires_calibration=False,
            )
            for i in range(1050)
        ]
        parts_bulk = [
            m.SparePart(
                organization_id=env["org_id"],
                sku=f"PGP-{i:04d}",
                name=f"Paginated Bearing {i:04d}" if i != 1037 else "SpecialPin 1037",
                unit="pcs",
                stock=5,
                min_level=1,
                max_level=20,
                unit_cost=10.0,
            )
            for i in range(1045)
        ]
        db.add_all(assets_bulk + parts_bulk)
        db.flush()

        base_time = datetime(2026, 1, 1, 0, 0)
        jobs_bulk = [
            m.Job(
                organization_id=env["org_id"],
                site_id=env["site_id"],
                wo_number=f"WO-PG-{i:04d}",
                type="repair",
                din_type="repair",
                asset_id=base_ast.id,
                title=f"Bulk WO {i:04d}" if i != 1035 else "NeedleJob 1035",
                status="created" if i != 1035 else "in_progress",
                assigned_to=env["tech2_id"] if i == 1035 else env["tech_id"],
                created_by=env["tech_id"],
                created_at=base_time + timedelta(minutes=i),
            )
            for i in range(1050)
        ]
        db.add_all(jobs_bulk)
        db.commit()

    # 1. /api/jobs defaults to 1000 with X-Total-Count=1050 and X-Result-Truncated=true
    j_def = client.get("/api/jobs", headers=env["mgr"])
    assert j_def.status_code == 200
    assert int(j_def.headers["X-Total-Count"]) == 1050
    assert j_def.headers.get("X-Result-Truncated") == "true"
    assert len(j_def.json()) == 1000

    # Offset pages cleanly reach 1001-1050 with zero overlap
    j_p10 = client.get("/api/jobs?limit=100&offset=900", headers=env["mgr"]).json()
    j_p11 = client.get("/api/jobs?limit=100&offset=1000", headers=env["mgr"]).json()
    assert len(j_p11) == 50
    assert not ({x["id"] for x in j_p10} & {x["id"] for x in j_p11})

    # Server-side filter finds NeedleJob even though it sits in oldest bucket beyond default 1000!
    j_mine = client.get(f"/api/jobs?status=open&assigned_to={env['tech2_id']}", headers=env["mgr"])
    assert int(j_mine.headers["X-Total-Count"]) == 1
    assert j_mine.json()[0]["title"] == "NeedleJob 1035"

    # 2. /api/assets & /api/parts pagination beyond 1000 + server search
    a_def = client.get("/api/assets", headers=env["mgr"])
    assert int(a_def.headers["X-Total-Count"]) >= 1051
    assert a_def.headers.get("X-Result-Truncated") == "true"
    a_search = client.get("/api/assets?q=NeedleAsset", headers=env["mgr"]).json()
    assert any(a["name"] == "NeedleAsset 1042" for a in a_search)

    p_def = client.get("/api/parts", headers=env["mgr"])
    assert int(p_def.headers["X-Total-Count"]) == 1045
    assert p_def.headers.get("X-Result-Truncated") == "true"
    p_tail = client.get("/api/parts?limit=100&offset=1000", headers=env["mgr"]).json()
    assert len(p_tail) == 45
    p_search = client.get("/api/parts?q=SpecialPin", headers=env["mgr"]).json()
    assert len(p_search) == 1 and p_search[0]["name"] == "SpecialPin 1037"


# =====================================================================
# PHASE 4 — ISSUE 10: PLANNED MAINTENANCE SHARE VS PM COMPLIANCE
# =====================================================================
def test_p4_issue10_planned_maintenance_share_calculation_and_csv(client):
    env = _new_org_env(client)
    with SessionLocal() as db:
        a = _seed_asset(db, env, "PlannedShare Mill", install_date=date(2025, 1, 1))
        plan = m.MaintenancePlan(
            organization_id=env["org_id"],
            site_id=env["site_id"],
            asset_id=a.id,
            code=f"PM-SH-{uuid.uuid4().hex[:4]}",
            title="Monthly PM",
            din_type="servicing",
            trigger_type="calendar",
            interval_days=30,
            next_due_date=date(2026, 5, 1),
            estimated_hours=3.0,
        )
        db.add(plan)
        db.flush()

        # Empty -> planned_pct is None (NOT fake 0 or 100 or pm_compliance)
        k_empty = app_main._compute_en13306_kpis(db, None, year=2026, organization_id=env["org_id"], as_of=datetime(2026, 6, 1))
        assert k_empty["planned_pct"] is None
        assert k_empty["reactive_pct"] is None

        # Planned scheduled WO completed LATE (6.0h labour -> 100% planned share, 0% PM compliance!)
        j_pm = m.Job(
            organization_id=env["org_id"],
            site_id=env["site_id"],
            wo_number=f"WO-PM1-{uuid.uuid4().hex[:4]}",
            type="scheduled",
            din_type="servicing",
            plan_id=plan.id,
            asset_id=a.id,
            title="Late Monthly PM",
            status="completed",
            due_date=date(2026, 2, 1),
            created_by=env["tech_id"],
            start_time=datetime(2026, 2, 5, 8, 0),
            end_time=datetime(2026, 2, 5, 14, 0),
            labour_hours=6.0,
            created_at=datetime(2026, 2, 5, 8, 0),
        )
        # Corrective repair WO that ALSO has due_date & scheduled_start -> MUST count as reactive (4.0h), NOT planned!
        j_rep = m.Job(
            organization_id=env["org_id"],
            site_id=env["site_id"],
            wo_number=f"WO-RP1-{uuid.uuid4().hex[:4]}",
            type="repair",
            din_type="repair",
            asset_id=a.id,
            title="Scheduled Repair With Due Date",
            status="completed",
            due_date=date(2026, 3, 10),
            scheduled_start=datetime(2026, 3, 10, 9, 0),
            created_by=env["tech_id"],
            breakdown_start_at=datetime(2026, 3, 10, 8, 0),
            breakdown_end_at=datetime(2026, 3, 10, 12, 0),
            labour_hours=4.0,
            created_at=datetime(2026, 3, 10, 8, 0),
        )
        # Cancelled planned WO (10.0h) -> MUST be excluded from denominator!
        j_cancel = m.Job(
            organization_id=env["org_id"],
            site_id=env["site_id"],
            wo_number=f"WO-CN1-{uuid.uuid4().hex[:4]}",
            type="scheduled",
            din_type="servicing",
            asset_id=a.id,
            title="Cancelled PM",
            status="cancelled",
            created_by=env["tech_id"],
            labour_hours=10.0,
            created_at=datetime(2026, 4, 1, 8, 0),
        )
        db.add_all([j_pm, j_rep, j_cancel])
        db.commit()

    res = client.get("/api/reports/kpis?year=2026", headers=env["mgr"]).json()
    # Planned labour = 6.0 / (6.0 + 4.0) = 60.0%; PM Compliance was 0.0% because late -> completely independent!
    assert res["planned_pct"] == 60.0
    assert res["reactive_pct"] == 40.0
    assert res["pm_compliance_pct"] == 0.0

    csv_text = app_main._build_kpis_csv(res)
    assert "Planned Maintenance Share %,60.0%" in csv_text or '"Planned Maintenance Share %","60.0%"' in csv_text
    assert '"PM Compliance %","0.0%"' in csv_text

    title, body_txt, sched_csv = app_main._build_scheduled_report_payload(SessionLocal(), env["org_id"], "kpis", datetime(2026, 6, 1))
    assert "Planned Maintenance Share: 60.0%" in body_txt
    assert "Planned Maintenance Share %" in sched_csv
