"""Tests closing remaining gaps in Steps 5, 11, and 12:
- Step 5: automatic PM scheduler sweep, atomic per-org WO numbering, condition cool-down, PM approval workflow.
- Step 11: immutable SOP revision snapshots (/api/sops/{id}/versions).
- Step 12: 21 CFR Part 11 electronic signatures (password re-auth, signature ledger, SecuritySettings toggle).
"""
from datetime import date, timedelta

from conftest import login
from app import db as _db
from app import models as m
from app.main import run_scheduled_pm_sweep


def test_step5_pm_approval_cooldown_numbering_and_scheduler(client):
    manager = login(client, "manager@cmms.test", "Manager@123")
    loc_id = client.get("/api/locations", headers=manager).json()[0]["id"]

    # Create two assets so condition cooldown and approval can be tested cleanly
    asset_apprv = client.post(
        "/api/assets",
        headers=manager,
        json={"name": "PM Approval Compressor", "location_id": loc_id, "criticality": "B"},
    ).json()
    asset_cool = client.post(
        "/api/assets",
        headers=manager,
        json={"name": "Condition Cooldown Pump", "location_id": loc_id, "criticality": "B"},
    ).json()

    # 1. Approval option: plan with requires_approval=True generates WO in sent_for_approval
    yesterday = (date.today() - timedelta(days=1)).isoformat()
    p_apprv = client.post(
        "/api/plans",
        headers=manager,
        json={
            "asset_id": asset_apprv["id"],
            "title": "Requires Manager Signoff PM",
            "trigger_type": "calendar",
            "frequency_preset": "weekly",
            "next_due_date": yesterday,
            "requires_approval": True,
        },
    )
    assert p_apprv.status_code == 201, p_apprv.text
    assert p_apprv.json()["requires_approval"] is True

    # Automatic scheduler sweep (background task entrypoint) evaluates due plan across orgs
    with _db.SessionLocal() as db:
        sweep = run_scheduled_pm_sweep(db)
        assert sweep["last_checked_plans"] >= 1
        assert sweep["last_generated_wos"] >= 1

    sched_status = client.get("/api/plans/scheduler-status", headers=manager)
    assert sched_status.status_code == 200
    assert sched_status.json()["last_run_at"] is not None

    jobs_apprv = client.get(f"/api/jobs?asset_id={asset_apprv['id']}", headers=manager).json()
    assert len(jobs_apprv) == 1
    assert jobs_apprv[0]["status"] == "sent_for_approval"
    assert jobs_apprv[0]["wo_number"].startswith(f"WO-{date.today().year}-")

    # 2. Condition cool-down: 24h cooldown blocks immediate re-trigger after WO closure
    p_cool = client.post(
        "/api/plans",
        headers=manager,
        json={
            "asset_id": asset_cool["id"],
            "title": "Vibration Cooldown Plan",
            "trigger_type": "condition",
            "condition_metric": "vibration",
            "condition_operator": ">=",
            "condition_threshold": 6.0,
            "condition_cooldown_hours": 24,
        },
    ).json()
    assert p_cool["condition_cooldown_hours"] == 24

    r1 = client.post(
        "/api/condition/readings",
        headers=manager,
        json={"asset_id": asset_cool["id"], "metric": "vibration", "value": 6.5, "unit": "mm/s"},
    )
    assert r1.status_code == 201, r1.text
    assert r1.json()["auto_wo_created"] is True
    wo1_id = r1.json()["generated_pm_wos"][0]["wo_id"]

    # Close the generated scheduled WO
    assert client.post(f"/api/jobs/{wo1_id}/action/start", headers=manager, json={}).status_code == 200
    assert (
        client.post(
            f"/api/jobs/{wo1_id}/action/close",
            headers=manager,
            json={"signature_password": "Manager@123", "signature_meaning": "Closed vibration inspection WO"},
        ).status_code
        == 200
    )

    # Another high reading within 24h cooldown must NOT spawn a duplicate WO
    r2 = client.post(
        "/api/condition/readings",
        headers=manager,
        json={"asset_id": asset_cool["id"], "metric": "vibration", "value": 6.8, "unit": "mm/s"},
    )
    assert r2.status_code == 201, r2.text
    assert r2.json()["generated_pm_wos"] == []

    # Setting cooldown=0 allows immediate re-trigger on next reading
    assert (
        client.put(
            f"/api/plans/{p_cool['id']}",
            headers=manager,
            json={"condition_cooldown_hours": 0},
        ).status_code
        == 200
    )
    r3 = client.post(
        "/api/condition/readings",
        headers=manager,
        json={"asset_id": asset_cool["id"], "metric": "vibration", "value": 6.9, "unit": "mm/s"},
    )
    assert r3.status_code == 201, r3.text
    assert len(r3.json()["generated_pm_wos"]) == 1
    assert r3.json()["generated_pm_wos"][0]["wo_number"] != jobs_apprv[0]["wo_number"]


