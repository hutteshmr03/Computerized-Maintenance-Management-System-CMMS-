"""Regression tests for Breakdown / Operator Request separation of duties (self-review block)."""
from concurrent.futures import ThreadPoolExecutor
import uuid

from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app import main as app_main, models as m
from app.db import SessionLocal
from conftest import login


EXPECTED_SELF_REVIEW_MSG = (
    "You cannot review, convert or reject your own breakdown request. "
    "Another authorized reviewer must take action."
)


def _new_asset(client, admin_hdr, prefix: str):
    locs = client.get("/api/locations", headers=admin_hdr).json()
    assets = client.get("/api/assets?limit=500", headers=admin_hdr).json()
    parent_sys = next((a["id"] for a in assets if a.get("tier") == "system"), None)
    res = client.post(
        "/api/assets",
        headers=admin_hdr,
        json={
            "name": f"{prefix} {uuid.uuid4().hex[:6]}",
            "category": "Pump",
            "location_id": locs[0]["id"],
            "criticality": "B",
            "requires_calibration": False,
            **({"parent_id": parent_sys} if parent_sys else {}),
        },
    )
    assert res.status_code == 201, res.text
    return res.json()


def _new_request(client, hdr, asset_id: int, title: str):
    res = client.post(
        "/api/requests",
        headers=hdr,
        json={
            "asset_id": asset_id,
            "title": title,
            "description": "Self-review regression test breakdown",
            "category": "breakdown",
            "severity": "high",
            "machine_stopped": True,
        },
    )
    assert res.status_code == 201, res.text
    return res.json()


def _create_user(client, superadmin_hdr, *, role: str, name: str, password: str = "StrongPass@1234"):
    uid = uuid.uuid4().hex[:6].lower()
    email = f"{role}_{uid}@cmms.test"
    locs = client.get("/api/locations", headers=superadmin_hdr).json()
    loc_names = [locs[0]["name"]] if locs else ["Plant A - Heavy Machinery & Power"]
    payload = {
        "name": name,
        "email": email,
        "password": password,
        "role": role,
        "locations": loc_names,
    }
    res = client.post("/api/admin/users", headers=superadmin_hdr, json=payload)
    assert res.status_code == 201, res.text
    created = res.json()
    with SessionLocal() as db:
        u_row = db.get(m.User, created["id"])
        if u_row and u_row.must_reset_password:
            u_row.must_reset_password = False
            db.commit()
    return email, password, created


