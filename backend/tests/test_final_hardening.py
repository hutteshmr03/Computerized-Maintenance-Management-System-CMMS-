"""Regression tests for final hardening items 1-4."""
from datetime import datetime, timedelta
import os
import uuid

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect as sa_inspect, select, text

from conftest import login
from app import models as m
from app.db import SessionLocal, normalize_database_url
from app.db import utcnow


DEMO_ADMIN = ("superadmin@cmms.test", "SuperAdmin@123")
DEMO_MGR = ("manager@cmms.test", "Manager@123")
DEMO_ENG = ("engineer@cmms.test", "Engineer@123")
DEMO_TECH = ("tech@cmms.test", "Tech@123")
DEMO_STORE = ("store@cmms.test", "Store@123")
DEMO_QA = ("quality@cmms.test", "Quality@123")
DEMO_PH = ("planthead@cmms.test", "PlantHead@123")


def test_offline_replay_header_rejects_mismatched_user(client):
    tech = login(client, *DEMO_TECH)
    mgr = login(client, *DEMO_MGR)
    tech_id = client.get("/api/me", headers=tech).json()["id"]
    mgr_id = client.get("/api/me", headers=mgr).json()["id"]

    # Matching X-Offline-User-Id succeeds
    ok = client.get("/api/me", headers={**tech, "X-Offline-User-Id": str(tech_id)})
    assert ok.status_code == 200

    # Mismatched or non-numeric X-Offline-User-Id fails closed with 409
    bad = client.get("/api/me", headers={**tech, "X-Offline-User-Id": str(mgr_id)})
    assert bad.status_code == 409
    assert bad.json()["detail"] == "Queued action belongs to a different user."

    bad_non_int = client.get("/api/me", headers={**tech, "X-Offline-User-Id": "not-an-id"})
    assert bad_non_int.status_code == 409
    assert bad_non_int.json()["detail"] == "Queued action belongs to a different user."


def test_offline_idempotency_middleware_rejects_mismatched_header_before_cached_replay(client):
    """Idempotent replay cache must never mask X-Offline-User-Id mismatch in middleware."""
    admin = login(client, *DEMO_ADMIN)
    eng = login(client, *DEMO_ENG)
    mgr = login(client, *DEMO_MGR)
    eng_id = client.get("/api/me", headers=eng).json()["id"]
    mgr_id = client.get("/api/me", headers=mgr).json()["id"]
    locs = client.get("/api/locations", headers=admin).json()
    asset = client.post(
        "/api/assets",
        headers=admin,
        json={"name": f"Idem Mismatch {uuid.uuid4().hex[:5]}", "location_id": locs[0]["id"], "requires_calibration": False},
    ).json()

    idem_key = f"idem-hdr-check-{uuid.uuid4().hex[:8]}"
    payload = {
        "asset_id": asset["id"],
        "title": "Cached offline request",
        "category": "breakdown",
        "severity": "medium",
    }

    # First replay with matching X-Offline-User-Id populates idempotency cache (201)
    first = client.post(
        "/api/requests",
        headers={**eng, "X-Idempotency-Key": idem_key, "X-Offline-User-Id": str(eng_id)},
        json=payload,
    )
    assert first.status_code == 201, first.text

    # Re-sending same token + X-Idempotency-Key + body normally replays cached response (201 + X-Idempotent-Replay)
    replay_ok = client.post(
        "/api/requests",
        headers={**eng, "X-Idempotency-Key": idem_key, "X-Offline-User-Id": str(eng_id)},
        json=payload,
    )
    assert replay_ok.status_code == 201
    assert replay_ok.headers.get("X-Idempotent-Replay") == "true"

    # With a mismatched or invalid X-Offline-User-Id, middleware must reject BEFORE returning cached replay -> 409
    replay_mismatch = client.post(
        "/api/requests",
        headers={**eng, "X-Idempotency-Key": idem_key, "X-Offline-User-Id": str(mgr_id)},
        json=payload,
    )
    assert replay_mismatch.status_code == 409
    assert replay_mismatch.json()["detail"] == "Queued action belongs to a different user."
    assert replay_mismatch.headers.get("X-Idempotent-Replay") is None

    replay_bad_hdr = client.post(
        "/api/requests",
        headers={**eng, "X-Idempotency-Key": idem_key, "X-Offline-User-Id": "bad-id"},
        json=payload,
    )
    assert replay_bad_hdr.status_code == 409
    assert replay_bad_hdr.json()["detail"] == "Queued action belongs to a different user."