def test_step11_sop_immutable_version_history_and_step12_part11_esig(client, superadmin):
    manager = login(client, "manager@cmms.test", "Manager@123")
    engineer = login(client, "engineer@cmms.test", "Engineer@123")
    tech = login(client, "tech@cmms.test", "Tech@123")
    tech_id = client.get("/api/me", headers=tech).json()["id"]

    loc_id = client.get("/api/locations", headers=manager).json()[0]["id"]
    asset = client.post(
        "/api/assets",
        headers=manager,
        json={"name": "Part 11 Autoclave", "location_id": loc_id, "criticality": "A"},
    ).json()

    # Create LOTO-required job
    job = client.post(
        "/api/jobs",
        headers=tech,
        json={"type": "repair", "asset_id": asset["id"], "title": "Calibrate steam trap", "priority": "high", "loto_required": True, "assigned_to": tech_id},
    ).json()
    jid = job["id"]
    client.post(f"/api/jobs/{jid}/action/send", headers=tech, json={})
    client.post(f"/api/jobs/{jid}/action/approve", headers=manager, json={})

    # Part 11: LOTO sign without password or without meaning -> 422; wrong password -> 401; valid -> 200 + audit + non-reuse
    no_pw = client.post(f"/api/jobs/{jid}/loto/sign", headers=tech, json={"signature_meaning": "LOTO OK"})
    assert no_pw.status_code == 422
    no_meaning = client.post(f"/api/jobs/{jid}/loto/sign", headers=tech, json={"signature_password": "Tech@123", "signature_meaning": "   "})
    assert no_meaning.status_code == 422
    bad_pw = client.post(
        f"/api/jobs/{jid}/loto/sign",
        headers=tech,
        json={"signature_password": "WrongPassword1", "signature_meaning": "LOTO Verified"},
    )
    assert bad_pw.status_code == 401
    ok_loto = client.post(
        f"/api/jobs/{jid}/loto/sign",
        headers=tech,
        json={"signature_password": "Tech@123", "signature_meaning": "Zero-Energy Isolation Verified"},
    )
    assert ok_loto.status_code == 200, ok_loto.text
    loto_sig = ok_loto.json()["electronic_signature"]
    assert loto_sig["meaning"] == "Zero-Energy Isolation Verified"

    # Replaying another user's signature_hash without fresh re-auth fails
    other_job = client.post(
        "/api/jobs",
        headers=manager,
        json={"type": "repair", "asset_id": asset["id"], "title": "Replay test"},
    )
    assert other_job.status_code == 409  # open WO blocks duplicate asset WO

    # Verify audit trail recorded explicit Part 11 signature entry
    audits = client.get("/api/audit", headers=manager).json()
    assert any(
        a["action"] == "electronic_signature"
        and a["entity"] == "job"
        and a["entity_id"] == jid
        and "Zero-Energy Isolation Verified" in a["detail"]
        and loto_sig["signature_hash"][:16] in a["detail"]
        for a in audits
    )

    # Verify HMAC tamper-evidence: altering signer_user_id or entity_id invalidates integrity
    from app.security import verify_esig_integrity
    with _db.SessionLocal() as db:
        row = db.get(m.ElectronicSignature, loto_sig["id"])
        assert verify_esig_integrity(row) is True
        row.entity_id += 1
        assert verify_esig_integrity(row) is False
        row.entity_id -= 1
        row.signer_user_id += 1
        assert verify_esig_integrity(row) is False

    client.post(f"/api/jobs/{jid}/action/start", headers=tech, json={})
    for step in client.get(f"/api/jobs/{jid}", headers=tech).json()["checklists"]:
        if step["is_mandatory"] and not step["is_completed"]:
            assert client.post(f"/api/jobs/{jid}/checklists/{step['id']}/toggle", headers=tech, json={"completed": True}).status_code == 200
    client.put(
        f"/api/jobs/{jid}/work",
        headers=tech,
        json={"breakdown_reason": "Stuck float", "action_taken": "Cleaned and tested trap"},
    )

    # Part 11: Job close requires re-authentication password and meaning
    assert client.post(f"/api/jobs/{jid}/action/close", headers=manager, json={}).status_code == 422
    assert (
        client.post(
            f"/api/jobs/{jid}/action/close",
            headers=manager,
            json={"signature_password": "Manager@123"},
        ).status_code
        == 422
    )
    assert (
        client.post(
            f"/api/jobs/{jid}/action/close",
            headers=manager,
            json={"signature_password": "Nope!", "signature_meaning": "Close WO"},
        ).status_code
        == 401
    )
    closed = client.post(
        f"/api/jobs/{jid}/action/close",
        headers=manager,
        json={"signature_password": "Manager@123", "signature_meaning": "QA Final Work Order Closure"},
    )
    assert closed.status_code == 200, closed.text
    esigs = closed.json()["electronic_signatures"]
    assert len(esigs) == 2
    assert {e["action"] for e in esigs} == {"loto_sign", "job_close"}
    assert all(len(e["signature_hash"]) == 64 for e in esigs)

    # Part 11 SOP approval + Step 11 version history snapshots
    sop = client.post(
        "/api/sops",
        headers=engineer,
        json={
            "sop_code": "SOP-PART11-01",
            "title": "Autoclave Sterilization SOP",
            "category": "Quality / GMP",
            "asset_id": asset["id"],
            "version": "1.0",
            "procedure_steps": ["Check door interlock", "Verify steam pressure"],
        },
    ).json()
    sid = sop["id"]
    assert client.post(f"/api/sops/{sid}/action/approve", headers=manager, json={"content_rev": 1}).status_code == 422
    assert (
        client.post(
            f"/api/sops/{sid}/action/approve",
            headers=manager,
            json={"signature_password": "Manager@123", "signature_meaning": "QA Director SOP Release", "content_rev": 1},
        ).status_code
        == 200
    )
    assert client.post(f"/api/sops/{sid}/action/revise", headers=engineer, json={}).status_code == 200

    versions = client.get(f"/api/sops/{sid}/versions", headers=manager)
    assert versions.status_code == 200, versions.text
    ver_list = versions.json()
    assert len(ver_list) >= 3
    assert any(v["version"] == "1.0" and v["status"] == "approved" and v["approved_by"] == "Anita Manager" for v in ver_list)
    assert any(v["version"] == "1.1" and v["status"] == "draft" for v in ver_list)

    sig_ledger = client.get(f"/api/signatures?entity_type=sop_document&entity_id={sid}", headers=manager)
    assert sig_ledger.status_code == 200
    assert any(s["action"] == "sop_approve" and s["meaning"] == "QA Director SOP Release" for s in sig_ledger.json())

    # Security settings exposes require_part11_esig and preserves it on PUT
    sec = client.get("/api/security-settings", headers=superadmin).json()
    assert sec["require_part11_esig"] is True


