import logging
import uuid
from datetime import date, datetime, timedelta

from sqlalchemy import func, select

from app import db as _db
from app import main as app_main
from app import models as m
from app.security import hash_password


def _auth_header(client, email: str, password: str) -> dict:
    res = client.post("/api/login", json={"email": email, "password": password})
    assert res.status_code == 200, res.text
    return {"Authorization": f"Bearer {res.json()['token']}"}


def _create_isolated_org_with_users(tag: str, *, seed_loc: bool = True):
    with _db.SessionLocal() as db:
        org = m.Organization(code=f"ORG-{tag}", name=f"AutoOrg {tag}", is_active=True)
        db.add(org)
        db.flush()
        site = None
        loc = None
        if seed_loc:
            site = m.Site(organization_id=org.id, code=f"ST-{tag}", name=f"Site {tag}", is_active=True)
            db.add(site)
            db.flush()
            loc = m.Location(organization_id=org.id, site_id=site.id, name=f"Z_Loc {tag}")
            db.add(loc)
            db.flush()

        users = {}
        for role in (
            "maintenance_manager",
            "purchase_manager",
            "store_manager",
            "quality_manager",
            "plant_head",
            "maintenance_engineer",
        ):
            u = m.User(
                name=f"{role} {tag}",
                full_name=f"{role} {tag}",
                username=f"{role}_{tag.lower()}",
                email=f"{role}_{tag.lower()}@cmms.test",
                password_hash=hash_password("Pass@12345"),
                role=role,
                organization_id=org.id,
                site_id=site.id if site else None,
                locations=[loc.name] if loc else [],
                status="active",
                must_reset_password=False,
            )
            db.add(u)
            db.flush()
            users[role] = u
        db.commit()
        return {
            "org_id": org.id,
            "site_id": site.id if site else None,
            "loc_id": loc.id if loc else None,
            "users": {r: {"id": u.id, "email": u.email, "name": u.name} for r, u in users.items()},
        }


def _cleanup_org(*org_ids: int):
    if not org_ids:
        return
    with _db.SessionLocal() as db:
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


def test_breakdown_analysis_empty_data_tenant_and_permissions(client):
    tag_a = uuid.uuid4().hex[:6].upper()
    tag_b = uuid.uuid4().hex[:6].upper()
    org_a = _create_isolated_org_with_users(tag_a)
    org_b = _create_isolated_org_with_users(tag_b)
    try:
        _run_test_breakdown_analysis(client, tag_a, org_a, org_b)
    finally:
        _cleanup_org(org_a["org_id"], org_b["org_id"])