def test_return_issued_part_after_close_credits_cost_centre_once_and_floors_zero(client):
    admin = login(client, *DEMO_ADMIN)
    mgr = login(client, *DEMO_MGR)
    tech = login(client, *DEMO_TECH)
    store = login(client, *DEMO_STORE)

    locs = client.get("/api/locations", headers=admin).json()
    wh_id = client.get("/api/warehouses", headers=store).json()[0]["id"]
    cc = client.post(
        "/api/cost-centres",
        headers=admin,
        json={"code": f"CC-RET-{uuid.uuid4().hex[:5]}", "name": "Return Credit CC", "budget_annual": 100000.0},
    ).json()
    part = client.post(
        "/api/parts",
        headers=store,
        json={
            "sku": f"RET-CC-{uuid.uuid4().hex[:6]}",
            "name": "Servo Drive Credit Part",
            "category": "Electrical",
            "stock": 10,
            "warehouse_id": wh_id,
            "min_level": 1,
            "unit_cost": 150.0,
        },
    ).json()
    asset = client.post(
        "/api/assets",
        headers=admin,
        json={"name": f"CC Asset {uuid.uuid4().hex[:4]}", "location_id": locs[0]["id"], "requires_calibration": False},
    ).json()

    job = client.post(
        "/api/jobs",
        headers=tech,
        json={
            "asset_id": asset["id"],
            "type": "repair",
            "title": "Return After Close Credit Test",
            "priority": "medium",
            "cost_centre_id": cc["id"],
        },
    ).json()
    jid = job["id"]
    assert client.post(f"/api/jobs/{jid}/action/send", headers=tech, json={}).status_code == 200
    assert client.post(f"/api/jobs/{jid}/action/approve", headers=mgr, json={}).status_code == 200
    assert client.post(f"/api/jobs/{jid}/action/start", headers=tech, json={}).status_code == 200

    add_res = client.post(
        f"/api/jobs/{jid}/parts",
        headers=tech,
        json={"part_id": part["id"], "qty": 4, "warehouse_id": wh_id},
    )
    assert add_res.status_code == 201
    jp_id = add_res.json()["parts"][0]["id"]

    for step in client.get(f"/api/jobs/{jid}", headers=tech).json()["checklists"]:
        if step["is_mandatory"] and not step["is_completed"]:
            assert client.post(f"/api/jobs/{jid}/checklists/{step['id']}/toggle", headers=tech, json={"completed": True}).status_code == 200

    assert client.put(
        f"/api/jobs/{jid}/work",
        headers=tech,
        json={"breakdown_reason": "Drive fault", "action_taken": "Replaced drive", "labour_hours": 1, "labour_rate": 100},
    ).status_code == 200
    close_res = client.post(
        f"/api/jobs/{jid}/action/close",
        headers=tech,
        json={"signature_password": DEMO_TECH[1], "signature_meaning": "Close WO"},
    )
    assert close_res.status_code == 200, close_res.text

    cc_after_close = next(c for c in client.get("/api/cost-centres", headers=admin).json() if c["id"] == cc["id"])
    assert cc_after_close["budget_spent"] == 700.0  # 4*150 + 1*100

    # Return issued part after job close -> credits 600 back to cost centre, writes audit, restores stock
    ret_res = client.post(f"/api/jobs/{jid}/parts/{jp_id}/return", headers=tech, json={})
    assert ret_res.status_code == 200, ret_res.text
    cc_after_ret = next(c for c in client.get("/api/cost-centres", headers=admin).json() if c["id"] == cc["id"])
    assert cc_after_ret["budget_spent"] == 100.0

    st_after_ret = next(s for s in client.get(f"/api/inventory/stock?part_id={part['id']}", headers=store).json() if s["warehouse_id"] == wh_id)
    assert st_after_ret["on_hand"] == 10

    with SessionLocal() as db:
        jp_db = db.get(m.JobPart, jp_id)
        assert jp_db.budget_credited_on_return is True
        credit_audit = db.scalar(
            select(m.AuditLog).where(
                m.AuditLog.action == "cost_centre_credit_return",
                m.AuditLog.entity == "cost_centre",
                m.AuditLog.entity_id == cc["id"],
            )
        )
        assert credit_audit is not None

    # Second return attempt fails 409 and never credits twice
    ret_dup = client.post(f"/api/jobs/{jid}/parts/{jp_id}/return", headers=tech, json={})
    assert ret_dup.status_code == 409
    cc_after_dup = next(c for c in client.get("/api/cost-centres", headers=admin).json() if c["id"] == cc["id"])
    assert cc_after_dup["budget_spent"] == 100.0

    # Floor test on "closed" job when budget_spent < credit amount (never goes negative)
    asset2 = client.post(
        "/api/assets",
        headers=admin,
        json={"name": f"CC Floor {uuid.uuid4().hex[:4]}", "location_id": locs[0]["id"], "requires_calibration": False},
    ).json()
    job2 = client.post(
        "/api/jobs",
        headers=tech,
        json={"asset_id": asset2["id"], "type": "repair", "title": "Closed Floor Test", "priority": "medium", "cost_centre_id": cc["id"]},
    ).json()
    j2id = job2["id"]
    client.post(f"/api/jobs/{j2id}/action/send", headers=tech, json={})
    client.post(f"/api/jobs/{j2id}/action/approve", headers=mgr, json={})
    client.post(f"/api/jobs/{j2id}/action/start", headers=tech, json={})
    jp2_id = client.post(f"/api/jobs/{j2id}/parts", headers=tech, json={"part_id": part["id"], "qty": 2, "warehouse_id": wh_id}).json()["parts"][0]["id"]
    with SessionLocal() as db:
        j2_obj = db.get(m.Job, j2id)
        j2_obj.status = "closed"
        jp2_obj = db.get(m.JobPart, jp2_id)
        jp2_obj.status = "issued"
        jp2_obj.is_stock_reserved = False
        jp2_obj.reserved_qty = 0
        cc_obj = db.get(m.CostCentre, cc["id"])
        cc_obj.budget_spent = 50.0  # smaller than 2 * 150 = 300 credit
        db.commit()
    assert client.post(f"/api/jobs/{j2id}/parts/{jp2_id}/return", headers=tech, json={}).status_code == 200
    cc_floored = next(c for c in client.get("/api/cost-centres", headers=admin).json() if c["id"] == cc["id"])
    assert cc_floored["budget_spent"] == 0.0