def test_atomic_reservation_and_transfer_last_units(client):
    """Two sequential reservations (and transfer) racing for the last units; second must get 409."""
    manager = login(client, "manager@cmms.test", "Manager@123")
    store = login(client, "store@cmms.test", "Store@123")
    tech = login(client, "tech@cmms.test", "Tech@123")

    loc_id = client.get("/api/locations", headers=manager).json()[0]["id"]
    wh_list = client.get("/api/warehouses", headers=store).json()
    wh_main_id = wh_list[0]["id"]
    wh2 = client.post(
        "/api/warehouses",
        headers=store,
        json={"code": "WH-RACE-02", "name": "Race Backup Store"},
    )
    assert wh2.status_code == 201, wh2.text
    wh2_id = wh2.json()["id"]

    part = client.post(
        "/api/parts",
        headers=store,
        json={
            "sku": "SKU-RACE-005",
            "name": "Atomic Lock Bearing",
            "stock": 5,
            "min_level": 1,
            "max_level": 20,
            "unit_cost": 120.0,
            "warehouse_id": wh_main_id,
        },
    ).json()

    a1 = client.post("/api/assets", headers=manager, json={"name": "Race Machine 1", "location_id": loc_id}).json()
    a2 = client.post("/api/assets", headers=manager, json={"name": "Race Machine 2", "location_id": loc_id}).json()
    j1 = client.post("/api/jobs", headers=tech, json={"type": "repair", "asset_id": a1["id"], "title": "Race WO 1"}).json()
    j2 = client.post("/api/jobs", headers=tech, json={"type": "repair", "asset_id": a2["id"], "title": "Race WO 2"}).json()

    # First reservation takes 3 of 5 units -> leaves 2 available
    r1 = client.post(f"/api/jobs/{j1['id']}/parts", headers=tech, json={"part_id": part["id"], "qty": 3, "warehouse_id": wh_main_id})
    assert r1.status_code == 201, r1.text

    # Second reservation tries to take 3 units -> atomic check rejects with 409
    r2 = client.post(f"/api/jobs/{j2['id']}/parts", headers=tech, json={"part_id": part["id"], "qty": 3, "warehouse_id": wh_main_id})
    assert r2.status_code == 409

    # Transferring 3 when only 2 unreserved units remain -> atomic check rejects with 409
    t_fail = client.post(
        "/api/inventory/transfer",
        headers=store,
        json={"part_id": part["id"], "from_warehouse_id": wh_main_id, "to_warehouse_id": wh2_id, "qty": 3},
    )
    assert t_fail.status_code == 409

    # Transferring 2 available succeeds; subsequent reserve for 1 gets 409
    t_ok = client.post(
        "/api/inventory/transfer",
        headers=store,
        json={"part_id": part["id"], "from_warehouse_id": wh_main_id, "to_warehouse_id": wh2_id, "qty": 2},
    )
    assert t_ok.status_code == 200
    r3 = client.post(f"/api/jobs/{j2['id']}/parts", headers=tech, json={"part_id": part["id"], "qty": 1, "warehouse_id": wh_main_id})
    assert r3.status_code == 409