def _run_test_breakdown_analysis(client, tag_a, org_a, org_b):

    h_mgr_a = _auth_header(client, org_a["users"]["maintenance_manager"]["email"], "Pass@12345")
    h_store_a = _auth_header(client, org_a["users"]["store_manager"]["email"], "Pass@12345")
    h_mgr_b = _auth_header(client, org_b["users"]["maintenance_manager"]["email"], "Pass@12345")

    # 1. Permission check: store_manager (no report.view) gets 403
    assert client.get("/api/reports/breakdown-analysis", headers=h_store_a).status_code == 403
    assert client.get("/api/reports/export?report_type=breakdown", headers=h_store_a).status_code == 403

    # 2. Empty DB / zero breakdowns returns clean empty shape
    empty_res = client.get("/api/reports/breakdown-analysis", headers=h_mgr_a)
    assert empty_res.status_code == 200, empty_res.text
    empty = empty_res.json()
    assert empty["kpi"]["total_downtime_hours"] == 0.0
    assert empty["kpi"]["mttr_hours"] == 0.0
    assert empty["kpi"]["mtbf_hours"] == 0.0
    assert empty["kpi"]["open_breakdowns"] == 0
    assert empty["kpi"]["breakdown_count"] == 0
    assert empty["pareto"] == []
    assert empty["causes"] == []
    assert len(empty["monthly"]) == 12
    assert all(m_row["mttr_hours"] is None and m_row["downtime_hours"] == 0.0 for m_row in empty["monthly"])
    assert empty["heatmap"]["rows"] == []
    assert empty["recent"] == []

    # 3. Populate breakdown data in Org A (closed + open, blank and populated failure_cause)
    with _db.SessionLocal() as db:
        a1 = m.Asset(
            organization_id=org_a["org_id"],
            site_id=org_a["site_id"],
            location_id=org_a["loc_id"],
            code=f"BD-A1-{tag_a}",
            name=f"Press Line {tag_a}",
            tier="asset",
            criticality="A",
        )
        a2 = m.Asset(
            organization_id=org_a["org_id"],
            site_id=org_a["site_id"],
            location_id=org_a["loc_id"],
            code=f"BD-A2-{tag_a}",
            name=f"Conveyor {tag_a}",
            tier="asset",
            criticality="B",
        )
        db.add_all([a1, a2])
        db.flush()
        yr = date.today().year
        mgr_id = org_a["users"]["maintenance_manager"]["id"]

        j1 = m.Job(
            organization_id=org_a["org_id"],
            site_id=org_a["site_id"],
            wo_number=f"WO-BD1-{tag_a}",
            type="repair",
            din_type="repair",
            asset_id=a1.id,
            title="Main cylinder seal failure",
            status="closed",
            created_by=mgr_id,
            failure_cause="Seal wear",
            root_cause_analysis="Aged O-ring",
            corrective_action="Replaced seal kit",
            downtime_minutes=180.0,  # 3.0 h
            created_at=datetime(yr, 3, 10, 9, 0, 0),
        )
        j2 = m.Job(
            organization_id=org_a["org_id"],
            site_id=org_a["site_id"],
            wo_number=f"WO-BD2-{tag_a}",
            type="repair",
            din_type="repair",
            asset_id=a2.id,
            title="Roller belt slip",
            status="completed",
            created_by=mgr_id,
            failure_cause="",  # blank -> "Not recorded"
            downtime_minutes=60.0,  # 1.0 h
            created_at=datetime(yr, 3, 15, 11, 0, 0),
        )
        j_open = m.Job(
            organization_id=org_a["org_id"],
            site_id=org_a["site_id"],
            wo_number=f"WO-BD3-{tag_a}",
            type="repair",
            din_type="repair",
            asset_id=a1.id,
            title="Intermittent relay fault",
            status="in_progress",
            created_by=mgr_id,
            created_at=datetime(yr, 4, 2, 8, 0, 0),
        )
        db.add_all([j1, j2, j_open])
        db.commit()
        a1_id = a1.id

    res = client.get(f"/api/reports/breakdown-analysis?year={date.today().year}", headers=h_mgr_a)
    assert res.status_code == 200, res.text
    data = res.json()
    assert data["kpi"]["total_downtime_hours"] == 4.0
    assert data["kpi"]["breakdown_count"] == 2
    assert data["kpi"]["open_breakdowns"] == 1
    assert data["kpi"]["mttr_hours"] == 2.0
    assert data["kpi"]["mtbf_hours"] > 0

    # Pareto top asset is Press Line (3.0 h = 75.0%), Conveyor (1.0 h -> 100.0% cumulative)
    assert len(data["pareto"]) == 2
    assert data["pareto"][0]["asset_name"] == f"Press Line {tag_a}"
    assert data["pareto"][0]["hours"] == 3.0
    assert data["pareto"][0]["cumulative_pct"] == 75.0
    assert data["pareto"][1]["cumulative_pct"] == 100.0

    # Failure causes group blanks as "Not recorded"
    causes_map = {c["cause"]: c["count"] for c in data["causes"]}
    assert causes_map["Seal wear"] == 1
    assert causes_map["Not recorded"] == 1

    # Monthly trend (March index 2 has 2 breakdowns, 4.0h downtime, 2.0h MTTR; 0-breakdown months have None MTTR)
    jan = next(m_row for m_row in data["monthly"] if m_row["month"] == "Jan")
    assert jan["breakdown_count"] == 0
    assert jan["downtime_hours"] == 0.0
    assert jan["mttr_hours"] is None

    mar = next(m_row for m_row in data["monthly"] if m_row["month"] == "Mar")
    assert mar["breakdown_count"] == 2
    assert mar["downtime_hours"] == 4.0
    assert mar["mttr_hours"] == 2.0

    # Heatmap asset x month
    assert len(data["heatmap"]["rows"]) == 2
    press_hm = next(r for r in data["heatmap"]["rows"] if r["asset_id"] == a1_id)
    assert press_hm["counts"][2] == 1  # March

    # Recent list & RCA status
    assert len(data["recent"]) == 3
    by_wo = {r["wo_number"]: r for r in data["recent"]}
    assert by_wo[f"WO-BD1-{tag_a}"]["rca_status"] == "Completed"
    assert by_wo[f"WO-BD2-{tag_a}"]["cause"] == "Not recorded"
    assert by_wo[f"WO-BD2-{tag_a}"]["rca_status"] == "Pending"

    # Asset & date-range filters + per-asset MTBF (computed from selected asset only, not fleet count)
    yr = date.today().year
    filtered_asset = client.get(
        f"/api/reports/breakdown-analysis?year={yr}&asset_id={a1_id}",
        headers=h_mgr_a,
    ).json()
    assert filtered_asset["kpi"]["breakdown_count"] == 1
    assert filtered_asset["kpi"]["total_downtime_hours"] == 3.0
    # Plant-wide: 2 assets, 2 breakdowns, 4.0h downtime => (2*E - 4)/2 = E - 2.0
    # Asset a1 only: 1 asset, 1 breakdown, 3.0h downtime => (E - 3.0)/1 = E - 3.0
    assert round(data["kpi"]["mtbf_hours"] - filtered_asset["kpi"]["mtbf_hours"], 1) == 1.0

    filtered = client.get(
        f"/api/reports/breakdown-analysis?asset_id={a1_id}&from={yr}-03-01&to={yr}-03-31",
        headers=h_mgr_a,
    ).json()
    assert filtered["kpi"]["breakdown_count"] == 1
    assert filtered["kpi"]["total_downtime_hours"] == 3.0
    # 31 days * 24 = 744 hours (since March < Dec) => (744 - 3.0) / 1 = 741.0
    assert filtered["kpi"]["mtbf_hours"] == 741.0

    # Export CSV works for breakdown report_type
    csv_res = client.get(f"/api/reports/export?report_type=breakdown&year={yr}", headers=h_mgr_a)
    assert csv_res.status_code == 200
    assert "text/csv" in csv_res.headers["content-type"]
    assert f"WO-BD1-{tag_a}" in csv_res.text

    # 4. Tenant isolation: Org B sees empty breakdown data and 404 when filtering by Org A asset
    res_b = client.get(f"/api/reports/breakdown-analysis?year={yr}", headers=h_mgr_b)
    assert res_b.status_code == 200
    assert res_b.json()["kpi"]["breakdown_count"] == 0
    assert client.get(f"/api/reports/breakdown-analysis?asset_id={a1_id}", headers=h_mgr_b).status_code == 404