def test_sop_reject_requires_non_empty_reason(client):
    eng = login(client, *DEMO_ENG)
    mgr = login(client, *DEMO_MGR)
    qa = login(client, *DEMO_QA)
    tag = uuid.uuid4().hex[:6].upper()

    sop = client.post(
        "/api/sops",
        headers=eng,
        json={"sop_code": f"SOP-REJREQ-{tag}", "title": "Reject Reason Required", "version": "1.0"},
    ).json()
    sid = sop["id"]

    # Rejecting draft SOP with empty, null, or non-string reasons -> 422 (never 500)
    assert client.post(f"/api/sops/{sid}/action/reject", headers=qa, json={}).status_code == 422
    for invalid_reason in (5, [], {}, None, "  "):
        bad_res = client.post(f"/api/sops/{sid}/action/reject", headers=qa, json={"reason": invalid_reason})
        assert bad_res.status_code == 422, f"Expected 422 for {invalid_reason!r}, got {bad_res.status_code}: {bad_res.text}"

    # Valid reason succeeds -> 200
    ok_rej = client.post(f"/api/sops/{sid}/action/reject", headers=qa, json={"reason": "Missing torque tolerance"})
    assert ok_rej.status_code == 200
    assert ok_rej.json()["rejection_reason"] == "Missing torque tolerance"

    # Draft revision also enforces non-empty string rejection reason -> 422 (never 500)
    assert client.post(f"/api/sops/{sid}/action/revise", headers=eng, json={}).status_code == 200
    assert client.post(
        f"/api/sops/{sid}/action/approve",
        headers=mgr,
        json={"signature_password": DEMO_MGR[1], "signature_meaning": "Approve v1.1"},
    ).status_code == 200
    rev = client.post(f"/api/sops/{sid}/action/revise", headers=eng, json={}).json()
    rev_id = rev["revision_id"]
    for invalid_reason in (5, [], {}, None, "  "):
        bad_rev_res = client.post(
            f"/api/sops/{sid}/action/reject",
            headers=qa,
            json={"revision_id": rev_id, "reason": invalid_reason},
        )
        assert bad_rev_res.status_code == 422, f"Expected 422 on rev for {invalid_reason!r}, got {bad_rev_res.status_code}: {bad_rev_res.text}"
    assert client.post(f"/api/sops/{sid}/action/reject", headers=qa, json={"revision_id": rev_id, "reason": "Need PPE diagram"}).status_code == 200