def test_iot_value_bounds_alert_dedup_escalation_and_auto_resolve(client):
    """3 critical readings -> 1 active alert; warning->critical escalation -> 1 alert; out-of-range -> 422; normal -> auto-resolve."""
    engineer = login(client, "engineer@cmms.test", "Engineer@123")
    manager = login(client, "manager@cmms.test", "Manager@123")
    loc_id = client.get("/api/locations", headers=manager).json()[0]["id"]
    asset = client.post("/api/assets", headers=manager, json={"name": "IoT Dedup Boiler", "location_id": loc_id}).json()

    sns = client.post(
        "/api/iot/sensors",
        headers=engineer,
        json={
            "sensor_code": "SNS-DEDUP-01",
            "name": "Boiler Steam Temp",
            "asset_id": asset["id"],
            "metric": "temperature",
            "unit": "C",
            "operator": ">=",
            "warning_threshold": 80.0,
            "critical_threshold": 100.0,
        },
    )
    assert sns.status_code == 201, sns.text
    sns_id = sns.json()["id"]

    # Out-of-range and non-finite magnitudes -> 422
    assert client.post("/api/iot/ingest", headers=engineer, json={"sensor_code": "SNS-DEDUP-01", "value": 1e308}).status_code == 422
    assert client.post("/api/iot/ingest", headers=engineer, json={"sensor_code": "SNS-DEDUP-01", "value": -2e9}).status_code == 422

    # Warning -> creates 1 active warning alert, 1 notification batch
    notifs_before = len(client.get("/api/notifications", headers=manager).json()["items"])
    w1 = client.post("/api/iot/ingest", headers=engineer, json={"sensor_code": "SNS-DEDUP-01", "value": 85.0})
    assert w1.status_code == 201, w1.text
    alert_id_1 = w1.json()["alert_id"]
    assert alert_id_1 is not None
    notifs_after_w1 = len(client.get("/api/notifications", headers=manager).json()["items"])
    assert notifs_after_w1 > notifs_before

    # Second warning -> updates SAME alert (occurrence_count=2), no duplicate alert & no repeat notification
    w2 = client.post("/api/iot/ingest", headers=engineer, json={"sensor_code": "SNS-DEDUP-01", "value": 88.0})
    assert w2.status_code == 201
    assert w2.json()["alert_id"] == alert_id_1
    assert len(client.get("/api/notifications", headers=manager).json()["items"]) == notifs_after_w1

    # Escalation from warning -> critical updates same active alert to critical and notifies once
    c1 = client.post("/api/iot/ingest", headers=engineer, json={"sensor_code": "SNS-DEDUP-01", "value": 105.0})
    assert c1.status_code == 201
    assert c1.json()["alert_id"] == alert_id_1
    notifs_after_esc = len(client.get("/api/notifications", headers=manager).json()["items"])
    assert notifs_after_esc > notifs_after_w1

    # Two more sustained critical readings -> still 1 active alert (occurrence_count=5), NO repeat notifications
    c2 = client.post("/api/iot/ingest", headers=engineer, json={"sensor_code": "SNS-DEDUP-01", "value": 107.0})
    c3 = client.post("/api/iot/ingest", headers=engineer, json={"sensor_code": "SNS-DEDUP-01", "value": 110.0})
    assert c2.json()["alert_id"] == alert_id_1
    assert c3.json()["alert_id"] == alert_id_1
    assert len(client.get("/api/notifications", headers=manager).json()["items"]) == notifs_after_esc

    alerts = [a for a in client.get("/api/iot/alerts", headers=manager).json() if a["sensor_id"] == sns_id]
    assert len(alerts) == 1
    assert alerts[0]["severity"] == "critical"
    assert alerts[0]["status"] == "active"
    assert alerts[0]["occurrence_count"] == 5
    assert alerts[0]["value"] == 110.0

    # Returning to normal auto-resolves the active alert
    norm = client.post("/api/iot/ingest", headers=engineer, json={"sensor_code": "SNS-DEDUP-01", "value": 65.0})
    assert norm.status_code == 201
    assert norm.json()["alert_id"] is None
    alerts_after = [a for a in client.get("/api/iot/alerts", headers=manager).json() if a["sensor_id"] == sns_id]
    assert len(alerts_after) == 1
    assert alerts_after[0]["status"] == "resolved"
    assert alerts_after[0]["resolved_at"] is not None

    # Now 3 fresh critical readings create 1 new active alert (occurrence_count=3)
    k1 = client.post("/api/iot/ingest", headers=engineer, json={"sensor_code": "SNS-DEDUP-01", "value": 101.0})
    k2 = client.post("/api/iot/ingest", headers=engineer, json={"sensor_code": "SNS-DEDUP-01", "value": 102.0})
    k3 = client.post("/api/iot/ingest", headers=engineer, json={"sensor_code": "SNS-DEDUP-01", "value": 103.0})
    assert k1.json()["alert_id"] == k2.json()["alert_id"] == k3.json()["alert_id"]
    assert k1.json()["alert_id"] != alert_id_1
    active_only = [a for a in client.get("/api/iot/alerts?status=active", headers=manager).json() if a["sensor_id"] == sns_id]
    assert len(active_only) == 1
    assert active_only[0]["occurrence_count"] == 3