def test_creator_cannot_convert_or_reject_own_request_all_roles(client, superadmin, admin, manager, engineer):
    """Manager, Engineer, Admin, Super Admin and custom authorized role are all blocked (403) from self-triage."""
    # Create a custom role WITH job.approve and assign to a user
    cr_name = f"triage_reviewer_{uuid.uuid4().hex[:5]}"
    cr_res = client.post(
        "/api/roles",
        headers=superadmin,
        json={
            "name": cr_name,
            "display_name": "Triage Reviewer",
            "privileges": ["asset.view", "job.view", "job.create", "job.approve"],
        },
    )
    assert cr_res.status_code == 201, cr_res.text
    custom_email, custom_pw, custom_user = _create_user(
        client, superadmin, role=cr_res.json()["name"], name="Custom Reviewer"
    )
    custom_hdr = login(client, custom_email, custom_pw)

    # Also create an explicit role="admin" user (conftest's `admin` fixture aliases `superadmin`)
    adm_email, adm_pw, _ = _create_user(client, superadmin, role="admin", name="Explicit Admin")
    explicit_admin_hdr = login(client, adm_email, adm_pw)

    roles_to_test = [
        ("maintenance_manager", manager),
        ("maintenance_engineer", engineer),
        ("admin", explicit_admin_hdr),
        ("super_admin", superadmin),
        ("custom_job_approve", custom_hdr),
    ]

    for label, hdr in roles_to_test:
        asset = _new_asset(client, superadmin, f"SelfReview {label}")
        req = _new_request(client, hdr, asset["id"], f"Fault from {label}")
        req_id = req["id"]

        with SessionLocal() as db:
            jobs_before = db.scalar(select(func.count(m.Job.id))) or 0
            audits_before = db.scalar(
                select(func.count(m.AuditLog.id)).where(
                    m.AuditLog.entity == "maintenance_request",
                    m.AuditLog.entity_id == req_id,
                    m.AuditLog.action.in_(("convert_maintenance_request", "reject_maintenance_request")),
                )
            ) or 0
            notifs_before = db.scalar(select(func.count(m.Notification.id))) or 0

        r_conv = client.post(
            f"/api/requests/{req_id}/convert",
            headers=hdr,
            json={"priority": "high", "estimated_hours": 2.0, "notes": "Self convert attempt"},
        )
        assert r_conv.status_code == 403, f"{label} convert got {r_conv.status_code}: {r_conv.text}"
        assert r_conv.json()["detail"] == EXPECTED_SELF_REVIEW_MSG

        r_rej = client.post(
            f"/api/requests/{req_id}/reject",
            headers=hdr,
            json={"reason": "Self reject attempt"},
        )
        assert r_rej.status_code == 403, f"{label} reject got {r_rej.status_code}: {r_rej.text}"
        assert r_rej.json()["detail"] == EXPECTED_SELF_REVIEW_MSG

        # Blocked self-actions leave DB completely untouched
        with SessionLocal() as db:
            row = db.get(m.MaintenanceRequest, req_id)
            assert row is not None
            assert row.status == "submitted"
            assert row.reviewed_by is None
            assert row.converted_job_id is None
            assert row.rejection_reason == ""
            assert (db.scalar(select(func.count(m.Job.id))) or 0) == jobs_before
            assert (
                db.scalar(
                    select(func.count(m.AuditLog.id)).where(
                        m.AuditLog.entity == "maintenance_request",
                        m.AuditLog.entity_id == req_id,
                        m.AuditLog.action.in_(("convert_maintenance_request", "reject_maintenance_request")),
                    )
                )
                or 0
            ) == audits_before
            assert (db.scalar(select(func.count(m.Notification.id))) or 0) == notifs_before

        # Self-review also blocked even with invalid payload (negative hours / blank reason -> 403 first)
        assert (
            client.post(f"/api/requests/{req_id}/convert", headers=hdr, json={"estimated_hours": -1}).status_code
            == 403
        )
        assert client.post(f"/api/requests/{req_id}/reject", headers=hdr, json={"reason": "   "}).status_code == 403

    # Verify custom reviewer CAN convert another user's request cleanly
    other_asset = _new_asset(client, superadmin, "CustomOtherConv")
    other_req = _new_request(client, manager, other_asset["id"], "Manager fault for custom reviewer")
    ok_conv = client.post(
        f"/api/requests/{other_req['id']}/convert",
        headers=custom_hdr,
        json={"priority": "medium"},
    )
    assert ok_conv.status_code == 200, ok_conv.text
    assert ok_conv.json()["request"]["reviewed_by"] == custom_user["id"]
    assert ok_conv.json()["job"]["status"] == "created"


def test_different_user_including_same_role_can_review_and_wo_needs_independent_approval(
    client, superadmin, manager, engineer, tech, production, auditor, store
):
    """Cross-user & same-role review works; unauthorized roles remain blocked; converted WO still needs approval."""
    # Unauthorized roles cannot convert/reject
    asset_unauth = _new_asset(client, superadmin, "UnauthReq")
    req_unauth = _new_request(client, production, asset_unauth["id"], "Leak on line 1")

    cr_no_approve = client.post(
        "/api/roles",
        headers=superadmin,
        json={
            "name": f"viewer_only_{uuid.uuid4().hex[:5]}",
            "display_name": "Viewer Only",
            "privileges": ["asset.view", "job.view", "job.create"],
        },
    )
    assert cr_no_approve.status_code == 201, cr_no_approve.text
    no_app_email, no_app_pw, _ = _create_user(
        client, superadmin, role=cr_no_approve.json()["name"], name="Custom Viewer"
    )
    no_app_hdr = login(client, no_app_email, no_app_pw)

    for hdr in (tech, production, auditor, store, no_app_hdr):
        assert client.post(f"/api/requests/{req_unauth['id']}/convert", headers=hdr, json={}).status_code == 403
        assert (
            client.post(f"/api/requests/{req_unauth['id']}/reject", headers=hdr, json={"reason": "No perm"}).status_code
            == 403
        )

    # Manager creates REQ-A -> Engineer converts -> WO starts in 'created', Manager (creator) and Engineer (assigner) cannot approve
    tech_id = client.get("/api/me", headers=tech).json()["id"]
    asset_a = _new_asset(client, superadmin, "MgrReqEngReview")
    req_a = _new_request(client, manager, asset_a["id"], "Hydraulic press pressure drop")
    conv_a = client.post(
        f"/api/requests/{req_a['id']}/convert",
        headers=engineer,
        json={"priority": "critical", "assigned_to": tech_id, "loto_required": False},
    )
    assert conv_a.status_code == 200, conv_a.text
    job_a = conv_a.json()["job"]
    assert conv_a.json()["request"]["status"] == "converted"
    assert job_a["status"] == "created"

    # Send WO for approval; neither Manager (WO creator via requested_by) nor Engineer (assigner on convert) may approve
    assert client.post(f"/api/jobs/{job_a['id']}/action/send", headers=tech, json={}).status_code == 200
    assert client.post(f"/api/jobs/{job_a['id']}/action/approve", headers=manager, json={}).status_code == 403
    assert client.post(f"/api/jobs/{job_a['id']}/action/approve", headers=engineer, json={}).status_code == 403
    assert client.post(f"/api/jobs/{job_a['id']}/action/approve", headers=superadmin, json={}).status_code == 200

    # Same-role peer review: a second Maintenance Manager CAN convert & reject Manager 1's requests
    mgr2_email, mgr2_pw, mgr2_user = _create_user(client, superadmin, role="maintenance_manager", name="Peer Manager")
    mgr2_hdr = login(client, mgr2_email, mgr2_pw)

    asset_peer_conv = _new_asset(client, superadmin, "PeerMgrConv")
    req_peer_conv = _new_request(client, manager, asset_peer_conv["id"], "Peer manager convert")
    r_peer_ok = client.post(f"/api/requests/{req_peer_conv['id']}/convert", headers=mgr2_hdr, json={})
    assert r_peer_ok.status_code == 200, r_peer_ok.text
    assert r_peer_ok.json()["request"]["reviewed_by"] == mgr2_user["id"]

    asset_peer_rej = _new_asset(client, superadmin, "PeerMgrRej")
    req_peer_rej = _new_request(client, manager, asset_peer_rej["id"], "Peer manager reject")
    r_rej_blank = client.post(f"/api/requests/{req_peer_rej['id']}/reject", headers=mgr2_hdr, json={"reason": "   "})
    assert r_rej_blank.status_code == 422
    r_rej_ok = client.post(
        f"/api/requests/{req_peer_rej['id']}/reject",
        headers=mgr2_hdr,
        json={"reason": "Duplicate of active inspection"},
    )
    assert r_rej_ok.status_code == 200, r_rej_ok.text
    assert r_rej_ok.json()["status"] == "rejected"
    assert r_rej_ok.json()["rejection_reason"] == "Duplicate of active inspection"
    assert r_rej_ok.json()["reviewed_by"] == mgr2_user["id"]


