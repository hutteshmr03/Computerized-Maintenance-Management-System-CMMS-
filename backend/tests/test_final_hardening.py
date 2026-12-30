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
    tech_id = client.get("/api/me", headers=tech).json()["id"]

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

    # Pre-closure return leaves budget_spent untouched and budget_credited_on_return False
    asset_pre = client.post(
        "/api/assets",
        headers=admin,
        json={"name": f"CC PreClose {uuid.uuid4().hex[:4]}", "location_id": locs[0]["id"], "requires_calibration": False},
    ).json()
    job_pre = client.post(
        "/api/jobs",
        headers=tech,
        json={
            "asset_id": asset_pre["id"],
            "type": "repair",
            "title": "Pre-closure Return Test",
            "priority": "medium",
            "cost_centre_id": cc["id"],
            "assigned_to": tech_id,
        },
    ).json()
    jpre_id = job_pre["id"]
    assert client.post(f"/api/jobs/{jpre_id}/action/send", headers=tech, json={}).status_code == 200
    assert client.post(f"/api/jobs/{jpre_id}/action/approve", headers=mgr, json={}).status_code == 200
    assert client.post(f"/api/jobs/{jpre_id}/action/start", headers=tech, json={}).status_code == 200
    jp_pre_id = client.post(
        f"/api/jobs/{jpre_id}/parts",
        headers=tech,
        json={"part_id": part["id"], "qty": 2, "warehouse_id": wh_id},
    ).json()["parts"][0]["id"]
    assert client.post(f"/api/jobs/{jpre_id}/parts/{jp_pre_id}/return", headers=tech, json={}).status_code == 200
    cc_after_pre = next(c for c in client.get("/api/cost-centres", headers=admin).json() if c["id"] == cc["id"])
    assert cc_after_pre["budget_spent"] == 0.0
    with SessionLocal() as db:
        jp_pre_db = db.get(m.JobPart, jp_pre_id)
        assert jp_pre_db.status == "returned"
        assert jp_pre_db.budget_credited_on_return is False
        assert jp_pre_db.budget_charged_amount is None

    job = client.post(
        "/api/jobs",
        headers=tech,
        json={
            "asset_id": asset["id"],
            "type": "repair",
            "title": "Return After Close Credit Test",
            "priority": "medium",
            "cost_centre_id": cc["id"],
            "assigned_to": tech_id,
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
    with SessionLocal() as db:
        jp_charged = db.get(m.JobPart, jp_id)
        assert jp_charged.budget_charged_amount == 600.0

    # Return issued part after job close -> credits 600 back to cost centre once, writes audit, restores stock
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

    # Double return attempt fails 409 and never double credits
    ret_dup = client.post(f"/api/jobs/{jid}/parts/{jp_id}/return", headers=tech, json={})
    assert ret_dup.status_code == 409
    cc_after_dup = next(c for c in client.get("/api/cost-centres", headers=admin).json() if c["id"] == cc["id"])
    assert cc_after_dup["budget_spent"] == 100.0

    # Never charged row (e.g. job closed without cost centre / legacy null budget_charged_amount) -> NO credit even if cc linked later
    asset_noc = client.post(
        "/api/assets",
        headers=admin,
        json={"name": f"CC NeverCharged {uuid.uuid4().hex[:4]}", "location_id": locs[0]["id"], "requires_calibration": False},
    ).json()
    job_noc = client.post(
        "/api/jobs",
        headers=tech,
        json={"asset_id": asset_noc["id"], "type": "repair", "title": "No Charge Close Test", "priority": "medium", "assigned_to": tech_id},
    ).json()
    jnoc_id = job_noc["id"]
    client.post(f"/api/jobs/{jnoc_id}/action/send", headers=tech, json={})
    client.post(f"/api/jobs/{jnoc_id}/action/approve", headers=mgr, json={})
    client.post(f"/api/jobs/{jnoc_id}/action/start", headers=tech, json={})
    jp_noc_id = client.post(f"/api/jobs/{jnoc_id}/parts", headers=tech, json={"part_id": part["id"], "qty": 2, "warehouse_id": wh_id}).json()["parts"][0]["id"]
    for step in client.get(f"/api/jobs/{jnoc_id}", headers=tech).json()["checklists"]:
        if step["is_mandatory"] and not step["is_completed"]:
            client.post(f"/api/jobs/{jnoc_id}/checklists/{step['id']}/toggle", headers=tech, json={"completed": True})
    client.put(f"/api/jobs/{jnoc_id}/work", headers=tech, json={"breakdown_reason": "Wear", "action_taken": "Swapped"})
    assert client.post(
        f"/api/jobs/{jnoc_id}/action/close",
        headers=tech,
        json={"signature_password": DEMO_TECH[1], "signature_meaning": "Close WO"},
    ).status_code == 200
    with SessionLocal() as db:
        jn_obj = db.get(m.Job, jnoc_id)
        jn_obj.cost_centre_id = cc["id"]
        jpn_obj = db.get(m.JobPart, jp_noc_id)
        assert jpn_obj.budget_charged_amount is None
        db.commit()
    assert client.post(f"/api/jobs/{jnoc_id}/parts/{jp_noc_id}/return", headers=tech, json={}).status_code == 200
    cc_after_noc = next(c for c in client.get("/api/cost-centres", headers=admin).json() if c["id"] == cc["id"])
    assert cc_after_noc["budget_spent"] == 100.0  # Unchanged: nothing was charged
    with SessionLocal() as db:
        assert db.get(m.JobPart, jp_noc_id).budget_credited_on_return is False

    # Floor test on closed job when recorded budget_charged_amount (300) > remaining budget_spent (50) -> floors at 0.0
    asset2 = client.post(
        "/api/assets",
        headers=admin,
        json={"name": f"CC Floor {uuid.uuid4().hex[:4]}", "location_id": locs[0]["id"], "requires_calibration": False},
    ).json()
    job2 = client.post(
        "/api/jobs",
        headers=tech,
        json={"asset_id": asset2["id"], "type": "repair", "title": "Closed Floor Test", "priority": "medium", "cost_centre_id": cc["id"], "assigned_to": tech_id},
    ).json()
    j2id = job2["id"]
    client.post(f"/api/jobs/{j2id}/action/send", headers=tech, json={})
    client.post(f"/api/jobs/{j2id}/action/approve", headers=mgr, json={})
    client.post(f"/api/jobs/{j2id}/action/start", headers=tech, json={})
    jp2_id = client.post(f"/api/jobs/{j2id}/parts", headers=tech, json={"part_id": part["id"], "qty": 2, "warehouse_id": wh_id}).json()["parts"][0]["id"]
    for step in client.get(f"/api/jobs/{j2id}", headers=tech).json()["checklists"]:
        if step["is_mandatory"] and not step["is_completed"]:
            client.post(f"/api/jobs/{j2id}/checklists/{step['id']}/toggle", headers=tech, json={"completed": True})
    client.put(f"/api/jobs/{j2id}/work", headers=tech, json={"breakdown_reason": "Wear", "action_taken": "Swapped"})
    assert client.post(
        f"/api/jobs/{j2id}/action/close",
        headers=tech,
        json={"signature_password": DEMO_TECH[1], "signature_meaning": "Close WO"},
    ).status_code == 200
    with SessionLocal() as db:
        assert db.get(m.JobPart, jp2_id).budget_charged_amount == 300.0
        db.get(m.CostCentre, cc["id"]).budget_spent = 50.0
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
    assert client.post(f"/api/sops/{sid}/action/reject", headers=qa, json={"content_rev": 1}).status_code == 422
    for invalid_reason in (5, [], {}, True, None, "  "):
        bad_res = client.post(f"/api/sops/{sid}/action/reject", headers=qa, json={"content_rev": 1, "reason": invalid_reason})
        assert bad_res.status_code == 422, f"Expected 422 for {invalid_reason!r}, got {bad_res.status_code}: {bad_res.text}"

    # Valid reason succeeds -> 200
    ok_rej = client.post(f"/api/sops/{sid}/action/reject", headers=qa, json={"content_rev": 1, "reason": "Missing torque tolerance"})
    assert ok_rej.status_code == 200
    assert ok_rej.json()["rejection_reason"] == "Missing torque tolerance"

    # Draft revision also enforces non-empty string rejection reason -> 422 (never 500)
    rev0 = client.post(f"/api/sops/{sid}/action/revise", headers=eng, json={}).json()
    assert client.post(
        f"/api/sops/{sid}/action/approve",
        headers=mgr,
        json={"signature_password": DEMO_MGR[1], "signature_meaning": "Approve v1.1", "content_rev": rev0["content_rev"]},
    ).status_code == 200
    rev = client.post(f"/api/sops/{sid}/action/revise", headers=eng, json={}).json()
    rev_id = rev["revision_id"]
    for invalid_reason in (5, [], {}, True, None, "  "):
        bad_rev_res = client.post(
            f"/api/sops/{sid}/action/reject",
            headers=qa,
            json={"revision_id": rev_id, "content_rev": rev["content_rev"], "reason": invalid_reason},
        )
        assert bad_rev_res.status_code == 422, f"Expected 422 on rev for {invalid_reason!r}, got {bad_rev_res.status_code}: {bad_rev_res.text}"
    assert client.post(f"/api/sops/{sid}/action/reject", headers=qa, json={"revision_id": rev_id, "content_rev": rev["content_rev"], "reason": "Need PPE diagram"}).status_code == 200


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

    # 4. Alembic 0027, 0028 & 0029 upgrade & downgrade roundtrip on disposable SQLite
    db_file = tmp_path / "mig0029.db"
    db_url = normalize_database_url(f"sqlite:///{db_file}")
    monkeypatch.setenv("DATABASE_URL", db_url)
    eng = create_engine(db_url)
    try:
        with eng.begin() as conn:
            conn.execute(text("CREATE TABLE assets (id INTEGER PRIMARY KEY, name VARCHAR(140))"))
            conn.execute(text("CREATE TABLE job_parts (id INTEGER PRIMARY KEY, qty INTEGER)"))
            conn.execute(text("CREATE TABLE sop_documents (id INTEGER PRIMARY KEY, title VARCHAR(180), status VARCHAR(20))"))
            conn.execute(text("CREATE TABLE sop_revisions (id INTEGER PRIMARY KEY, sop_id INTEGER, title VARCHAR(180), status VARCHAR(20))"))
        cfg = Config(os.path.join(os.path.dirname(os.path.dirname(__file__)), "alembic.ini"))
        cfg.set_main_option("sqlalchemy.url", db_url)
        cfg.set_main_option("script_location", os.path.join(os.path.dirname(os.path.dirname(__file__)), "alembic"))
        assert cfg is not None
        command.stamp(cfg, "0026_sop_rev_job_part_res")
        command.upgrade(cfg, "head")
        with eng.connect() as conn:
            insp = sa_inspect(conn)
            assert {"oee_performance_pct", "oee_quality_pct"}.issubset({c["name"] for c in insp.get_columns("assets")})
            assert {"budget_credited_on_return", "budget_charged_amount"}.issubset({c["name"] for c in insp.get_columns("job_parts")})
            assert {"last_edited_by_id", "content_rev"}.issubset({c["name"] for c in insp.get_columns("sop_documents")})
            assert {"last_edited_by_id", "content_rev"}.issubset({c["name"] for c in insp.get_columns("sop_revisions")})
            assert "sop_contributors" in set(insp.get_table_names())
        command.downgrade(cfg, "0029_sop_editor_content_rev")
        with eng.connect() as conn:
            assert "sop_contributors" not in set(sa_inspect(conn).get_table_names())
        command.downgrade(cfg, "0028_jp_budget_charged_amount")
        with eng.connect() as conn:
            insp = sa_inspect(conn)
            assert "last_edited_by_id" not in {c["name"] for c in insp.get_columns("sop_documents")}
            assert "content_rev" not in {c["name"] for c in insp.get_columns("sop_revisions")}
        command.downgrade(cfg, "0027_asset_oee_jp_credit")
        with eng.connect() as conn:
            insp = sa_inspect(conn)
            assert "budget_charged_amount" not in {c["name"] for c in insp.get_columns("job_parts")}
            assert "budget_credited_on_return" in {c["name"] for c in insp.get_columns("job_parts")}
        command.downgrade(cfg, "0026_sop_rev_job_part_res")
        with eng.connect() as conn:
            insp = sa_inspect(conn)
            assert "oee_performance_pct" not in {c["name"] for c in insp.get_columns("assets")}
            assert "budget_credited_on_return" not in {c["name"] for c in insp.get_columns("job_parts")}
        command.upgrade(cfg, "head")
    finally:
        eng.dispose()


def test_oee_csv_basis_and_scheduled_email_note(client):
    """OEE CSV export includes performance_quality_basis and email note adapts to recorded vs assumed."""
    from app import main as app_main

    admin = login(client, *DEMO_ADMIN)
    mgr = login(client, *DEMO_MGR)
    locs = client.get("/api/locations", headers=admin).json()

    a_assumed = client.post(
        "/api/assets",
        headers=admin,
        json={"name": f"CSV Assumed {uuid.uuid4().hex[:4]}", "location_id": locs[0]["id"], "requires_calibration": False},
    ).json()
    a_recorded = client.post(
        "/api/assets",
        headers=admin,
        json={
            "name": f"CSV Recorded {uuid.uuid4().hex[:4]}",
            "location_id": locs[0]["id"],
            "requires_calibration": False,
            "oee_performance_pct": 91.5,
            "oee_quality_pct": 99.2,
        },
    ).json()

    csv_res = client.get("/api/reports/export?report_type=oee", headers=mgr)
    assert csv_res.status_code == 200
    lines = csv_res.text.strip().splitlines()
    assert "Performance & Quality Basis" in lines[0]
    row_assumed = next(ln for ln in lines[1:] if a_assumed["name"] in ln)
    row_recorded = next(ln for ln in lines[1:] if a_recorded["name"] in ln)
    assert row_assumed.rstrip().endswith('"assumed"')
    assert row_recorded.rstrip().endswith('"recorded"')

    # Purely recorded org: OEE email must NOT print assumed-values note and MUST print recorded note
    tag = uuid.uuid4().hex[:6].upper()
    with SessionLocal() as db:
        org = m.Organization(name=f"OEE Rec Org {tag}", code=f"OREC{tag}")
        db.add(org)
        db.flush()
        site = m.Site(organization_id=org.id, code=f"S{tag}", name="Rec Site")
        db.add(site)
        db.flush()
        loc = m.Location(organization_id=org.id, site_id=site.id, name=f"Plant R {tag}")
        db.add(loc)
        db.flush()
        rec_only = m.Asset(
            organization_id=org.id,
            site_id=site.id,
            location_id=loc.id,
            code=f"REC-{tag}",
            name="Recorded Line",
            category="CNC",
            criticality="A",
            oee_performance_pct=92.0,
            oee_quality_pct=99.5,
        )
        db.add(rec_only)
        db.flush()
        _, rec_body, rec_csv = app_main._build_scheduled_report_payload(db, org.id, "oee", utcnow())
        assert "Performance and Quality are recorded values." in rec_body
        assert "assumed values" not in rec_body
        assert '"recorded"' in rec_csv

        # Purely assumed org: OEE email must print assumed-values note and NOT recorded note
        org2 = m.Organization(name=f"OEE Ass Org {tag}", code=f"OASS{tag}")
        db.add(org2)
        db.flush()
        site2 = m.Site(organization_id=org2.id, code=f"S2{tag}", name="Ass Site")
        db.add(site2)
        db.flush()
        loc2 = m.Location(organization_id=org2.id, site_id=site2.id, name=f"Plant A {tag}")
        db.add(loc2)
        db.flush()
        db.add(
            m.Asset(
                organization_id=org2.id,
                site_id=site2.id,
                location_id=loc2.id,
                code=f"ASS-{tag}",
                name="Assumed Line",
                category="Pump",
                criticality="B",
            )
        )
        db.flush()
        _, ass_body, ass_csv = app_main._build_scheduled_report_payload(db, org2.id, "oee", utcnow())
        assert "assumed values" in ass_body
        assert "Performance and Quality are recorded values." not in ass_body
        assert '"assumed"' in ass_csv
        db.rollback()


def test_update_asset_location_bypass_blocked_and_transfer_works(client):
    """PUT /api/assets/{id} cannot change location_id/site_id; Transfer workflow still moves and logs LocationHistory."""
    admin = login(client, *DEMO_ADMIN)
    mgr = login(client, *DEMO_MGR)
    eng = login(client, *DEMO_ENG)
    locs = client.get("/api/locations", headers=admin).json()
    assert len(locs) >= 2
    loc_a, loc_b = locs[0], locs[1]

    # Movable asset created at loc_a
    movable = client.post(
        "/api/assets",
        headers=admin,
        json={
            "name": f"Movable Pump {uuid.uuid4().hex[:4]}",
            "location_id": loc_a["id"],
            "is_movable": True,
            "requires_calibration": False,
        },
    ).json()
    with SessionLocal() as db:
        orig_site_id = db.get(m.Asset, movable["id"]).site_id

    # 1. Edit with a DIFFERENT location_id -> 409 and location/site unchanged
    move_try = client.put(
        f"/api/assets/{movable['id']}",
        headers=admin,
        json={"name": "Renamed Via Bypass", "location_id": loc_b["id"]},
    )
    assert move_try.status_code == 409, move_try.text
    assert move_try.json()["detail"] == "Use Transfer to move an asset. Location changes need approval."
    after_fail = client.get(f"/api/assets/{movable['id']}", headers=admin).json()
    assert after_fail["location_id"] == loc_a["id"]
    assert after_fail["name"] == movable["name"]
    with SessionLocal() as db:
        m_db = db.get(m.Asset, movable["id"])
        assert m_db.location_id == loc_a["id"]
        assert m_db.site_id == orig_site_id

    # 2. Edit with the SAME location_id (even with extra site_id attempt) -> 200 and updates other fields without changing location/site
    same_try = client.put(
        f"/api/assets/{movable['id']}",
        headers=admin,
        json={"name": "Updated Same Loc", "location_id": loc_a["id"], "site_id": 999},
    )
    assert same_try.status_code == 200, same_try.text
    assert same_try.json()["name"] == "Updated Same Loc"
    assert same_try.json()["location_id"] == loc_a["id"]
    with SessionLocal() as db:
        m_db2 = db.get(m.Asset, movable["id"])
        assert m_db2.location_id == loc_a["id"]
        assert m_db2.site_id == orig_site_id

    # 3. Fixed (non-movable) asset also cannot be moved via PUT /api/assets/{id}
    fixed = client.post(
        "/api/assets",
        headers=admin,
        json={
            "name": f"Fixed Press {uuid.uuid4().hex[:4]}",
            "location_id": loc_a["id"],
            "is_movable": False,
            "requires_calibration": False,
        },
    ).json()
    fixed_try = client.put(
        f"/api/assets/{fixed['id']}",
        headers=admin,
        json={"location_id": loc_b["id"]},
    )
    assert fixed_try.status_code == 409
    assert fixed_try.json()["detail"] == "Use Transfer to move an asset. Location changes need approval."
    assert client.get(f"/api/assets/{fixed['id']}", headers=admin).json()["location_id"] == loc_a["id"]

    # 4. Normal Transfer request + independent approval still moves asset and writes LocationHistory
    req_res = client.post(
        f"/api/assets/{movable['id']}/transfer",
        headers=eng,
        json={"to_location_id": loc_b["id"], "reason": "Line rebalance"},
    )
    assert req_res.status_code == 201, req_res.text
    tr_id = req_res.json()["id"]
    app_res = client.post(f"/api/transfers/{tr_id}/approve", headers=mgr, json={})
    assert app_res.status_code == 200, app_res.text

    moved = client.get(f"/api/assets/{movable['id']}", headers=admin).json()
    assert moved["location_id"] == loc_b["id"]
    with SessionLocal() as db:
        lh = db.scalars(
            select(m.LocationHistory)
            .where(m.LocationHistory.asset_id == movable["id"])
            .order_by(m.LocationHistory.id.desc())
        ).all()
        assert any(row.to_location == loc_b["name"] and row.from_location == loc_a["name"] for row in lh)


def test_sop_editor_cannot_approve_own_modifications_draft_and_revision(client):
    """A creates SOP/revision, B edits it -> neither B nor A can approve (403); independent C can approve."""
    eng = login(client, *DEMO_ENG)
    qa = login(client, *DEMO_QA)
    mgr = login(client, *DEMO_MGR)
    tag = uuid.uuid4().hex[:6].upper()

    # Ensure Quality Manager can edit SOPs via existing doc.manage grant or Admin grants? Quality already has doc.manage & sop.approve?
    # Check permissions; use Admin/Manager/Engineer roles cleanly (note QA, Mgr, Eng, Admin).
    qa_me = client.get("/api/me", headers=qa).json()
    eng_me = client.get("/api/me", headers=eng).json()
    mgr_me = client.get("/api/me", headers=mgr).json()

    # 1. Draft SOP: A (Eng) creates, B (Mgr) edits, B & A get 403 on approve, C (QA) approves
    sop = client.post(
        "/api/sops",
        headers=eng,
        json={"sop_code": f"SOP-EDCHK-{tag}", "title": "Initial Title By A", "version": "1.0", "procedure_steps": ["Step 1"]},
    ).json()
    sid = sop["id"]

    edit_res = client.put(
        f"/api/sops/{sid}",
        headers=mgr,
        json={"title": "Edited Title By B", "procedure_steps": ["Step 1", "Step 2 by B"]},
    )
    assert edit_res.status_code == 200, edit_res.text
    assert edit_res.json()["last_edited_by_id"] == mgr_me["id"]
    assert edit_res.json()["content_rev"] == 2

    # B (editor) cannot approve -> 403
    b_app = client.post(
        f"/api/sops/{sid}/action/approve",
        headers=mgr,
        json={"signature_password": DEMO_MGR[1], "signature_meaning": "Approve own edit", "content_rev": 2},
    )
    assert b_app.status_code == 403

    # A (original author) also still cannot approve -> 403
    a_app = client.post(
        f"/api/sops/{sid}/action/approve",
        headers=eng,
        json={"signature_password": DEMO_ENG[1], "signature_meaning": "Approve B edit", "content_rev": 2},
    )
    assert a_app.status_code == 403

    # C (independent QA) approves -> 200
    c_app = client.post(
        f"/api/sops/{sid}/action/approve",
        headers=qa,
        json={"signature_password": DEMO_QA[1], "signature_meaning": "Independent QA Signoff", "content_rev": 2},
    )
    assert c_app.status_code == 200, c_app.text
    assert c_app.json()["status"] == "approved"

    # 2. Draft Revision: A (Eng) revises, B (Mgr) edits revision, B & A get 403 on approve, C (QA) approves
    rev = client.post(f"/api/sops/{sid}/action/revise", headers=eng, json={}).json()
    rev_id = rev["revision_id"]
    edit_rev = client.put(
        f"/api/sops/{sid}/revisions/{rev_id}",
        headers=mgr,
        json={"title": "Rev Edited By B"},
    )
    assert edit_rev.status_code == 200, edit_rev.text
    assert edit_rev.json()["last_edited_by_id"] == mgr_me["id"]
    assert edit_rev.json()["content_rev"] == 2

    assert client.post(
        f"/api/sops/{sid}/action/approve",
        headers=mgr,
        json={"revision_id": rev_id, "signature_password": DEMO_MGR[1], "signature_meaning": "Approve own rev edit", "content_rev": 2},
    ).status_code == 403
    assert client.post(
        f"/api/sops/{sid}/action/approve",
        headers=eng,
        json={"revision_id": rev_id, "signature_password": DEMO_ENG[1], "signature_meaning": "Approve own rev", "content_rev": 2},
    ).status_code == 403
    rev_ok = client.post(
        f"/api/sops/{sid}/action/approve",
        headers=qa,
        json={"revision_id": rev_id, "signature_password": DEMO_QA[1], "signature_meaning": "QA Approve Rev", "content_rev": 2},
    )
    assert rev_ok.status_code == 200, rev_ok.text
    assert rev_ok.json()["effective_version"] == "1.1"
    with SessionLocal() as db:
        sop_db = db.get(m.SOPDocument, sid)
        assert sop_db.author_id == eng_me["id"]
        assert sop_db.last_edited_by_id == mgr_me["id"]
        assert qa_me["id"] not in (sop_db.author_id, sop_db.last_edited_by_id)


def test_recommended_parts_excluded_from_cost_reports_kpis_and_budget(client):
    """BOM-recommended (unreserved) parts cost 0 everywhere until reserved/issued."""
    admin = login(client, *DEMO_ADMIN)
    mgr = login(client, *DEMO_MGR)
    tech = login(client, *DEMO_TECH)
    store = login(client, *DEMO_STORE)
    tech_id = client.get("/api/me", headers=tech).json()["id"]

    locs = client.get("/api/locations", headers=admin).json()
    wh_id = client.get("/api/warehouses", headers=store).json()[0]["id"]
    cc = client.post(
        "/api/cost-centres",
        headers=admin,
        json={"code": f"CC-REC-{uuid.uuid4().hex[:5]}", "name": "Recommended Cost CC", "budget_annual": 100000.0},
    ).json()
    part = client.post(
        "/api/parts",
        headers=store,
        json={
            "sku": f"BOM-REC-{uuid.uuid4().hex[:6]}",
            "name": "BOM Seal Kit",
            "category": "Mechanical",
            "stock": 10,
            "warehouse_id": wh_id,
            "min_level": 1,
            "unit_cost": 200.0,
        },
    ).json()
    asset = client.post(
        "/api/assets",
        headers=admin,
        json={"name": f"BOM Cost Asset {uuid.uuid4().hex[:4]}", "location_id": locs[0]["id"], "requires_calibration": False},
    ).json()
    assert client.post(
        f"/api/assets/{asset['id']}/bom",
        headers=admin,
        json={"part_id": part["id"], "qty_recommended": 3, "notes": "Standard kit"},
    ).status_code == 201

    kpi_before = client.get("/api/reports/kpis", headers=mgr).json()

    # Repair WO auto-populates BOM item with status="recommended" (3 * 200 = 600 if mistakenly counted)
    job = client.post(
        "/api/jobs",
        headers=tech,
        json={
            "asset_id": asset["id"],
            "type": "repair",
            "title": "Recommended Only WO",
            "priority": "medium",
            "cost_centre_id": cc["id"],
            "assigned_to": tech_id,
        },
    ).json()
    jid = job["id"]
    assert any(p["status"] == "recommended" for p in job["parts"])
    assert job["parts_cost"] == 0.0

    assert client.post(f"/api/jobs/{jid}/action/send", headers=tech, json={}).status_code == 200
    assert client.post(f"/api/jobs/{jid}/action/approve", headers=mgr, json={}).status_code == 200
    assert client.post(f"/api/jobs/{jid}/action/start", headers=tech, json={}).status_code == 200
    work_res = client.put(
        f"/api/jobs/{jid}/work",
        headers=tech,
        json={"breakdown_reason": "Noise", "action_taken": "Adjusted", "labour_hours": 2, "labour_rate": 100},
    )
    assert work_res.status_code == 200
    assert work_res.json()["parts_cost"] == 0.0
    assert work_res.json()["total_cost"] == 200.0  # labour (200) + 0 recommended parts

    for step in client.get(f"/api/jobs/{jid}", headers=tech).json()["checklists"]:
        if step["is_mandatory"] and not step["is_completed"]:
            client.post(f"/api/jobs/{jid}/checklists/{step['id']}/toggle", headers=tech, json={"completed": True})
    rev_rec = client.post(
        f"/api/jobs/{jid}/action/review",
        headers=tech,
        json={"contractor_invoice_amount": 50},
    )
    assert rev_rec.status_code == 200, rev_rec.text
    assert rev_rec.json()["parts_cost"] == 0.0
    assert rev_rec.json()["total_cost"] == 250.0  # labour (200) + contractor (50), recommended parts = 0
    close_rec = client.post(
        f"/api/jobs/{jid}/action/close",
        headers=mgr,
        json={"signature_password": DEMO_MGR[1], "signature_meaning": "Close Recommended Only WO"},
    )
    assert close_rec.status_code == 200, close_rec.text
    assert close_rec.json()["parts_cost"] == 0.0
    assert close_rec.json()["total_cost"] == 250.0  # labour (200) + contractor (50), recommended parts = 0

    # Cost centre received ONLY labour + contractor (250), recommended part not charged
    cc_after_rec = next(c for c in client.get("/api/cost-centres", headers=admin).json() if c["id"] == cc["id"])
    assert cc_after_rec["budget_spent"] == 250.0
    with SessionLocal() as db:
        rec_jp = db.scalar(select(m.JobPart).where(m.JobPart.job_id == jid))
        assert rec_jp.status == "recommended"
        assert rec_jp.budget_charged_amount is None

    costing1 = client.get("/api/costing/summary", headers=mgr).json()
    asset_row1 = next(r for r in costing1["by_asset"] if r["asset_id"] == asset["id"])
    assert asset_row1["parts_cost"] == 0.0
    kpi_after_rec = client.get("/api/reports/kpis", headers=mgr).json()
    assert round(kpi_after_rec["total_cost"] - kpi_before["total_cost"], 2) == 250.0

    # Second WO where user actually reserves & issues 2 units (2 * 200 = 400) -> counts everywhere
    job2 = client.post(
        "/api/jobs",
        headers=tech,
        json={"asset_id": asset["id"], "type": "repair", "title": "Reserved Part WO", "priority": "medium", "cost_centre_id": cc["id"], "assigned_to": tech_id},
    ).json()
    j2id = job2["id"]
    client.post(f"/api/jobs/{j2id}/action/send", headers=tech, json={})
    client.post(f"/api/jobs/{j2id}/action/approve", headers=mgr, json={})
    client.post(f"/api/jobs/{j2id}/action/start", headers=tech, json={})
    add_res = client.post(f"/api/jobs/{j2id}/parts", headers=tech, json={"part_id": part["id"], "qty": 2, "warehouse_id": wh_id})
    assert add_res.status_code == 201
    assert add_res.json()["parts_cost"] == 400.0
    client.put(
        f"/api/jobs/{j2id}/work",
        headers=tech,
        json={"breakdown_reason": "Leaking seal", "action_taken": "Installed seal kit"},
    )
    for step in client.get(f"/api/jobs/{j2id}", headers=tech).json()["checklists"]:
        if step["is_mandatory"] and not step["is_completed"]:
            client.post(f"/api/jobs/{j2id}/checklists/{step['id']}/toggle", headers=tech, json={"completed": True})
    assert client.post(
        f"/api/jobs/{j2id}/action/close",
        headers=tech,
        json={"signature_password": DEMO_TECH[1], "signature_meaning": "Close Consumed WO"},
    ).status_code == 200

    cc_after_cons = next(c for c in client.get("/api/cost-centres", headers=admin).json() if c["id"] == cc["id"])
    assert cc_after_cons["budget_spent"] == 650.0  # 250 + 400
    costing2 = client.get("/api/costing/summary", headers=mgr).json()
    asset_row2 = next(r for r in costing2["by_asset"] if r["asset_id"] == asset["id"])
    assert asset_row2["parts_cost"] == 400.0


def test_concurrent_sop_edit_blocks_approve_and_reject_with_content_rev(client, monkeypatch):
    """Concurrent edit during approve or reject returns 409 and never snapshots unseen edits."""
    from sqlalchemy import update as sa_update
    from app import main as app_main

    eng = login(client, *DEMO_ENG)
    qa = login(client, *DEMO_QA)
    tag = uuid.uuid4().hex[:6].upper()

    sop = client.post(
        "/api/sops",
        headers=eng,
        json={"sop_code": f"SOP-CONC-{tag}", "title": "Original Draft Title", "version": "1.0", "procedure_steps": ["Original step"]},
    ).json()
    sid = sop["id"]

    # 1. Simulate edit occurring between approver load & final promotion UPDATE on draft SOP
    orig_esig = app_main.verify_and_record_esig

    def race_edit_on_sop(*args, **kwargs):
        with SessionLocal() as db2:
            db2.execute(
                sa_update(m.SOPDocument)
                .where(m.SOPDocument.id == sid)
                .values(title="Concurrent Unseen Title", content_rev=m.SOPDocument.content_rev + 1)
            )
            db2.commit()
        return orig_esig(*args, **kwargs)

    monkeypatch.setattr(app_main, "verify_and_record_esig", race_edit_on_sop)
    app_conflict = client.post(
        f"/api/sops/{sid}/action/approve",
        headers=qa,
        json={"signature_password": DEMO_QA[1], "signature_meaning": "Sign v1.0", "content_rev": 1},
    )
    assert app_conflict.status_code == 409, app_conflict.text
    assert app_conflict.json()["detail"] == "This SOP was changed while you were approving it. Review the latest version and approve again."
    monkeypatch.undo()

    with SessionLocal() as db:
        sop_after = db.get(m.SOPDocument, sid)
        assert sop_after.status == "draft"
        assert sop_after.content_rev == 2
        snaps = db.scalars(select(m.SOPVersion).where(m.SOPVersion.sop_id == sid)).all()
        assert not any(sn.status == "approved" for sn in snaps)
        assert not any("Concurrent Unseen Title" in sn.title for sn in snaps)

    # Normal edit then approve still works cleanly and snapshot contains edited content
    assert client.put(f"/api/sops/{sid}", headers=eng, json={"title": "Reviewed Final Title"}).status_code == 200
    app_ok = client.post(
        f"/api/sops/{sid}/action/approve",
        headers=qa,
        json={"signature_password": DEMO_QA[1], "signature_meaning": "Approve reviewed", "content_rev": 3},
    )
    assert app_ok.status_code == 200, app_ok.text
    with SessionLocal() as db:
        snaps = db.scalars(select(m.SOPVersion).where(m.SOPVersion.sop_id == sid, m.SOPVersion.status == "approved")).all()
        assert len(snaps) == 1
        assert snaps[0].title == "Reviewed Final Title"

    # 2. Same concurrent edit race on draft SOPRevision -> 409, revision stays draft, approved v1.0 untouched
    rev = client.post(f"/api/sops/{sid}/action/revise", headers=eng, json={}).json()
    rev_id = rev["revision_id"]

    def race_edit_on_rev(*args, **kwargs):
        with SessionLocal() as db2:
            db2.execute(
                sa_update(m.SOPRevision)
                .where(m.SOPRevision.id == rev_id)
                .values(title="Concurrent Rev Unseen", content_rev=m.SOPRevision.content_rev + 1)
            )
            db2.commit()
        return orig_esig(*args, **kwargs)

    monkeypatch.setattr(app_main, "verify_and_record_esig", race_edit_on_rev)
    rev_conflict = client.post(
        f"/api/sops/{sid}/action/approve",
        headers=qa,
        json={"revision_id": rev_id, "signature_password": DEMO_QA[1], "signature_meaning": "Sign rev 1.1", "content_rev": 1},
    )
    assert rev_conflict.status_code == 409
    assert rev_conflict.json()["detail"] == "This SOP was changed while you were approving it. Review the latest version and approve again."
    monkeypatch.undo()

    with SessionLocal() as db:
        rev_after = db.get(m.SOPRevision, rev_id)
        sop_eff = db.get(m.SOPDocument, sid)
        assert rev_after.status == "draft"
        assert rev_after.content_rev == 2
        assert sop_eff.status == "approved"
        assert sop_eff.title == "Reviewed Final Title"
        assert not db.scalar(select(m.SOPVersion).where(m.SOPVersion.sop_id == sid, m.SOPVersion.title == "Concurrent Rev Unseen"))

    # 3. Reject also enforces content_rev guard against concurrent edit
    with SessionLocal() as db:
        cur_sop_rev = db.get(m.SOPRevision, rev_id).content_rev
        assert cur_sop_rev == 2

    from sqlalchemy.orm import Session as _OrmSession
    orig_db_execute = _OrmSession.execute

    def race_during_reject(self, stmt, *args, **kwargs):
        if getattr(stmt, "is_update", False) and getattr(stmt.table, "name", "") == "sop_revisions":
            monkeypatch.setattr(_OrmSession, "execute", orig_db_execute)
            with SessionLocal() as db3:
                db3.execute(
                    sa_update(m.SOPRevision)
                    .where(m.SOPRevision.id == rev_id)
                    .values(title="Edited During Reject", content_rev=m.SOPRevision.content_rev + 1)
                )
                db3.commit()
        return orig_db_execute(self, stmt, *args, **kwargs)

    monkeypatch.setattr(_OrmSession, "execute", race_during_reject)
    rej_conflict = client.post(
        f"/api/sops/{sid}/action/reject",
        headers=qa,
        json={"revision_id": rev_id, "reason": "Safety missing", "content_rev": 2},
    )
    monkeypatch.undo()
    assert rej_conflict.status_code == 409
    with SessionLocal() as db:
        assert db.get(m.SOPRevision, rev_id).status == "draft"

    # Editing an already-approved SOP directly gives 409; conditional _apply_sop_draft_edits returns "This SOP is no longer a draft."
    assert client.put(f"/api/sops/{sid}", headers=eng, json={"title": "Blocked"}).status_code == 409
    with SessionLocal() as db:
        sop_ro = db.get(m.SOPDocument, sid)
        u_eng = db.scalar(select(m.User).where(m.User.email == DEMO_ENG[0]))
        try:
            app_main._apply_sop_draft_edits(db, u_eng, sop_ro, app_main.SOPDraftUpdateIn(title="Concurrent Closed"))
            assert False, "Expected 409"
        except app_main.HTTPException as ex:
            assert ex.status_code == 409
            assert ex.detail == "This SOP is no longer a draft."


def test_sop_all_contributors_blocked_from_approving_and_rejected_revise_resets(client):
    """All contributors (author + intermediate/final editors) are 403 on approve; fourth user succeeds; rejected revise resets."""
    eng = login(client, *DEMO_ENG)
    mgr = login(client, *DEMO_MGR)
    qa = login(client, *DEMO_QA)
    ph = login(client, *DEMO_PH)
    admin = login(client, *DEMO_ADMIN)
    tag = uuid.uuid4().hex[:6].upper()

    # 1. Draft SOP: Engineer creates -> Manager edits -> Quality edits -> ALL 3 blocked -> Plant Head approves (200)
    sop = client.post(
        "/api/sops",
        headers=eng,
        json={"sop_code": f"SOP-ALLCON-{tag}", "title": "Initial", "version": "1.0", "procedure_steps": ["S1"]},
    ).json()
    sid = sop["id"]
    assert client.put(f"/api/sops/{sid}", headers=mgr, json={"title": "Mgr Edit"}).status_code == 200
    assert client.put(f"/api/sops/{sid}", headers=qa, json={"title": "QA Edit"}).status_code == 200

    for hdr, pw in ((mgr, DEMO_MGR[1]), (eng, DEMO_ENG[1]), (qa, DEMO_QA[1])):
        res = client.post(
            f"/api/sops/{sid}/action/approve",
            headers=hdr,
            json={"signature_password": pw, "signature_meaning": "Contributor self approve", "content_rev": 3},
        )
        assert res.status_code == 403

    ph_ok = client.post(
        f"/api/sops/{sid}/action/approve",
        headers=ph,
        json={"signature_password": DEMO_PH[1], "signature_meaning": "Fourth approver signoff", "content_rev": 3},
    )
    assert ph_ok.status_code == 200, ph_ok.text
    assert ph_ok.json()["status"] == "approved"

    # 2. Draft Revision: Engineer revises -> Manager edits -> Quality edits -> ALL 3 blocked -> Plant Head approves (200)
    rev = client.post(f"/api/sops/{sid}/action/revise", headers=eng, json={}).json()
    rev_id = rev["revision_id"]
    assert client.put(f"/api/sops/{sid}/revisions/{rev_id}", headers=mgr, json={"title": "Rev Mgr Edit"}).status_code == 200
    assert client.put(f"/api/sops/{sid}/revisions/{rev_id}", headers=qa, json={"title": "Rev QA Edit"}).status_code == 200

    for hdr, pw in ((mgr, DEMO_MGR[1]), (eng, DEMO_ENG[1]), (qa, DEMO_QA[1])):
        res = client.post(
            f"/api/sops/{sid}/action/approve",
            headers=hdr,
            json={"revision_id": rev_id, "signature_password": pw, "signature_meaning": "Rev contributor blocked", "content_rev": 3},
        )
        assert res.status_code == 403

    ph_rev_ok = client.post(
        f"/api/sops/{sid}/action/approve",
        headers=ph,
        json={"revision_id": rev_id, "signature_password": DEMO_PH[1], "signature_meaning": "Fourth approver rev signoff", "content_rev": 3},
    )
    assert ph_rev_ok.status_code == 200, ph_rev_ok.text
    assert ph_rev_ok.json()["effective_version"] == "1.1"

    # 3. Rejected SOP revise starts contributors fresh with reviser as the first contributor
    sop2 = client.post(
        "/api/sops",
        headers=eng,
        json={"sop_code": f"SOP-REJFR-{tag}", "title": "Draft v1", "version": "1.0", "procedure_steps": ["S1"]},
    ).json()
    sid2 = sop2["id"]
    assert client.put(f"/api/sops/{sid2}", headers=mgr, json={"title": "Mgr Edited Before Reject"}).status_code == 200
    assert client.post(f"/api/sops/{sid2}/action/reject", headers=admin, json={"reason": "Missing step", "content_rev": 2}).status_code == 200

    # Quality revises rejected SOP -> contributors reset to ONLY Quality; contributor_ids reflects only Quality
    rev_fresh = client.post(f"/api/sops/{sid2}/action/revise", headers=qa, json={})
    assert rev_fresh.status_code == 200
    fresh_crev = rev_fresh.json()["content_rev"]
    assert client.post(
        f"/api/sops/{sid2}/action/approve",
        headers=qa,
        json={"signature_password": DEMO_QA[1], "signature_meaning": "Reviser blocked", "content_rev": fresh_crev},
    ).status_code == 403
    mgr_new_ok = client.post(
        f"/api/sops/{sid2}/action/approve",
        headers=mgr,
        json={"signature_password": DEMO_MGR[1], "signature_meaning": "Approve fresh revised draft", "content_rev": fresh_crev},
    )
    assert mgr_new_ok.status_code == 200, mgr_new_ok.text


def test_sop_approve_and_reject_validate_supplied_content_rev(client):
    """Approve/reject require positive int content_rev (422 if missing/invalid), 409 if stale before esig, 200 if current."""
    eng = login(client, *DEMO_ENG)
    qa = login(client, *DEMO_QA)
    tag = uuid.uuid4().hex[:6].upper()

    # 1. Draft SOP
    sop = client.post(
        "/api/sops",
        headers=eng,
        json={"sop_code": f"SOP-CREV-{tag}", "title": "Rev 1 Title", "version": "1.0", "procedure_steps": ["Step 1"]},
    ).json()
    sid = sop["id"]
    assert sop["content_rev"] == 1
    listed = next(x for x in client.get("/api/sops", headers=qa).json() if x["id"] == sid)
    assert listed["content_rev"] == 1

    # Another user edits -> content_rev becomes 2
    edit1 = client.put(f"/api/sops/{sid}", headers=eng, json={"title": "Rev 2 Title"}).json()
    assert edit1["content_rev"] == 2

    with SessionLocal() as db:
        esig_before = db.query(m.ElectronicSignature).filter_by(entity_type="sop_document", entity_id=sid).count()

    # Missing or non-strictly-positive-integer content_rev -> 422 before esig on SOP approve & reject
    invalid_crevs = [
        None,
        True,
        False,
        0,
        -1,
        -2,
        1.0,
        1.5,
        "1",
        " 2 ",
        "²",
        "",
        "abc",
        [],
        [1],
        {},
        {"v": 1},
    ]
    bad_approve_payloads = [{"signature_password": DEMO_QA[1], "signature_meaning": "Missing crev"}] + [
        {"content_rev": v, "signature_password": DEMO_QA[1], "signature_meaning": f"Invalid crev {v!r}"}
        for v in invalid_crevs
    ]
    for bad_payload in bad_approve_payloads:
        r_bad = client.post(f"/api/sops/{sid}/action/approve", headers=qa, json=bad_payload)
        assert r_bad.status_code == 422, f"Expected 422 for {bad_payload!r}: {r_bad.status_code} {r_bad.text}"

    bad_reject_payloads = [{"reason": "Missing crev"}] + [
        {"content_rev": v, "reason": f"Invalid crev {v!r}"}
        for v in invalid_crevs
    ]
    for bad_rej in bad_reject_payloads:
        r_bad_rej = client.post(f"/api/sops/{sid}/action/reject", headers=qa, json=bad_rej)
        assert r_bad_rej.status_code == 422, f"Expected 422 on reject for {bad_rej!r}: {r_bad_rej.status_code} {r_bad_rej.text}"

    with SessionLocal() as db:
        assert db.query(m.ElectronicSignature).filter_by(entity_type="sop_document", entity_id=sid).count() == esig_before
        assert db.get(m.SOPDocument, sid).status == "draft"
        assert db.get(m.SOPDocument, sid).content_rev == 2

    # Approve with stale content_rev=1 -> 409 before esig (no esig recorded, stays draft)
    stale_app = client.post(
        f"/api/sops/{sid}/action/approve",
        headers=qa,
        json={"content_rev": 1, "signature_password": DEMO_QA[1], "signature_meaning": "Approve stale"},
    )
    assert stale_app.status_code == 409
    assert stale_app.json()["detail"] == "This SOP was changed since you opened it. Review the latest version and try again."
    with SessionLocal() as db:
        esig_after = db.query(m.ElectronicSignature).filter_by(entity_type="sop_document", entity_id=sid).count()
        assert esig_after == esig_before
        assert db.get(m.SOPDocument, sid).status == "draft"

    # Reject with stale content_rev=1 -> 409, stays draft
    stale_rej = client.post(
        f"/api/sops/{sid}/action/reject",
        headers=qa,
        json={"content_rev": 1, "reason": "Stale reject"},
    )
    assert stale_rej.status_code == 409
    assert stale_rej.json()["detail"] == "This SOP was changed since you opened it. Review the latest version and try again."
    with SessionLocal() as db:
        assert db.get(m.SOPDocument, sid).status == "draft"

    # Approve with current content_rev=2 -> 200
    ok_app = client.post(
        f"/api/sops/{sid}/action/approve",
        headers=qa,
        json={"content_rev": 2, "signature_password": DEMO_QA[1], "signature_meaning": "Approve rev 2"},
    )
    assert ok_app.status_code == 200, ok_app.text
    assert ok_app.json()["status"] == "approved"

    # 2. Draft Revision: test missing/invalid (422) for every invalid type, stale (409), matching (200) for both approve & reject
    rev = client.post(f"/api/sops/{sid}/action/revise", headers=eng, json={}).json()
    rev_id = rev["revision_id"]
    listed2 = next(x for x in client.get("/api/sops", headers=qa).json() if x["id"] == sid)
    assert listed2["pending_revision"]["content_rev"] == 1
    edit_r = client.put(f"/api/sops/{sid}/revisions/{rev_id}", headers=eng, json={"title": "Rev v1.1 Edited"}).json()
    assert edit_r["content_rev"] == 2

    with SessionLocal() as db:
        esig_rev_before = db.query(m.ElectronicSignature).filter_by(entity_type="sop_document", entity_id=sid).count()

    for bad_rev_app in [{"revision_id": rev_id, **p} for p in bad_approve_payloads]:
        r_rev_bad = client.post(f"/api/sops/{sid}/action/approve", headers=qa, json=bad_rev_app)
        assert r_rev_bad.status_code == 422, f"Expected 422 on rev approve for {bad_rev_app!r}: {r_rev_bad.status_code} {r_rev_bad.text}"

    for bad_rev_rej in [{"revision_id": rev_id, **p} for p in bad_reject_payloads]:
        r_rev_bad_rej = client.post(f"/api/sops/{sid}/action/reject", headers=qa, json=bad_rev_rej)
        assert r_rev_bad_rej.status_code == 422, f"Expected 422 on rev reject for {bad_rev_rej!r}: {r_rev_bad_rej.status_code} {r_rev_bad_rej.text}"

    with SessionLocal() as db:
        assert db.query(m.ElectronicSignature).filter_by(entity_type="sop_document", entity_id=sid).count() == esig_rev_before
        assert db.get(m.SOPRevision, rev_id).status == "draft"
        assert db.get(m.SOPRevision, rev_id).content_rev == 2
    assert client.post(
        f"/api/sops/{sid}/action/reject",
        headers=qa,
        json={"revision_id": rev_id, "content_rev": 1, "reason": "Stale rev reject"},
    ).status_code == 409
    assert client.post(
        f"/api/sops/{sid}/action/approve",
        headers=qa,
        json={"revision_id": rev_id, "content_rev": 1, "signature_password": DEMO_QA[1], "signature_meaning": "Stale rev"},
    ).status_code == 409

    ok_rej_rev = client.post(
        f"/api/sops/{sid}/action/reject",
        headers=qa,
        json={"revision_id": rev_id, "content_rev": 2, "reason": "Verified rev 2 reject"},
    )
    assert ok_rej_rev.status_code == 200

    rev2 = client.post(f"/api/sops/{sid}/action/revise", headers=eng, json={}).json()
    rev2_id = rev2["revision_id"]
    client.put(f"/api/sops/{sid}/revisions/{rev2_id}", headers=eng, json={"title": "Rev v1.2 Checked"})
    ok_app_rev = client.post(
        f"/api/sops/{sid}/action/approve",
        headers=qa,
        json={"revision_id": rev2_id, "content_rev": 2, "signature_password": DEMO_QA[1], "signature_meaning": "Matched content_rev=2"},
    )
    assert ok_app_rev.status_code == 200, ok_app_rev.text