def test_scheduler_automations_idempotent_and_status(client):
    tag = uuid.uuid4().hex[:6].upper()
    org = _create_isolated_org_with_users(tag)
    try:
        _run_test_scheduler_automations(client, tag, org)
    finally:
        _cleanup_org(org["org_id"])


def _run_test_scheduler_automations(client, tag, org):
    org_id = org["org_id"]
    users = org["users"]
    h_mgr = _auth_header(client, users["maintenance_manager"]["email"], "Pass@12345")

    with _db.SessionLocal() as db:
        asset = m.Asset(
            organization_id=org_id,
            site_id=org["site_id"],
            location_id=org["loc_id"],
            code=f"AUT-{tag}",
            name=f"Auto Machine {tag}",
            tier="asset",
            criticality="A",
        )
        db.add(asset)
        db.flush()

        # 1. Low stock spare part (stock 2 <= min 5, max 14 -> whole qty 12)
        part = m.SparePart(
            organization_id=org_id,
            sku=f"SKU-{tag}",
            name=f"Auto Bearing {tag}",
            stock=2,
            min_level=5,
            max_level=14,
            unit_cost=100.0,
            vendor="SKF",
        )
        db.add(part)

        # 2. Calibration due in 7 days + overdue calibration (and non-triggering 10d one)
        cal_7 = m.Calibration(
            organization_id=org_id,
            site_id=org["site_id"],
            asset_id=asset.id,
            last_calibrated_date=date.today() - timedelta(days=358),
            next_due_date=date.today() + timedelta(days=7),
            calibrated_by="Lab",
            certificate_number=f"CAL7-{tag}",
            result="pass",
        )
        cal_over = m.Calibration(
            organization_id=org_id,
            site_id=org["site_id"],
            asset_id=asset.id,
            last_calibrated_date=date.today() - timedelta(days=370),
            next_due_date=date.today() - timedelta(days=2),
            calibrated_by="Lab",
            certificate_number=f"CALOVER-{tag}",
            result="pass",
        )
        cal_10 = m.Calibration(
            organization_id=org_id,
            site_id=org["site_id"],
            asset_id=asset.id,
            last_calibrated_date=date.today() - timedelta(days=355),
            next_due_date=date.today() + timedelta(days=10),
            calibrated_by="Lab",
            certificate_number=f"CAL10-{tag}",
            result="pass",
        )
        db.add_all([cal_7, cal_over, cal_10])

        # 3. Contract expiring in 1 day + expired contract
        c_1 = m.Contract(
            organization_id=org_id,
            site_id=org["site_id"],
            contract_number=f"AMC1-{tag}",
            asset_id=asset.id,
            vendor_name="Vendor One",
            contract_type="annual_amc",
            start_date=date.today() - timedelta(days=364),
            end_date=date.today() + timedelta(days=1),
        )
        c_exp = m.Contract(
            organization_id=org_id,
            site_id=org["site_id"],
            contract_number=f"AMCEXP-{tag}",
            asset_id=asset.id,
            vendor_name="Vendor Two",
            contract_type="warranty",
            start_date=date.today() - timedelta(days=400),
            end_date=date.today() - timedelta(days=3),
        )
        db.add_all([c_1, c_exp])

        # 4. Approval escalation: job in sent_for_approval > 24h
        old_time = app_main.utcnow() - timedelta(hours=30)
        j_pend = m.Job(
            organization_id=org_id,
            site_id=org["site_id"],
            wo_number=f"WO-ESC-{tag}",
            type="scheduled",
            din_type="servicing",
            asset_id=asset.id,
            title=f"Pending approval {tag}",
            status="sent_for_approval",
            created_by=users["maintenance_engineer"]["id"],
            created_at=old_time,
        )
        db.add(j_pend)

        # 5. Repeat breakdown: 3 repair jobs in last 30 days
        for i in range(3):
            db.add(
                m.Job(
                    organization_id=org_id,
                    site_id=org["site_id"],
                    wo_number=f"WO-REP{i}-{tag}",
                    type="repair",
                    din_type="repair",
                    asset_id=asset.id,
                    title=f"Repeat fault {i}",
                    status="closed",
                    created_by=users["maintenance_engineer"]["id"],
                    created_at=app_main.utcnow() - timedelta(days=i + 1),
                )
            )
        db.commit()
        part_id = part.id
        asset_id = asset.id
        cal7_id, calover_id, cal10_id = cal_7.id, cal_over.id, cal_10.id
        c1_id, cexp_id = c_1.id, c_exp.id
        jp_id = j_pend.id

    # Run sweep #1
    with _db.SessionLocal() as db:
        app_main.run_scheduled_pm_sweep(db)

    with _db.SessionLocal() as db:
        prs = db.scalars(select(m.PurchaseRequest).where(m.PurchaseRequest.organization_id == org_id, m.PurchaseRequest.part_id == part_id)).all()
        assert len(prs) == 1
        assert prs[0].status == "requested"
        assert prs[0].qty == 12
        assert prs[0].requested_by == users["store_manager"]["id"]

        # Verify system audit entries & expected recipients notified
        audits = db.scalars(select(m.AuditLog).where(m.AuditLog.organization_id == org_id)).all()
        assert all(a.user_name == "system" for a in audits if a.action.startswith("auto_"))
        cal_aud_ids = {a.entity_id for a in audits if a.action == "auto_calibration_due"}
        assert cal7_id in cal_aud_ids and calover_id in cal_aud_ids and cal10_id not in cal_aud_ids
        con_aud_ids = {a.entity_id for a in audits if a.action == "auto_contract_expiry"}
        assert c1_id in con_aud_ids and cexp_id in con_aud_ids
        assert any(a.action == "auto_approval_escalation" and a.entity_id == jp_id for a in audits)
        assert any(a.action == "auto_repeat_breakdown" and a.entity_id == asset_id for a in audits)

        notif_count_after_run1 = db.scalar(select(func.count(m.Notification.id)).where(m.Notification.organization_id == org_id))
        audit_count_after_run1 = len(audits)
        assert notif_count_after_run1 > 0

        # Role targeting spot checks
        store_msgs = [n.message for n in db.scalars(select(m.Notification).where(m.Notification.user_id == users["store_manager"]["id"])).all()]
        purchase_msgs = [n.message for n in db.scalars(select(m.Notification).where(m.Notification.user_id == users["purchase_manager"]["id"])).all()]
        qual_msgs = [n.message for n in db.scalars(select(m.Notification).where(m.Notification.user_id == users["quality_manager"]["id"])).all()]
        ph_msgs = [n.message for n in db.scalars(select(m.Notification).where(m.Notification.user_id == users["plant_head"]["id"])).all()]
        assert any("Low stock alert" in x for x in store_msgs)
        assert any("Low stock alert" in x for x in purchase_msgs)
        assert any("Contract alert" in x for x in purchase_msgs)
        assert any("Calibration alert" in x for x in qual_msgs)
        assert any("Approval escalation" in x for x in ph_msgs)
        assert any("Repeat breakdown alert" in x for x in ph_msgs)

    # Run sweep #2 -> MUST NOT create duplicate PRs, notifications, or audit logs
    with _db.SessionLocal() as db:
        app_main.run_scheduled_pm_sweep(db)

    with _db.SessionLocal() as db:
        prs_2 = db.scalars(select(m.PurchaseRequest).where(m.PurchaseRequest.organization_id == org_id, m.PurchaseRequest.part_id == part_id)).all()
        assert len(prs_2) == 1
        notif_count_after_run2 = db.scalar(select(func.count(m.Notification.id)).where(m.Notification.organization_id == org_id))
        audit_count_after_run2 = db.scalar(select(func.count(m.AuditLog.id)).where(m.AuditLog.organization_id == org_id))
        assert notif_count_after_run2 == notif_count_after_run1
        assert audit_count_after_run2 == audit_count_after_run1

    # Scheduler status endpoint exposes automation counts
    st = client.get("/api/plans/scheduler-status", headers=h_mgr)
    assert st.status_code == 200
    st_json = st.json()
    assert "automations" in st_json
    for key in (
        "low_stock_prs",
        "calibration_alerts",
        "contract_alerts",
        "approval_escalations",
        "repeat_breakdown_alerts",
        "scheduled_reports_sent",
    ):
        assert key in st_json["automations"]