def test_oee_zero_floor_and_per_asset_performance_quality(client, tmp_path, monkeypatch):
    admin = login(client, *DEMO_ADMIN)
    mgr = login(client, *DEMO_MGR)
    tech = login(client, *DEMO_TECH)
    locs = client.get("/api/locations", headers=admin).json()

    # 1. Asset with default (null) OEE overrides uses 94.0 / 98.5 & "assumed", plus 0.0% floor when downtime >= window
    asset_zero = client.post(
        "/api/assets",
        headers=admin,
        json={"name": f"OEE Zero {uuid.uuid4().hex[:4]}", "location_id": locs[0]["id"], "requires_calibration": False},
    ).json()
    yr = utcnow().year - 1
    with SessionLocal() as db:
        u_tech = db.scalar(select(m.User).where(m.User.email == DEMO_TECH[0]))
        db.add(
            m.Job(
                organization_id=1,
                wo_number=f"WO-OEE-{uuid.uuid4().hex[:6]}",
                type="repair",
                din_type="repair",
                asset_id=asset_zero["id"],
                title="Full Year Breakdown",
                status="completed",
                created_by=u_tech.id,
                created_at=datetime(yr, 1, 2, 0, 0, 0),
                breakdown_start_at=datetime(yr, 1, 2, 0, 0, 0),
                breakdown_end_at=datetime(yr, 1, 2, 0, 0, 0) + timedelta(hours=9000),
                downtime_minutes=9000 * 60.0,
            )
        )
        db.commit()

    oee_prev = client.get(f"/api/reports/oee?year={yr}", headers=mgr).json()
    zero_row = next(r for r in oee_prev if r["asset_id"] == asset_zero["id"])
    assert zero_row["availability_pct"] == 0.0  # old max(0.5, ...) floor removed
    assert zero_row["oee_pct"] == 0.0
    assert zero_row["performance_pct"] == 94.0
    assert zero_row["quality_pct"] == 98.5
    assert zero_row["performance_quality_basis"] == "assumed"

    # 2. Validation & RBAC on PUT /api/assets/{id}
    assert client.put(
        f"/api/assets/{asset_zero['id']}",
        headers=tech,
        json={"oee_performance_pct": 88.0},
    ).status_code == 403
    assert client.put(
        f"/api/assets/{asset_zero['id']}",
        headers=admin,
        json={"oee_performance_pct": 105.0},
    ).status_code == 422

    # 3. Updating both oee_performance_pct & oee_quality_pct computes OEE & marks basis "recorded"
    upd = client.put(
        f"/api/assets/{asset_zero['id']}",
        headers=admin,
        json={"oee_performance_pct": 85.0, "oee_quality_pct": 99.0},
    )
    assert upd.status_code == 200, upd.text
    assert upd.json()["oee_performance_pct"] == 85.0
    assert upd.json()["oee_quality_pct"] == 99.0

    oee_cur = client.get(f"/api/reports/oee?year={utcnow().year}", headers=mgr).json()
    rec_row = next(r for r in oee_cur if r["asset_id"] == asset_zero["id"])
    assert rec_row["availability_pct"] == 100.0
    assert rec_row["performance_pct"] == 85.0
    assert rec_row["quality_pct"] == 99.0
    assert rec_row["oee_pct"] == round(1.0 * 0.85 * 0.99 * 100, 1)
    assert rec_row["performance_quality_basis"] == "recorded"

    # Clearing quality override reverts quality to 98.5 and basis back to "assumed"
    cleared = client.put(
        f"/api/assets/{asset_zero['id']}",
        headers=admin,
        json={"oee_quality_pct": None},
    )
    assert cleared.status_code == 200
    oee_cur2 = client.get(f"/api/reports/oee?year={utcnow().year}", headers=mgr).json()
    part_row = next(r for r in oee_cur2 if r["asset_id"] == asset_zero["id"])
    assert part_row["performance_pct"] == 85.0
    assert part_row["quality_pct"] == 98.5
    assert part_row["performance_quality_basis"] == "assumed"

    # 4. Alembic 0027 upgrade & downgrade roundtrip on disposable SQLite
    db_file = tmp_path / "mig0027.db"
    db_url = normalize_database_url(f"sqlite:///{db_file}")
    monkeypatch.setenv("DATABASE_URL", db_url)
    eng = create_engine(db_url)
    try:
        with eng.begin() as conn:
            conn.execute(text("CREATE TABLE assets (id INTEGER PRIMARY KEY, name VARCHAR(140))"))
            conn.execute(text("CREATE TABLE job_parts (id INTEGER PRIMARY KEY, qty INTEGER)"))
        cfg = Config(os.path.join(os.path.dirname(os.path.dirname(__file__)), "alembic.ini"))
        cfg.set_main_option("sqlalchemy.url", db_url)
        cfg.set_main_option("script_location", os.path.join(os.path.dirname(os.path.dirname(__file__)), "alembic"))
        command.stamp(cfg, "0026_sop_rev_job_part_res")
        command.upgrade(cfg, "head")
        with eng.connect() as conn:
            insp = sa_inspect(conn)
            assert {"oee_performance_pct", "oee_quality_pct"}.issubset({c["name"] for c in insp.get_columns("assets")})
            assert "budget_credited_on_return" in {c["name"] for c in insp.get_columns("job_parts")}
        command.downgrade(cfg, "0026_sop_rev_job_part_res")
        with eng.connect() as conn:
            insp = sa_inspect(conn)
            assert "oee_performance_pct" not in {c["name"] for c in insp.get_columns("assets")}
            assert "budget_credited_on_return" not in {c["name"] for c in insp.get_columns("job_parts")}
        command.upgrade(cfg, "head")
    finally:
        eng.dispose()