def test_concurrent_request_convert_and_reject_allows_only_one_decision(client, superadmin, production):
    """Simultaneous convert vs reject and convert vs convert allow exactly one 200 and one 409."""
    # Pair 1: Concurrent convert (manager) vs reject (engineer)
    asset1 = _new_asset(client, superadmin, "ConcConvRej")
    req1 = _new_request(client, production, asset1["id"], "Concurrent triage race 1")

    def call_convert(email, pw, req_id):
        tc = TestClient(app_main.app)
        try:
            h = login(tc, email, pw)
            return tc.post(f"/api/requests/{req_id}/convert", headers=h, json={"priority": "high"}).status_code
        finally:
            tc.close()

    def call_reject(email, pw, req_id):
        tc = TestClient(app_main.app)
        try:
            h = login(tc, email, pw)
            return tc.post(
                f"/api/requests/{req_id}/reject",
                headers=h,
                json={"reason": "Concurrent reject"},
            ).status_code
        finally:
            tc.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        f_conv = pool.submit(call_convert, "manager@cmms.test", "Manager@123", req1["id"])
        f_rej = pool.submit(call_reject, "engineer@cmms.test", "Engineer@123", req1["id"])
        codes = sorted([f_conv.result(), f_rej.result()])
    assert codes == [200, 409], f"Expected [200, 409] on convert vs reject, got {codes}"

    with SessionLocal() as db:
        row1 = db.get(m.MaintenanceRequest, req1["id"])
        jobs1 = db.scalars(select(m.Job).where(m.Job.asset_id == asset1["id"])).all()
        assert row1 is not None
        if row1.status == "converted":
            assert len(jobs1) == 1
            assert row1.converted_job_id == jobs1[0].id
        else:
            assert row1.status == "rejected"
            assert len(jobs1) == 0
            assert row1.converted_job_id is None

    # Pair 2: Concurrent convert vs convert creates at most 1 job
    asset2 = _new_asset(client, superadmin, "ConcDoubleConv")
    req2 = _new_request(client, production, asset2["id"], "Concurrent double convert race 2")

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(call_convert, "manager@cmms.test", "Manager@123", req2["id"])
        f2 = pool.submit(call_convert, "engineer@cmms.test", "Engineer@123", req2["id"])
        codes2 = sorted([f1.result(), f2.result()])
    assert codes2 == [200, 409], f"Expected [200, 409] on double convert, got {codes2}"

    with SessionLocal() as db:
        row2 = db.get(m.MaintenanceRequest, req2["id"])
        jobs2 = db.scalars(select(m.Job).where(m.Job.asset_id == asset2["id"])).all()
        assert row2 is not None and row2.status == "converted"
        assert len(jobs2) == 1
        assert row2.converted_job_id == jobs2[0].id