def test_report_schedules_crud_and_scheduler_mail_delivery(client, monkeypatch, caplog):
    tag_a = uuid.uuid4().hex[:6].upper()
    tag_b = uuid.uuid4().hex[:6].upper()
    org_a = _create_isolated_org_with_users(tag_a)
    org_b = _create_isolated_org_with_users(tag_b)
    try:
        _run_test_report_schedules(client, monkeypatch, caplog, tag_a, org_a, org_b)
    finally:
        _cleanup_org(org_a["org_id"], org_b["org_id"])


def _run_test_report_schedules(client, monkeypatch, caplog, tag_a, org_a, org_b):

    h_mgr_a = _auth_header(client, org_a["users"]["maintenance_manager"]["email"], "Pass@12345")
    h_store_a = _auth_header(client, org_a["users"]["store_manager"]["email"], "Pass@12345")
    h_mgr_b = _auth_header(client, org_b["users"]["maintenance_manager"]["email"], "Pass@12345")

    # Permission check: store_manager denied
    assert client.post("/api/reports/schedule-email", headers=h_store_a, json={"email": "x@y.com", "frequency": "daily"}).status_code == 403
    assert client.get("/api/reports/schedules", headers=h_store_a).status_code == 403

    # Create schedule
    r_create = client.post(
        "/api/reports/schedule-email",
        headers=h_mgr_a,
        json={"email": f"exec_{tag_a.lower()}@example.com", "frequency": "daily", "report_type": "breakdown"},
    )
    assert r_create.status_code == 200, r_create.text
    sched_id = r_create.json()["id"]
    assert r_create.json()["organization_id"] == org_a["org_id"]
    assert r_create.json()["last_sent_at"] is None

    # List & tenant isolation
    list_a = client.get("/api/reports/schedules", headers=h_mgr_a).json()
    assert any(s["id"] == sched_id for s in list_a)
    list_b = client.get("/api/reports/schedules", headers=h_mgr_b).json()
    assert all(s["id"] != sched_id for s in list_b)
    assert client.delete(f"/api/reports/schedules/{sched_id}", headers=h_mgr_b).status_code == 404

    # 1. Without MAIL_* configured: logs warning and does NOT crash, leaves last_sent_at None
    for var in ("MAIL_SERVER", "MAIL_FROM", "MAIL_USERNAME", "MAIL_PASSWORD"):
        monkeypatch.delenv(var, raising=False)
    with caplog.at_level(logging.WARNING, logger="cmms.api"):
        with _db.SessionLocal() as db:
            app_main.run_scheduled_pm_sweep(db)
    assert any("not configured" in rec.message for rec in caplog.records)
    assert next(s for s in client.get("/api/reports/schedules", headers=h_mgr_a).json() if s["id"] == sched_id)["last_sent_at"] is None

    # 2. With MAIL_* configured + mocked FastMail.send_message: sends KPI summary + CSV attachment & sets last_sent_at
    sent_messages = []

    async def fake_send(self, message):
        sent_messages.append({
            "subject": message.subject,
            "recipients": list(message.recipients),
            "body": message.body,
            "attachments": list(message.attachments),
        })

    monkeypatch.setenv("MAIL_SERVER", "smtp.example.com")
    monkeypatch.setenv("MAIL_FROM", "noreply@example.com")
    monkeypatch.setenv("MAIL_PORT", "587")
    monkeypatch.setattr(app_main.FastMail, "send_message", fake_send)

    with _db.SessionLocal() as db:
        app_main.run_scheduled_pm_sweep(db)

    assert len(sent_messages) == 1
    assert f"exec_{tag_a.lower()}@example.com" in [str(r) for r in sent_messages[0]["recipients"]]
    assert "Total Downtime" in sent_messages[0]["body"]
    assert "MTTR" in sent_messages[0]["body"]
    assert len(sent_messages[0]["attachments"]) == 1

    sched_after = next(s for s in client.get("/api/reports/schedules", headers=h_mgr_a).json() if s["id"] == sched_id)
    assert sched_after["last_sent_at"] is not None

    # Running sweep immediately again does NOT re-send daily schedule
    with _db.SessionLocal() as db:
        app_main.run_scheduled_pm_sweep(db)
    assert len(sent_messages) == 1

    # Delete schedule
    assert client.delete(f"/api/reports/schedules/{sched_id}", headers=h_mgr_a).status_code == 200
    assert all(s["id"] != sched_id for s in client.get("/api/reports/schedules", headers=h_mgr_a).json())