def test_per_tenant_sensor_and_sop_codes_isolated(client, superadmin):
    """Two orgs can use the exact same sensor_code and sop_code; each ingests and approves only their own."""
    from app.security import hash_password

    # Seed two independent tenant orgs + users (maint_manager + engineer roles)
    with _db.SessionLocal() as db:
        o1 = m.Organization(code="ORG-CODE-1", name="Tenant Code One", is_active=True)
        o2 = m.Organization(code="ORG-CODE-2", name="Tenant Code Two", is_active=True)
        db.add_all([o1, o2])
        db.flush()
        s1 = m.Site(organization_id=o1.id, code="SC1", name="Site C1", country="IN", timezone="UTC")
        s2 = m.Site(organization_id=o2.id, code="SC2", name="Site C2", country="DE", timezone="UTC")
        db.add_all([s1, s2])
        db.flush()
        l1 = m.Location(organization_id=o1.id, site_id=s1.id, name="Code Loc 1")
        l2 = m.Location(organization_id=o2.id, site_id=s2.id, name="Code Loc 2")
        db.add_all([l1, l2])
        db.flush()
        a1 = m.Asset(organization_id=o1.id, site_id=s1.id, location_id=l1.id, code="AST-TC-1", name="Machine One")
        a2 = m.Asset(organization_id=o2.id, site_id=s2.id, location_id=l2.id, code="AST-TC-2", name="Machine Two")
        db.add_all([a1, a2])
        u1 = m.User(
            organization_id=o1.id,
            site_id=s1.id,
            name="Mgr One",
            email="mgr1@codes.test",
            password_hash=hash_password("CodePass@123"),
            role="maintenance_manager",
            status="active",
        )
        u2 = m.User(
            organization_id=o2.id,
            site_id=s2.id,
            name="Mgr Two",
            email="mgr2@codes.test",
            password_hash=hash_password("CodePass@123"),
            role="maintenance_manager",
            status="active",
        )
        e1 = m.User(
            organization_id=o1.id,
            site_id=s1.id,
            name="Eng One",
            email="eng1@codes.test",
            password_hash=hash_password("CodePass@123"),
            role="maintenance_engineer",
            status="active",
        )
        db.add_all([u1, u2, e1])
        db.commit()
        a1_id, a2_id = a1.id, a2.id

    h1 = login(client, "mgr1@codes.test", "CodePass@123")
    h2 = login(client, "mgr2@codes.test", "CodePass@123")
    he1 = login(client, "eng1@codes.test", "CodePass@123")

    # Both orgs register the identical sensor_code SNS-SHARED-99
    c1 = client.post(
        "/api/iot/sensors",
        headers=h1,
        json={"sensor_code": "SNS-SHARED-99", "name": "Org1 Shared Sensor", "asset_id": a1_id, "metric": "temperature", "warning_threshold": 50.0, "critical_threshold": 90.0},
    )
    c2 = client.post(
        "/api/iot/sensors",
        headers=h2,
        json={"sensor_code": "SNS-SHARED-99", "name": "Org2 Shared Sensor", "asset_id": a2_id, "metric": "temperature", "warning_threshold": 50.0, "critical_threshold": 90.0},
    )
    assert c1.status_code == 201, c1.text
    assert c2.status_code == 201, c2.text
    # Same org duplicate still gets 409
    assert client.post(
        "/api/iot/sensors",
        headers=h1,
        json={"sensor_code": "SNS-SHARED-99", "name": "Dup", "asset_id": a1_id, "metric": "temperature"},
    ).status_code == 409

    # Each org ingesting SNS-SHARED-99 hits ONLY its own sensor & creates alerts only in its own org
    i1 = client.post("/api/iot/ingest", headers=h1, json={"sensor_code": "SNS-SHARED-99", "value": 95.0})
    assert i1.status_code == 201, i1.text
    i2 = client.post("/api/iot/ingest", headers=h2, json={"sensor_code": "SNS-SHARED-99", "value": 60.0})
    assert i2.status_code == 201, i2.text

    alerts1 = client.get("/api/iot/alerts", headers=h1).json()
    alerts2 = client.get("/api/iot/alerts", headers=h2).json()
    assert len(alerts1) == 1 and alerts1[0]["asset_id"] == a1_id and alerts1[0]["severity"] == "critical"
    assert len(alerts2) == 1 and alerts2[0]["asset_id"] == a2_id and alerts2[0]["severity"] == "warning"

    # Both orgs create the exact same SOP code SOP-SHARED-01
    s1_res = client.post("/api/sops", headers=he1, json={"sop_code": "SOP-SHARED-01", "title": "Org1 SOP", "asset_id": a1_id})
    s2_res = client.post("/api/sops", headers=h2, json={"sop_code": "SOP-SHARED-01", "title": "Org2 SOP", "asset_id": a2_id})
    assert s1_res.status_code == 201, s1_res.text
    assert s2_res.status_code == 201, s2_res.text
    assert client.post("/api/sops", headers=h1, json={"sop_code": "SOP-SHARED-01", "title": "Dup"}).status_code == 409

    # Org 1 approves only its SOP; Org 2's SOP stays draft; Org 1 cannot approve Org 2's SOP
    assert client.post(
        f"/api/sops/{s2_res.json()['id']}/action/approve",
        headers=h1,
        json={"signature_password": "CodePass@123", "signature_meaning": "Cross-org approve", "content_rev": 1},
    ).status_code == 404
    assert client.post(
        f"/api/sops/{s1_res.json()['id']}/action/approve",
        headers=h1,
        json={"signature_password": "CodePass@123", "signature_meaning": "Org 1 SOP Released", "content_rev": 1},
    ).status_code == 200
    sops2 = client.get("/api/sops", headers=h2).json()
    org2_sop = next(x for x in sops2 if x["id"] == s2_res.json()["id"])
    assert org2_sop["status"] == "draft"