def test_failure_heatmap_asset_category_and_typical_cause(client):
    tag_a = uuid.uuid4().hex[:6].upper()
    tag_b = uuid.uuid4().hex[:6].upper()
    org_a = _create_isolated_org_with_users(tag_a)
    org_b = _create_isolated_org_with_users(tag_b)
    try:
        from app.seed import _ensure_failure_codes

        h_mgr_a = _auth_header(client, org_a["users"]["maintenance_manager"]["email"], "Pass@12345")
        h_mgr_b = _auth_header(client, org_b["users"]["maintenance_manager"]["email"], "Pass@12345")
        mgr_id = org_a["users"]["maintenance_manager"]["id"]

        with _db.SessionLocal() as db:
            _ensure_failure_codes(db)
            db.commit()

            a_hyd = m.Asset(
                organization_id=org_a["org_id"],
                site_id=org_a["site_id"],
                code=f"HYD-{tag_a}",
                name="Hydraulic Press",
                category="Hydraulics",
                criticality="A",
            )
            a_pwr = m.Asset(
                organization_id=org_a["org_id"],
                site_id=org_a["site_id"],
                code=f"PWR-{tag_a}",
                name="Backup Generator",
                category="Power",
                criticality="A",
            )
            a_gen = m.Asset(
                organization_id=org_a["org_id"],
                site_id=org_a["site_id"],
                code=f"GEN-{tag_a}",
                name="Misc Fan",
                category="",
                criticality="C",
            )
            db.add_all([a_hyd, a_pwr, a_gen])
            db.flush()

            # 1. Recorded causes (2x "Seal wear", 1x "Alignment drift") -> most frequent "Seal wear"
            # 2. ISO 14224 fallback ("Power", "Failure to start", blank failure_cause) -> library cause
            # 3. No recorded cause and no library match -> typical_cause is None, blank asset category -> "General"
            jobs = [
                m.Job(
                    organization_id=org_a["org_id"],
                    site_id=org_a["site_id"],
                    wo_number=f"WO-HM1-{tag_a}",
                    type="repair",
                    din_type="repair",
                    asset_id=a_hyd.id,
                    title="Press leak 1",
                    status="closed",
                    created_by=mgr_id,
                    failure_mode="Fluid leak",
                    failure_cause="Seal wear",
                ),
                m.Job(
                    organization_id=org_a["org_id"],
                    site_id=org_a["site_id"],
                    wo_number=f"WO-HM2-{tag_a}",
                    type="repair",
                    din_type="repair",
                    asset_id=a_hyd.id,
                    title="Press leak 2",
                    status="completed",
                    created_by=mgr_id,
                    failure_mode="Fluid leak",
                    failure_cause="Alignment drift",
                ),
                m.Job(
                    organization_id=org_a["org_id"],
                    site_id=org_a["site_id"],
                    wo_number=f"WO-HM3-{tag_a}",
                    type="repair",
                    din_type="repair",
                    asset_id=a_hyd.id,
                    title="Press leak 3",
                    status="closed",
                    created_by=mgr_id,
                    failure_mode="Fluid leak",
                    failure_cause="Seal wear",
                ),
                m.Job(
                    organization_id=org_a["org_id"],
                    site_id=org_a["site_id"],
                    wo_number=f"WO-HM4-{tag_a}",
                    type="repair",
                    din_type="repair",
                    asset_id=a_pwr.id,
                    title="Gen no start",
                    status="closed",
                    created_by=mgr_id,
                    failure_mode="Failure to start",
                    failure_cause="",
                ),
                m.Job(
                    organization_id=org_a["org_id"],
                    site_id=org_a["site_id"],
                    wo_number=f"WO-HM5-{tag_a}",
                    type="repair",
                    din_type="repair",
                    asset_id=a_gen.id,
                    title="Sensor glitch",
                    status="closed",
                    created_by=mgr_id,
                    failure_mode="Unmapped custom mode",
                    failure_cause="",
                ),
            ]
            db.add_all(jobs)
            db.commit()

        res = client.get("/api/reports/failure-heatmap", headers=h_mgr_a)
        assert res.status_code == 200, res.text
        rows = res.json()
        by_key = {(r["asset_category"], r["failure_mode"]): r for r in rows}

        assert by_key[("Hydraulics", "Fluid leak")]["count"] == 3
        assert by_key[("Hydraulics", "Fluid leak")]["typical_cause"] == "Seal wear"

        assert by_key[("Power", "Failure to start")]["count"] == 1
        assert by_key[("Power", "Failure to start")]["typical_cause"] == "Dead starter battery / fuel starvation"

        assert ("General", "Unmapped custom mode") in by_key
        assert by_key[("General", "Unmapped custom mode")]["count"] == 1
        assert by_key[("General", "Unmapped custom mode")]["typical_cause"] is None

        # Tenant isolation: org B has no failure heatmap rows
        assert client.get("/api/reports/failure-heatmap", headers=h_mgr_b).json() == []
    finally:
        _cleanup_org(org_a["org_id"], org_b["org_id"])


def test_breakdown_csv_export_all_rows_and_readable_status_labels(client):
    """CSV export returns all matching breakdowns (>20) while keeping on-screen recent capped at 20, with readable statuses."""
    import csv
    import io

    tag = uuid.uuid4().hex[:6].upper()
    org = _create_isolated_org_with_users(tag)
    try:
        h_mgr = _auth_header(client, org["users"]["maintenance_manager"]["email"], "Pass@12345")
        mgr_id = org["users"]["maintenance_manager"]["id"]
        yr = date.today().year

        with _db.SessionLocal() as db:
            asset = m.Asset(
                organization_id=org["org_id"],
                site_id=org["site_id"],
                code=f"CSV-{tag}",
                name="Continuous Extruder",
                category="Machining",
                criticality="A",
            )
            db.add(asset)
            db.flush()

            statuses = ["closed", "completed", "in_progress", "sent_for_approval"]
            for idx in range(23):
                st = statuses[idx % len(statuses)]
                db.add(
                    m.Job(
                        organization_id=org["org_id"],
                        site_id=org["site_id"],
                        wo_number=f"WO-CSV-{idx + 1:02d}-{tag}",
                        type="repair",
                        din_type="repair",
                        asset_id=asset.id,
                        title=f"Extruder fault {idx + 1}",
                        status=st,
                        created_by=mgr_id,
                        failure_cause="Belt slip" if idx % 2 == 0 else "",
                        downtime_minutes=60.0 if st in ("closed", "completed") else 0.0,
                        created_at=datetime(yr, 2, (idx % 28) + 1, 9, 0, 0),
                    )
                )
            db.commit()
            aid = asset.id

        # On-screen recent table remains capped at 20
        analysis_res = client.get(f"/api/reports/breakdown-analysis?year={yr}&asset_id={aid}", headers=h_mgr)
        assert analysis_res.status_code == 200, analysis_res.text
        assert len(analysis_res.json()["recent"]) == 20

        # CSV export includes all 23 rows, preserving headers/order and formatting Status cleanly
        csv_res = client.get(f"/api/reports/export?report_type=breakdown&year={yr}&asset_id={aid}", headers=h_mgr)
        assert csv_res.status_code == 200, csv_res.text
        reader = csv.DictReader(io.StringIO(csv_res.text))
        assert reader.fieldnames == ["WO Number", "Asset Code", "Asset Name", "Date", "Downtime (h)", "Failure Cause", "RCA Status", "Status"]
        rows = list(reader)
        assert len(rows) == 23

        exported_statuses = {r["Status"] for r in rows}
        assert exported_statuses == {"Closed", "Completed", "In progress", "Sent for approval"}
        assert not (exported_statuses & {"closed", "completed", "in_progress", "sent_for_approval"})
    finally:
        _cleanup_org(org["org_id"])