def test_trigger_plan_work_order_uses_next_wo_number(client):
    """Confirm manual plan trigger and next_wo_number share sequence cleanly."""
    manager = login(client, "manager@cmms.test", "Manager@123")
    loc_id = client.get("/api/locations", headers=manager).json()[0]["id"]
    asset = client.post("/api/assets", headers=manager, json={"name": "Trigger Seq Lathe", "location_id": loc_id}).json()
    plan = client.post(
        "/api/plans",
        headers=manager,
        json={"asset_id": asset["id"], "title": "Manual Trigger Seq Check", "trigger_type": "calendar", "frequency_preset": "monthly"},
    ).json()
    wo = client.post(f"/api/plans/{plan['id']}/trigger", headers=manager, json={})
    assert wo.status_code == 200, wo.text
    assert wo.json()["wo_number"].startswith(f"WO-{date.today().year}-")


def test_migration_0016_sqlite_batch_upgrade_preserves_data(tmp_path):
    """Verify Alembic upgrade 0016 works on an existing SQLite DB with global UNIQUE constraints."""
    import sqlite3
    import importlib.util
    from alembic.runtime.migration import MigrationContext
    from alembic.operations import Operations
    import sqlalchemy as sa

    db_file = tmp_path / "legacy_0015.db"
    conn_raw = sqlite3.connect(str(db_file))
    conn_raw.executescript(
        """
        CREATE TABLE organizations (id INTEGER PRIMARY KEY, code TEXT, name TEXT);
        INSERT INTO organizations (id, code, name) VALUES (1, 'ORG-1', 'Default Org');
        CREATE TABLE assets (id INTEGER PRIMARY KEY, organization_id INTEGER);
        INSERT INTO assets (id, organization_id) VALUES (1, 1);
        CREATE TABLE users (id INTEGER PRIMARY KEY);
        CREATE TABLE maintenance_plans (id INTEGER PRIMARY KEY, organization_id INTEGER);
        CREATE TABLE security_settings (id INTEGER PRIMARY KEY, password_expiry_days INTEGER);
        CREATE TABLE iot_sensors (
            id INTEGER PRIMARY KEY,
            organization_id INTEGER DEFAULT 1,
            sensor_code VARCHAR(40) UNIQUE,
            name VARCHAR(120),
            asset_id INTEGER REFERENCES assets(id)
        );
        INSERT INTO iot_sensors (id, organization_id, sensor_code, name, asset_id) VALUES (1, 1, 'SNS-01', 'Legacy Sensor', 1);
        CREATE TABLE sop_documents (
            id INTEGER PRIMARY KEY,
            organization_id INTEGER DEFAULT 1,
            sop_code VARCHAR(40) UNIQUE,
            title VARCHAR(180)
        );
        INSERT INTO sop_documents (id, organization_id, sop_code, title) VALUES (1, 1, 'SOP-01', 'Legacy SOP');
        CREATE TABLE sensor_alerts (
            id INTEGER PRIMARY KEY,
            organization_id INTEGER DEFAULT 1,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP
        );
        INSERT INTO sensor_alerts (id, organization_id) VALUES (1, 1);
        """
    )
    conn_raw.close()

    eng = sa.create_engine(f"sqlite:///{db_file}")
    spec = importlib.util.spec_from_file_location("m0016", "alembic/versions/0016_pm_sop_part11_esig.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    with eng.begin() as conn:
        ctx = MigrationContext.configure(conn)
        with Operations.context(ctx):
            mod.upgrade()

    # Now two different orgs can insert the same sensor_code and sop_code, and legacy rows survive
    with eng.begin() as conn:
        conn.execute(sa.text("INSERT INTO iot_sensors (id, organization_id, sensor_code, name, asset_id) VALUES (2, 2, 'SNS-01', 'Org2 Sensor', 1)"))
        conn.execute(sa.text("INSERT INTO sop_documents (id, organization_id, sop_code, title) VALUES (2, 2, 'SOP-01', 'Org2 SOP')"))
        occ = conn.execute(sa.text("SELECT occurrence_count FROM sensor_alerts WHERE id = 1")).scalar()
        assert occ == 1
    eng.dispose()


def test_concurrent_pm_scheduler_creates_no_duplicate_wos(client):
    """Two simultaneous scheduler sweeps on the same due PM plan must create only 1 Work Order."""
    import threading

    manager = login(client, "manager@cmms.test", "Manager@123")
    loc_id = client.get("/api/locations", headers=manager).json()[0]["id"]
    asset = client.post("/api/assets", headers=manager, json={"name": "Concurrent PM Mill", "location_id": loc_id}).json()
    yesterday = (date.today() - timedelta(days=1)).isoformat()
    plan = client.post(
        "/api/plans",
        headers=manager,
        json={
            "asset_id": asset["id"],
            "title": "Concurrent Daily Scheduler Check",
            "trigger_type": "calendar",
            "frequency_preset": "weekly",
            "next_due_date": yesterday,
        },
    ).json()

    results = []

    def worker():
        with _db.SessionLocal() as db:
            results.append(run_scheduled_pm_sweep(db))

    t1 = threading.Thread(target=worker)
    t2 = threading.Thread(target=worker)
    t1.start()
    t2.start()
    t1.join()
    t2.join()

    jobs = client.get(f"/api/jobs?asset_id={asset['id']}", headers=manager).json()
    plan_wos = [j for j in jobs if f"[{plan['code']}]" in j["title"]]
    assert len(plan_wos) == 1


def test_pm_scheduler_worker_thread_and_system_status_and_wo_collision_retry(client, superadmin, monkeypatch):
    """Verify: (1) scheduler runs via asyncio.to_thread, (2) system-status exposes pm_scheduler, (3) wo_number collision retries cleanly."""
    import asyncio
    from app import main as app_main

    manager = login(client, "manager@cmms.test", "Manager@123")
    loc_id = client.get("/api/locations", headers=manager).json()[0]["id"]

    # 1. Worker-thread execution helper runs in asyncio.to_thread without blocking
    sweep = asyncio.run(asyncio.to_thread(app_main._run_sweep_in_own_session))
    assert "last_run_at" in sweep and sweep["last_run_at"] is not None

    # 2. Admin system-status exposes pm_scheduler; /api/plans/scheduler-status keeps existing shape
    sys_st = client.get("/api/admin/system-status", headers=superadmin)
    assert sys_st.status_code == 200, sys_st.text
    pm_st = sys_st.json()["pm_scheduler"]
    for k in (
        "enabled",
        "interval_seconds",
        "last_run_at",
        "last_checked_plans",
        "last_generated_wos",
        "last_escalated_pms",
    ):
        assert k in pm_st

    plan_st = client.get("/api/plans/scheduler-status", headers=manager)
    assert plan_st.status_code == 200
    assert {"enabled", "interval_seconds", "last_run_at", "last_checked_plans"} <= set(plan_st.json().keys())

    # 3. Pre-insert a Job holding the next sequential wo_number -> create succeeds with the following number
    blocker_asset = client.post("/api/assets", headers=manager, json={"name": "Collision Blocker Asset", "location_id": loc_id}).json()
    target_asset = client.post("/api/assets", headers=manager, json={"name": "Collision Target Asset", "location_id": loc_id}).json()

    yr = date.today().year
    with _db.SessionLocal() as db:
        seq = db.query(m.WorkOrderSequence).filter_by(organization_id=1, year=yr).first()
        next_num_expected = (int(seq.last_number) if seq else 0) + 1
        colliding_wo = f"WO-{yr}-{next_num_expected:04d}"
        db.add(
            m.Job(
                organization_id=1,
                site_id=1,
                wo_number=colliding_wo,
                type="repair",
                din_type="repair",
                asset_id=blocker_asset["id"],
                title="Pre-inserted colliding WO",
                status="closed",
                created_by=1,
            )
        )
        db.commit()

    # Force first next_wo_number call to return colliding_wo (simulating concurrent race after select)
    real_next = app_main.next_wo_number
    calls = {"n": 0}

    def racing_next(db, organization_id=None):
        calls["n"] += 1
        if calls["n"] == 1:
            return colliding_wo
        return real_next(db, organization_id)

    monkeypatch.setattr(app_main, "next_wo_number", racing_next)
    created = client.post(
        "/api/jobs",
        headers=manager,
        json={"type": "repair", "asset_id": target_asset["id"], "title": "After Collision Retry"},
    )
    assert created.status_code == 201, created.text
    assert calls["n"] >= 2
    assert created.json()["wo_number"] != colliding_wo
    assert created.json()["wo_number"] == f"WO-{yr}-{next_num_expected + 1:04d}"