def test_oee_and_failure_heatmap_year_filter_and_operating_window(client):
    """OEE and failure heatmap filter by calendar year, use real year operating hours, and return assumed P/Q basis."""
    tag = uuid.uuid4().hex[:6].upper()
    org = _create_isolated_org_with_users(tag)
    try:
        h_mgr = _auth_header(client, org["users"]["maintenance_manager"]["email"], "Pass@12345")
        mgr_id = org["users"]["maintenance_manager"]["id"]
        yr = date.today().year
        prev_yr = yr - 1
        prev_win_h = (datetime(yr, 1, 1) - datetime(prev_yr, 1, 1)).total_seconds() / 3600.0
        expected_prev_avail = round(round((prev_win_h - 876.0) / prev_win_h, 3) * 100, 1)

        with _db.SessionLocal() as db:
            asset = m.Asset(
                organization_id=org["org_id"],
                site_id=org["site_id"],
                code=f"YR-{tag}",
                name="Year Scoped Press",
                category="Hydraulics",
                tier="asset",
                criticality="A",
            )
            db.add(asset)
            db.flush()

            db.add_all([
                m.Job(
                    organization_id=org["org_id"],
                    site_id=org["site_id"],
                    wo_number=f"WO-CUR-{tag}",
                    type="repair",
                    din_type="repair",
                    asset_id=asset.id,
                    title="Current year breakdown",
                    status="closed",
                    created_by=mgr_id,
                    failure_mode="Current Year Fault",
                    downtime_minutes=60.0,  # 1.0 h
                    created_at=datetime(yr, 1, 1, 0, 30, 0),
                ),
                m.Job(
                    organization_id=org["org_id"],
                    site_id=org["site_id"],
                    wo_number=f"WO-PRV-{tag}",
                    type="repair",
                    din_type="repair",
                    asset_id=asset.id,
                    title="Previous year breakdown",
                    status="completed",
                    created_by=mgr_id,
                    failure_mode="Previous Year Fault",
                    downtime_minutes=876.0 * 60.0,  # 876.0 h (10% of 8760h)
                    created_at=datetime(prev_yr, 6, 15, 10, 0, 0),
                ),
            ])
            db.commit()
            aid = asset.id

        # Default year (= current year): OEE sees 1.0h downtime & assumed P/Q basis
        oee_default = client.get("/api/reports/oee", headers=h_mgr)
        assert oee_default.status_code == 200
        row_cur = next(r for r in oee_default.json() if r["asset_id"] == aid)
        assert row_cur["downtime_hours"] == 1.0
        assert row_cur["performance_pct"] == 94.0
        assert row_cur["quality_pct"] == 98.5
        assert row_cur["performance_quality_basis"] == "assumed"

        # Previous year: OEE uses full year operating window (365*24=8760h) and 876h downtime
        oee_prev = client.get(f"/api/reports/oee?year={prev_yr}", headers=h_mgr)
        assert oee_prev.status_code == 200
        row_prev = next(r for r in oee_prev.json() if r["asset_id"] == aid)
        assert row_prev["downtime_hours"] == 876.0
        assert row_prev["availability_pct"] == expected_prev_avail
        assert row_prev["performance_quality_basis"] == "assumed"

        # Year with no jobs: 0 downtime, 100% availability
        oee_empty = client.get(f"/api/reports/oee?year={yr - 2}", headers=h_mgr)
        row_empty = next(r for r in oee_empty.json() if r["asset_id"] == aid)
        assert row_empty["downtime_hours"] == 0.0
        assert row_empty["availability_pct"] == 100.0

        # Failure Heatmap filters by year (default = current year)
        hm_cur = client.get("/api/reports/failure-heatmap", headers=h_mgr).json()
        assert [r["failure_mode"] for r in hm_cur] == ["Current Year Fault"]

        hm_prev = client.get(f"/api/reports/failure-heatmap?year={prev_yr}", headers=h_mgr).json()
        assert [r["failure_mode"] for r in hm_prev] == ["Previous Year Fault"]

        hm_empty = client.get(f"/api/reports/failure-heatmap?year={yr - 2}", headers=h_mgr).json()
        assert hm_empty == []
    finally:
        _cleanup_org(org["org_id"])


def test_scheduled_email_report_types_distinct_bodies_and_csvs(client, monkeypatch):
    """Scheduled email reports honour report_type (breakdown, kpis, oee, summary) with matching CSV & title."""
    from pathlib import Path
    from app import main as app_main

    tag = uuid.uuid4().hex[:6].upper()
    org = _create_isolated_org_with_users(tag)
    try:
        h_mgr = _auth_header(client, org["users"]["maintenance_manager"]["email"], "Pass@12345")
        mgr_id = org["users"]["maintenance_manager"]["id"]
        yr = date.today().year

        with _db.SessionLocal() as db:
            asset = m.Asset(
                organization_id=org["org_id"],
                site_id=org["site_id"],
                code=f"EM-{tag}",
                name="Scheduled Email Lathe",
                category="Machining",
                tier="asset",
                criticality="A",
            )
            db.add(asset)
            db.flush()
            db.add_all([
                m.Job(
                    organization_id=org["org_id"],
                    site_id=org["site_id"],
                    wo_number=f"WO-EM1-{tag}",
                    type="repair",
                    din_type="repair",
                    asset_id=asset.id,
                    title="Lathe spindle fault",
                    status="closed",
                    created_by=mgr_id,
                    downtime_minutes=120.0,
                    created_at=datetime(yr, 2, 10, 9, 0, 0),
                ),
                m.Job(
                    organization_id=org["org_id"],
                    site_id=org["site_id"],
                    wo_number=f"WO-EM2-{tag}",
                    type="repair",
                    din_type="repair",
                    asset_id=asset.id,
                    title="Open guard repair",
                    status="in_progress",
                    created_by=mgr_id,
                    created_at=datetime(yr, 2, 12, 9, 0, 0),
                ),
                m.MaintenancePlan(
                    organization_id=org["org_id"],
                    site_id=org["site_id"],
                    code=f"PM-OVD-{tag}",
                    title="Overdue Spindle Check",
                    asset_id=asset.id,
                    trigger_type="calendar",
                    interval_days=30,
                    next_due_date=date.today() - timedelta(days=3),
                    active=True,
                ),
            ])
            db.commit()

        for rtype in ("breakdown", "kpis", "oee", "summary"):
            res = client.post(
                "/api/reports/schedule-email",
                headers=h_mgr,
                json={"email": f"{rtype}_{tag.lower()}@example.com", "frequency": "daily", "report_type": rtype},
            )
            assert res.status_code == 200, res.text

        captured: dict[str, dict] = {}

        async def fake_send(self, message):
            recips = [str(r) for r in message.recipients]
            rtype = recips[0].split("_")[0]
            att_text = ""
            if message.attachments:
                att = message.attachments[0]
                uf = att[0] if isinstance(att, tuple) else att
                att_file = getattr(uf, "file", uf)
                raw = att_file.read()
                att_text = raw.decode("utf-8") if isinstance(raw, bytes) else str(raw)
            captured[rtype] = {"subject": message.subject, "body": message.body, "csv": att_text}

        monkeypatch.setenv("MAIL_SERVER", "smtp.example.com")
        monkeypatch.setenv("MAIL_FROM", "noreply@example.com")
        monkeypatch.setenv("MAIL_PORT", "587")
        monkeypatch.setattr(app_main.FastMail, "send_message", fake_send)

        with _db.SessionLocal() as db:
            app_main.run_scheduled_pm_sweep(db)

        assert set(captured.keys()) == {"breakdown", "kpis", "oee", "summary"}

        assert "Breakdown Analysis" in captured["breakdown"]["subject"]
        assert "Breakdown Analysis" in captured["breakdown"]["body"]
        assert captured["breakdown"]["csv"].startswith('"WO Number","Asset Code"')
        assert f"WO-EM1-{tag}" in captured["breakdown"]["csv"]

        assert "EN 13306 Maintenance KPIs" in captured["kpis"]["subject"]
        assert "PM Compliance" in captured["kpis"]["body"]
        assert captured["kpis"]["csv"].startswith('"Metric","Value","Standard Reference"')
        assert "Wrench Time %" in captured["kpis"]["csv"]

        assert "OEE Equipment Effectiveness" in captured["oee"]["subject"]
        assert f"EM-{tag}" in captured["oee"]["body"]
        assert captured["oee"]["csv"].startswith('"Asset ID","Asset Name","Code"')
        assert f"EM-{tag}" in captured["oee"]["csv"]

        assert "Executive Maintenance Summary" in captured["summary"]["subject"]
        assert "Open Work Orders:" in captured["summary"]["body"]
        assert "Overdue PM Plans:" in captured["summary"]["body"]
        assert '"Open Work Orders"' in captured["summary"]["csv"]
        assert '"Overdue PM Plans"' in captured["summary"]["csv"]

        # Distinct payloads across all 4 types
        assert len({v["body"] for v in captured.values()}) == 4
        assert len({v["csv"] for v in captured.values()}) == 4
    finally:
        _cleanup_org(org["org_id"])


def test_report_schedule_permissions_and_delete_ownership(client):
    """Verify report.schedule RBAC grants/denials, auditor read-only access, ensure_builtin_roles sync, and delete ownership."""
    from sqlalchemy import select
    from app.main import ensure_builtin_roles
    from conftest import login

    # 1. Syncing an existing DB grants report.schedule to plant_head, maintenance_manager, quality_manager (NOT auditor)
    with _db.SessionLocal() as db:
        for rn in ("plant_head", "maintenance_manager", "quality_manager"):
            row = db.scalar(select(m.CustomRole).where(m.CustomRole.name == rn))
            row.privileges = [p for p in (row.privileges or []) if p != "report.schedule"]
        db.commit()
        ensure_builtin_roles(db)
        for rn in ("plant_head", "maintenance_manager", "quality_manager"):
            row = db.scalar(select(m.CustomRole).where(m.CustomRole.name == rn))
            assert "report.schedule" in (row.privileges or [])
        aud_row = db.scalar(select(m.CustomRole).where(m.CustomRole.name == "auditor"))
        assert "report.schedule" not in (aud_row.privileges or [])

    h_admin = login(client, "superadmin@cmms.test", "SuperAdmin@123")
    h_plant = login(client, "planthead@cmms.test", "PlantHead@123")
    h_mgr = login(client, "manager@cmms.test", "Manager@123")
    h_qual = login(client, "quality@cmms.test", "Quality@123")
    h_auditor = login(client, "auditor@cmms.test", "Audit@123")

    priv_res = client.get("/api/roles/privileges", headers=h_admin)
    assert priv_res.status_code == 200
    assert "report.schedule" in priv_res.json()["Reports, KPIs & Analytics"]

    # 2. Auditor can view Reports and list schedules, but gets 403 on create
    assert client.get("/api/reports/kpis", headers=h_auditor).status_code == 200
    assert client.get("/api/reports/schedules", headers=h_auditor).status_code == 200
    assert (
        client.post(
            "/api/reports/schedule-email",
            headers=h_auditor,
            json={"email": "aud@example.com", "frequency": "weekly", "report_type": "kpis"},
        ).status_code
        == 403
    )

    # 3. Plant Head, Maintenance Manager, Quality Manager can all create schedules (200)
    created_ids = []
    for label, hdr in (("ph", h_plant), ("mm", h_mgr), ("qm", h_qual)):
        r = client.post(
            "/api/reports/schedule-email",
            headers=hdr,
            json={"email": f"{label}_perm@example.com", "frequency": "daily", "report_type": "breakdown"},
        )
        assert r.status_code == 200, r.text
        created_ids.append((label, hdr, r.json()["id"]))

    mgr_sched_id = next(sid for lbl, _, sid in created_ids if lbl == "mm")
    ph_sched_id = next(sid for lbl, _, sid in created_ids if lbl == "ph")
    qm_sched_id = next(sid for lbl, _, sid in created_ids if lbl == "qm")

    try:
        # Auditor gets 403 on delete
        assert client.delete(f"/api/reports/schedules/{mgr_sched_id}", headers=h_auditor).status_code == 403

        # Other managers (with report.schedule) cannot delete someone else's schedule -> 403
        assert client.delete(f"/api/reports/schedules/{mgr_sched_id}", headers=h_plant).status_code == 403
        assert client.delete(f"/api/reports/schedules/{mgr_sched_id}", headers=h_qual).status_code == 403

        # Creator can delete their own schedule -> 200; Admin can delete another user's schedule -> 200
        assert client.delete(f"/api/reports/schedules/{ph_sched_id}", headers=h_plant).status_code == 200
        assert client.delete(f"/api/reports/schedules/{mgr_sched_id}", headers=h_admin).status_code == 200
        assert client.delete(f"/api/reports/schedules/{qm_sched_id}", headers=h_admin).status_code == 200
    finally:
        for _, _, sid in created_ids:
            client.delete(f"/api/reports/schedules/{sid}", headers=h_admin)





